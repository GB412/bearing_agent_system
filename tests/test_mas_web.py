import argparse
import json
from contextlib import contextmanager
from threading import Event, Thread
from time import monotonic
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pytest
from test_pr07_mas import _Decider, _reply, _Responses
from test_pr07_mas import case as case

from bearing_agent_system.mas_cli import add_run_arguments
from bearing_agent_system.mas_web import MASWebServer, RunOptions, WebTask, _presentation
from bearing_agent_system.mas_workflow import _case_checks
from bearing_agent_system.physical_metrics import MetricEvidence

OPTIONS = RunOptions(308, 1, 8, 1, 1, 40)


def test_cli_and_web_share_v3_defaults_and_separate_proposal_budgets():
    parser = argparse.ArgumentParser()
    add_run_arguments(parser, require_physics=False)
    args = parser.parse_args([])
    options = RunOptions(*(getattr(args, key) for key in RunOptions.__dataclass_fields__))
    coarse, stages = options.controls()
    assert (coarse.sample_count, coarse.max_proposals, stages.max_evaluations, stages.max_proposals) == (20, 200, 20, 200)
    assert options.max_probes == 1
    assert OPTIONS.controls()[0].max_proposals == 200 and OPTIONS.controls()[1].max_proposals == 8


def test_candidate_snapshot_includes_auxiliary_support_metrics(case):
    make, _, _ = case
    workflow = make(_Decider({"action": "FINISH"}))
    workflow.submit(start=True)
    route = workflow.session.routes["a"]
    old, = route.evaluations.values()
    current = old.cases[0]
    metric = MetricEvidence(value=7.319e6, unit="N/m", status="VALID", use="MODEL_RESEARCH",
                            source="parsed_results.json:stiffness_sweep[].stiffness_xx",
                            line=333, aggregation="printed incremental stiffness")
    with_metric = current.model_copy(update={"metrics": current.metrics | {"axial_stiffness_n_m": metric}})
    route.evaluations[old.candidate_id] = old.model_copy(update={"cases": (with_metric, *old.cases[1:])})
    point, = _presentation(workflow)["candidate_points"]
    for side in ("inner", "outer"):
        for suffix in ("mm", "ratio"):
            key = f"{side}_groove_wall_{suffix}"
            saved = point["cases"][0]["metrics"][key]
            assert saved["value"] == current.metrics[key].value > 0
            assert saved["status"] == "VALID" and saved["unit"] == ("mm" if suffix == "mm" else "1")
    shown = point["cases"][0]["metrics"]["axial_stiffness_n_m"]
    assert shown == {"value": 7.319e6, "unit": "N/m", "status": "VALID", "source": metric.source, "line": 333}
    assert [item["objective"]["metric"] for item in point["objectives"]] == [obj.objective.metric for obj in old.objectives]


@contextmanager
def service(task):
    with MASWebServer(0, task) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield server.origin
        finally:
            server.shutdown()
            thread.join(5)


def state(task):
    return json.loads(task.published()[1])


def wait_state(task, predicate):
    deadline = monotonic() + 5
    last = None
    while monotonic() < deadline:
        last, data = task.published(after=last, timeout=1)
        snapshot = json.loads(data)
        if predicate(snapshot):
            return snapshot
    pytest.fail(f"Snapshot condition was not reached: {snapshot.get('error')}")


def post(url, snapshot, action, *, origin=None, **fields):
    payload = {"action": action, "task_id": snapshot["task_id"], "sequence": snapshot["sequence"], **fields}
    request = Request(url + "/api/action", json.dumps(payload).encode(), headers={
        "Content-Type": "application/json", "Origin": origin or url,
    })
    try:
        with urlopen(request, timeout=5) as response:
            return response.status
    except HTTPError as exc:
        return exc.code


def read_event(stream):
    event_id = stream.readline().decode().strip().removeprefix("id: ")
    event = json.loads(stream.readline().removeprefix(b"data: "))
    return event_id, event


def test_single_writer_refresh_and_reconnect(case, tmp_path):
    make, _, _ = case
    decider = _Decider({"action": "FINISH"})
    model = _Responses({"reply": "需求已准备。"})
    workflow = make(decider, model)
    entered, release = Event(), Event()
    original = workflow.requirement.respond

    def respond(*args, **kwargs):
        entered.set()
        assert release.wait(5)
        return original(*args, **kwargs)

    workflow.requirement.respond = respond

    def factory(folder, options, progress):
        workflow.on_progress = progress
        return workflow

    task = WebTask(factory, tmp_path, OPTIONS)
    with service(task) as url:
        before = state(task)
        with urlopen(url + "/api/events", timeout=5) as stream:
            _, first = read_event(stream)
            assert first == before
        try:
            assert post(url, before, "message", message="现有条件照旧") == 202
            assert entered.wait(5)
            assert post(url, before, "message", message="重复提交") == 409
            with urlopen(url + "/api/state", timeout=5) as response:
                during = json.load(response)
            assert during["busy"] and during["events"][-1]["event"] == "requirement_started"
            assert post(url, during, "new") == 409
        finally:
            release.set()
        ready = wait_state(task, lambda item: item["report"] and not item["busy"])
        assert len(model.requests) == 1 and len(ready["messages"]) >= 1
        assert post(url, ready, "start") == 202
        final = wait_state(task, lambda item: item["report"].get("terminal") and not item["busy"])
        request = Request(url + "/api/events", headers={"Last-Event-ID": f"{before['task_id']}:{before['sequence']}"})
        with urlopen(request, timeout=5) as stream:
            _, reconnected = read_event(stream)
        assert final == reconnected
        assert len(decider.contexts) == len(model.requests) == 1
        assert post(url, ready, "start") == 409
        assert [e["seq"] for e in final["events"]] == list(range(1, len(final["events"]) + 1))
        assert [e["event"] for e in final["events"]].count("search_completed") == 1
        assert final["totals"] == {"evaluations": 1, "solver_launches": 0, "cache_hits": 2}
        report = final["report"]
        original_report = json.loads(json.dumps(workflow.report()))
        assert report["pareto"] == original_report["pareto"] and report["solutions"] == original_report["solutions"]
        point, = report["candidate_points"]
        row, = workflow._current_rows().values()
        assert point["evaluation_id"] == row.evaluation_id and point["candidate_id"] == row.candidate_id
        assert point["constraint_details"] == _case_checks(row, workflow.session.routes[row.route_id].problem.task)
        saved = json.loads((tmp_path / final["task_id"] / "result.json").read_bytes())
        assert saved["candidate_points"] == report["candidate_points"] and saved["web"]["events"] == final["events"]
        assert post(url, final, "new") == 200
        fresh = state(task)
        assert fresh["task_id"] != final["task_id"] and fresh["events"] == [] and fresh["report"] is None
        assert post(url, final, "message", message="旧任务请求") == 409


