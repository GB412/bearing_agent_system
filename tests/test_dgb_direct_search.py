import json

import pytest
from test_dgb_prescreen import bound, design

from bearing_agent_system import dgb_direct_search as search
from bearing_agent_system.dgb_prescreen import PrescreenConfig


def row(dw, fi, z, pitch):
    raw = dict(Dw_mm=dw, fi=fi, fo=0.54, Z=z, Dpw_mm=pitch)
    return dict(candidate_id=str(tuple(raw.values())), raw_candidate=raw)


def observation(c, power=20, passed=True):
    return dict(
        candidate_id=c, two_pass=passed, usable=True, violation=0 if passed else 1, power_W=power
    )


def test_initial_center_far_and_singleton():
    rows = [row(15, 0.52, 6, p) for p in (72, 74, 76)] + [row(20, 0.54, 7, 72)]
    grid = search.Grid(rows, 0.02)
    first, second = grid.initial()
    assert set(first) == {rows[1]["candidate_id"], rows[-1]["candidate_id"]}
    assert len(second) == 1 and set(second).isdisjoint(first)
    assert grid.initial() == (first, second)


def test_local_and_joint_moves_stay_in_pool_and_exclude_evaluated():
    grid = search.Grid(
        [row(dw, 0.52, z, p) for dw in [15, 19.05] for z in [7, 8] for p in [72, 74, 76]], 0.02
    )
    center = next(iter(grid.points))
    seen = {center: observation(center)}
    combined = grid.neighbors(center, coupled=True)
    assert set(combined.values()) >= {"Dw_mm+Z", "Dw_mm+Dpw_mm", "Dpw_mm"}
    plan = search.local_plan(grid, seen, 5, 1)
    assert len(plan) <= 5 and set(plan) <= grid.points.keys() - seen.keys()
    assert any(reason not in ("global_gap", "") for _, reason in plan.values())


def test_review_rejects_isolated_low_value_and_missing_failed_neighbor():
    grid = search.Grid([row(20, 0.52, 8, p) for p in (70, 72, 74, 76)], 0.02)
    a, b, c, d = grid.points
    seen = {
        a: observation(a, 9),
        b: observation(b, 45, False),
        c: observation(c),
        d: observation(d),
    }
    rev = {r["candidate_id"]: r for r in search.review(grid, seen)}
    assert not rev[a]["supported"] and rev[d]["supported"]
    del seen[c]
    assert next(r for r in search.review(grid, seen) if r["candidate_id"] == d)["missing"] == [c]


def test_unsupported_requirements_cannot_disappear():
    brief = design()
    cfg = search.SearchConfig(power_limit_w=40, stress_limit_mpa=790.3)
    brief.requirements.constraints = [bound("power_loss", "<=", 33, "W")]
    assert search.limits_for(brief, cfg)["power_loss"] == 33
    brief.requirements.constraints = [bound("life_hours", ">=", 1000, "h")]
    with pytest.raises(ValueError, match="life_hours"):
        search.limits_for(brief, cfg)
    with pytest.raises(ValueError):
        search.SearchConfig(shortlist_size=10)


@pytest.mark.parametrize("prebuilt", [False, True])
def test_full_workflow_stores_brief_plans_solver_results_and_verified_choices(
    tmp_path, monkeypatch, prebuilt
):
    resources = tmp_path / "resources"
    for name in (
        "Reference.txt",
        "Resource/BallDB.csv",
        "Resource/materialDB.csv",
        "Resource/lubricantDB.csv",
        "exe/RoBAS_v2.exe",
    ):
        path = resources / name
        path.parent.mkdir(exist_ok=True, parents=True)
        path.write_text("diameter(mm)\n18\n19\n")
    calls = []

    def solver(*, candidate, **kwargs):
        calls.append(tuple(candidate.items()))
        return dict(
            metrics=dict(
                total_power_loss={"value": 25},
                peak_contact_stress_mpa={"inner": 700, "outer": 690},
                rolling_element_count=candidate["Z"],
                convergence="UNKNOWN",
            ),
            status="PARSED",
            process_exit_code=0,
            run_directory="fixture",
        )

    monkeypatch.setattr(search, "evaluate_dgb_candidate", solver)
    brief = design(fi=0.52, fo=0.54, Z=8)
    config = search.SearchConfig(
        power_limit_w=40,
        stress_limit_mpa=790.3,
        temperature_limit_c=100,
        budget=24,
        batch_size=4,
        shortlist_size=3,
        grid=PrescreenConfig(dpw_window_mm=(72, 80)),
    )
    root = tmp_path / "results"
    extra = {}
    if prebuilt:
        pool = search.build_dgb_candidate_pool(
            brief, config.grid, resources / "Resource/BallDB.csv", full_grid=True)
        extra["candidate_pool"] = pool
        def forbidden(*a, **kw):
            pytest.fail("prebuilt pool must not be regenerated")
        monkeypatch.setattr(search, "build_dgb_candidate_pool", forbidden)
    choices = search.optimize(
        brief,
        config,
        resources=resources,
        reference_data=resources / "Reference.txt",
        output_dir=root,
        **extra,
    )
    result = json.loads((root / "result.json").read_bytes())
    assert result["global_center"] == result["global_far"] == 2
    assert result["calls"] == len(calls) == len(set(calls)) <= 24
    assert 0 < len(choices) <= 3 and all(
        r["possible"] > 0 and 5 * r["passed"] >= 4 * r["possible"] for r in choices
    )
    assert all(r["temperature_status"] == "UNKNOWN_PRESCRIBED" for r in choices)
    assert json.loads((root / "brief.json").read_bytes()) == brief.model_dump(mode="json")
    assert len((root / "evaluations.jsonl").read_bytes().splitlines()) == len(calls)
    with pytest.raises(FileExistsError):
        search.optimize(
            brief,
            config,
            resources=resources,
            reference_data=resources / "Reference.txt",
            output_dir=root,
        )


