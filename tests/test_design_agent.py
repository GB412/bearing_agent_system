import json

from test_dgb_prescreen import design

from bearing_agent_system.design_agent import DesignAgent, load_candidate_pool
from bearing_agent_system.dgb_prescreen import PrescreenConfig


def test_design_agent_persists_full_pool_and_matches_report(tmp_path):
    config = PrescreenConfig(dpw_window_mm=(72, 80))
    result = DesignAgent().run(design(fi=0.52, fo=0.54, Z=8), config,
                               ball_catalog=None, output_dir=tmp_path / 'design')
    records, report = load_candidate_pool(result['pool_directory'])
    assert result['status'] == 'READY'
    assert len(records) == result['count'] == report['selected']
    assert report['compressed_out'] == 0
    assert json.loads((tmp_path / 'design/brief.json').read_bytes())


def test_truncated_pool_never_enters_optimization(tmp_path):
    result = DesignAgent().run(design(), PrescreenConfig(sampling_budget=1, max_attempts=1),
                               ball_catalog=None, output_dir=tmp_path / 'design')
    assert result['status'] in ('TRUNCATED', 'EMPTY')
    assert result['status'] != 'READY'

def test_empty_space_has_report_without_fabricated_candidates(tmp_path, monkeypatch):
    from bearing_agent_system import design_agent as module
    monkeypatch.setattr(module, 'build_dgb_candidate_pool',
                        lambda *a, **kw: ([], {'stop_reason': 'SPACE_EXHAUSTED'}))
    result = DesignAgent().run(design(), PrescreenConfig(), ball_catalog=None,
                               output_dir=tmp_path / 'empty')
    assert result['status'] == 'EMPTY'
    assert load_candidate_pool(result['pool_directory'])[0] == []