def test_waiting_for_user_pauses_and_resumes_existing_workflow(case, tmp_path):
    make, _, _ = case
    ask = {"action": "CLARIFY_REQUIREMENT", "question": "新外径上限是多少毫米？",
           "soft_field": "D_mm", "proposed_limit_mm": 111}
    decider = _Decider(ask, {"action": "FINISH"})
    responses = _Responses({"reply": "需求已准备。"}, _reply("不要放宽"))
    workflow = make(decider, responses)

    def factory(folder, options, progress):
        workflow.on_progress = progress
        return workflow

    task = WebTask(factory, tmp_path, OPTIONS)
    with service(task) as url:
        assert post(url, state(task), "message", message="现有条件照旧") == 202
        ready = wait_state(task, lambda item: item["report"] and not item["busy"])
        assert post(url, ready, "start") == 202
        paused = wait_state(task, lambda item: item["report"]["pending"] and not item["busy"])
        original = workflow.session.routes["a"]
        assert post(url, paused, "start") == 409
        with urlopen(url + "/api/events", timeout=5) as stream:
            _, restored = read_event(stream)
        assert restored == paused and len(decider.contexts) == len(responses.requests) == 1
        assert post(url, paused, "message", message="不要放宽") == 202
        final = wait_state(task, lambda item: item["report"]["terminal"] and not item["busy"])
        assert final["totals"] == paused["totals"] and workflow.session.routes["a"] is original
        assert final["report"]["latest_clarification"]["resolution"] == "DECLINED"
        assert final["report"]["latest_clarification"]["user_reply"] == "不要放宽"
        assert len(decider.contexts) == len(responses.requests) == 2
        workflow.session.brief = workflow.session.brief.model_copy(update={"application": None})
        transient = _presentation(workflow)
        assert transient["candidate_points"] == [] and transient["solutions"] == []
        assert transient["routes"] == transient["tasks"] == {}


def test_loopback_origin_assets_and_read_only_mode(tmp_path):
    task = WebTask(None, tmp_path, OPTIONS)
    with service(task) as url:
        with urlopen(url, timeout=5) as response:
            assert b"/app.js" in response.read()
            assert "frame-ancestors 'none'" in response.headers["Content-Security-Policy"]
            assert response.headers.get("Access-Control-Allow-Origin") is None
        for headers in ({"Host": "remote.example"}, {"Origin": "https://remote.example"}):
            with pytest.raises(HTTPError, match="403"):
                urlopen(Request(url + "/api/state", headers=headers), timeout=5)
        assert post(url, state(task), "message", origin="https://remote.example", message="blocked") == 403
        assert post(url, state(task), "message", message="blocked") == 409
        with pytest.raises(HTTPError, match="404"):
            urlopen(url + "/api/files?path=../../.env", timeout=5)
        assert not list(tmp_path.iterdir())


def test_snapshot_preserves_same_metric_for_separate_operating_cases(case):
    make, _, _ = case
    workflow = make(_Decider({"action": "FINISH"}))
    workflow.submit(start=True)
    route = workflow.session.routes["a"]
    old, = route.evaluations.values()
    item = old.objectives[0]
    pair = tuple(item.model_copy(update={"objective": item.objective.model_copy(update={
        "case_aggregation": "TARGET_CASE", "target_case_id": key,
    }), "value": value}) for key, value in (("low", 10), ("high", 20)))
    route.evaluations[old.candidate_id] = old.model_copy(update={"objectives": pair})
    point, = _presentation(workflow)["candidate_points"]
    assert [(item["objective"]["target_case_id"], item["value"]) for item in point["objectives"]] == [
        ("low", 10), ("high", 20),
    ]


def test_progress_reuses_frozen_report_until_the_next_result(case, tmp_path):
    make, _, _ = case
    task = WebTask(None, tmp_path, OPTIONS)
    task._workflow = make(_Decider({"action": "FINISH"}))
    task._workflow.submit(start=True)
    task._update_report()
    task._publish()
    before = json.loads(task.published()[1])
    task._progress({"event": "supervisor_started"})
    after = json.loads(task.published()[1])
    assert before["report_sequence"] == after["report_sequence"] < after["sequence"]
    assert before["report"] == after["report"]
    assert after["events"][-1]["event"] == "supervisor_started"
