"""Progress is observational: delayed workers and displays must not change search history."""
import io
import json
import threading

import pytest
from test_dgb_prescreen import design

from bearing_agent_system import dgb_direct_search as search
from bearing_agent_system.dgb_prescreen import PrescreenConfig
from bearing_agent_system.progress import CLIProgress, emit_progress


def resources(tmp_path):
    root = tmp_path / 'resources'
    for name in ('Reference.txt', 'Resource/BallDB.csv', 'Resource/materialDB.csv',
                 'Resource/lubricantDB.csv', 'exe/RoBAS_v2.exe'):
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('diameter(mm)\n18\n19\n')
    return root


def solver(*, candidate, **kw):
    return dict(status='PARSED', process_exit_code=0, run_directory='fixture',
                metrics=dict(total_power_loss={'value': 25},
                             peak_contact_stress_mpa={'inner': 700, 'outer': 690},
                             rolling_element_count=candidate['Z'], convergence='UNKNOWN'))


def test_out_of_order_completion_is_visible_while_receipts_keep_plan_order(tmp_path, monkeypatch):
    root = resources(tmp_path)
    brief = design(fi=0.52, fo=0.54, Z=8)
    config = search.SearchConfig(power_limit_w=40, stress_limit_mpa=790.3,
                                 budget=24, workers=2, grid=PrescreenConfig(dpw_window_mm=(72,80)))
    pool = search.build_dgb_candidate_pool(brief, config.grid, root / 'Resource/BallDB.csv', full_grid=True)
    first = next(iter(search.Grid(pool[0], config.grid.curvature_step).initial()[0]))
    slow_point = next(r['raw_candidate'] for r in pool[0] if r['candidate_id'] == first)
    second_completed = threading.Event()
    events = []

    def delayed_solver(**kwargs):
        if kwargs['candidate'] == slow_point:
            assert second_completed.wait(5), 'later worker must report before slow first receipt'
        return solver(**kwargs)

    def observer(event):
        events.append(event)
        if event['event'] == 'evaluation_complete':
            second_completed.set()

    monkeypatch.setattr(search, 'evaluate_dgb_candidate', delayed_solver)
    actual = search.optimize(brief, config, resources=root, reference_data=root / 'Reference.txt',
                              output_dir=tmp_path / 'observed', candidate_pool=pool, on_progress=observer)
    monkeypatch.setattr(search, 'evaluate_dgb_candidate', solver)
    expected = search.optimize(brief, config, resources=root, reference_data=root / 'Reference.txt',
                                output_dir=tmp_path / 'baseline', candidate_pool=pool)
    def without_timing(value):
        if isinstance(value, dict):
            return {k: without_timing(v) for k, v in value.items() if k != 'seconds'}
        if isinstance(value, list):
            return [without_timing(v) for v in value]
        return value
    assert without_timing(actual) == without_timing(expected)
    for name in ('rounds.json', 'result.json', 'neighbor_review.json', 'shortlist.json'):
        assert without_timing(json.loads((tmp_path / 'observed' / name).read_bytes())) == without_timing(
            json.loads((tmp_path / 'baseline' / name).read_bytes()))
    logs = [json.loads(line) for line in (tmp_path / 'observed/evaluations.jsonl').read_text().splitlines()]
    assert logs[0]['candidate_id'] == first
    assert len(logs) == len({r['candidate_id'] for r in logs})
    done = [e for e in events if e['event'] == 'evaluation_complete']
    assert [e['completed'] for e in done] == list(range(1,len(logs)+1))
    assert done[-1]['feasible'] + done[-1]['infeasible'] + done[-1]['unusable'] == len(logs)
    assert events[-1]['event'] == 'search_finished'
    assert events[-1]['reason'] in ('CONFIGURED_SPACE_EXHAUSTED','BUDGET_EXHAUSTED','STABLE_SHORTLIST')


def test_plain_display_heartbeats_are_throttled_and_do_not_claim_overall_percent():
    stream = io.StringIO()
    now = [0.0]
    display = CLIProgress(stream, clock=lambda: now[0], plain_interval=5)
    display({'event': 'stage', 'stage': 'optimization'})
    for i in range(5000):
        display({'event':'evaluation_complete','completed':i+1,'budget':5000,
                 'feasible':0,'infeasible':i+1,'unusable':0,'best_W':None})
    assert len(stream.getvalue().splitlines()) == 1
    now[0] = 5
    display._tick()
    output = stream.getvalue()
    assert '5000/5000 次预算' in output
    assert '尚未发现' in output
    assert '%' not in output
    display({'event':'search_finished','reason':'STABLE_SHORTLIST'})
    assert '推荐清单稳定，提前结束' in stream.getvalue()


def test_terminal_refresh_and_thread_cleanup_on_exception():
    class Terminal(io.StringIO):
        def isatty(self):
            return True
    stream = Terminal()
    with pytest.raises(ValueError), CLIProgress(stream) as display:
        display({'event':'stage','stage':'design'})
        display._tick()
        assert '\r' in stream.getvalue()
        raise ValueError('stopped')
    assert not display.thread.is_alive()
    assert '本轮中断' in stream.getvalue()


def test_observer_failure_cannot_abort_numerical_work():
    def failed(event):
        raise RuntimeError('display only')
    with pytest.warns(RuntimeWarning, match='observer unavailable'):
        emit_progress(failed, 'stage', stage='design')