def test_final_selection_enforces_diversity_and_explains_unknown_temperature():
    rows = [row(20, 0.52, 8, pitch) for pitch in range(70, 82, 2)]
    grid = search.Grid(rows, 0.02)
    seen = {cid: observation(cid, 21 + i) for i, cid in enumerate(grid.points)}
    choices = search.shortlist(grid, seen, search.review(grid, seen), 2)
    assert [r["candidate_id"] for r in choices] == [rows[i]["candidate_id"] for i in (0, 2)]
    assert choices[0]["max_observed_power_W"] == 22
    limits = dict(power_loss=40, max_contact_stress=790.3, max_bearing_temperature_c=100)
    ev = dict(
        metrics=dict(
            total_power_loss={"value": 40},
            rolling_element_count=8,
            peak_contact_stress_mpa={"inner": 790.3, "outer": 760},
        ),
        status="PARSED",
        process_exit_code=0,
        run_directory="fixture",
    )
    assert search.summary(ev, 8, limits)["two_pass"]
    assert search.summary(ev, 8, limits)["temperature_status"] == "UNKNOWN_PRESCRIBED"
    assert not search.summary(ev, 7, limits)["usable"]
    ev["metrics"]["peak_contact_stress_mpa"]["outer"] = None
    assert not search.summary(ev, 8, limits)["two_pass"]


@pytest.mark.parametrize(
    ("n", "passed", "failed", "eligible", "can_reach"),
    [
        (7, 2, 0, False, True),
        (7, 6, 0, True, True),
        (7, 5, 2, False, False),
        (7, 6, 1, True, True),
        (5, 4, 1, True, True),
        (0, 0, 0, False, False),
    ],
)
def test_support_uses_entire_feasible_neighborhood(n, passed, failed, eligible, can_reach):
    center = row(20, 0.54, 8, 74)
    neighbors = [
        row(20, 0.54, 7, 74),
        row(20, 0.54, 9, 74),
        row(20, 0.54, 8, 72),
        row(20, 0.54, 8, 76),
        row(20, 0.52, 8, 74),
        row(20, 0.56, 8, 74),
        row(22, 0.54, 8, 74),
    ][:n]
    grid = search.Grid([center, *neighbors], 0.02)
    cid = center["candidate_id"]
    seen = {cid: observation(cid)}
    for i, r in enumerate(neighbors[: passed + failed]):
        k = r["candidate_id"]
        seen[k] = observation(k, passed=i < passed)
    audit = next(r for r in search.review(grid, seen) if r["candidate_id"] == cid)
    assert (audit["possible"], audit["passed"], audit["supported"]) == (n, passed, eligible)
    assert bool(n and passed + len(audit["missing"]) >= audit["required"]) == can_reach
    assert len(audit["neighbor_exceptions"]) == failed
    assert not audit["all_passed"]


def test_last_slot_can_show_distinct_fully_supported_alternative():
    points = [row(20, 0.52, 8, pitch) for pitch in (70, 74, 78)]
    grid = search.Grid(points, 0.02)
    seen = {k: observation(k, p) for k, p in zip(grid.points, [22, 23, 28], strict=True)}
    audit = [
        dict(candidate_id=k, supported=True, all_passed=i == 2) for i, k in enumerate(grid.points)
    ]
    selected = search.shortlist(grid, seen, audit, 2)
    assert [r["power_W"] for r in selected] == [22, 28]
