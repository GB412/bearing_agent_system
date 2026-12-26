import json
from dataclasses import replace
from pathlib import Path
from random import Random
from types import SimpleNamespace

import pytest

from bearing_agent_system.bearing_design_agent import BearingDesignAgent, DesignFeedback
from bearing_agent_system.bearing_design_task import (
    DesignInputError,
    DesignProposal,
    compile_task,
    engineering_context,
    route_config,
)
from bearing_agent_system.design_space import (
    DesignSpaceError,
    StageControl,
    build_route_problem,
    checked_geometry,
    coarse_sample,
)
from bearing_agent_system.design_task import Authority, Interval, TechnicalRoute
from bearing_agent_system.engineering_evaluation import (
    CaseEvaluation,
    PhysicalRunSettings,
    candidate_identity,
    evaluate_candidate,
)
from bearing_agent_system.optimization_engine import (
    DGBBaselineEngine,
    StageLimits,
    _latin_hypercube,
    propose_dgb_geometry,
    sample_initial_geometry,
)
from bearing_agent_system.requirement_agent import RequirementAgent
from bearing_agent_system.requirement_models import (
    ObjectivePreference,
    RoutePreference,
    Statement,
    UserSource,
)
from examples.pr05_design_acceptance import gearbox_brief, loaded_brief

_OILS = {"VG32": {}, "VG46": {}}
_CONTROL = StageControl(seed=208, sample_count=3, max_proposals=180)


def proposal(*, loaded=False):
    return DesignProposal.model_validate({
        "solid_temperature_c": 60 if loaded else 68,
        "temperature_rationale": "Prescribed temperature based on the oil inlet",
        "envelope_study": ({"B_mm": {"lower": 26, "upper": 31,
                                    "source": "Controlled study around the reported 27 mm envelope"}}
                           if loaded else {"D_mm": {"lower": 99, "upper": 103, "source": "Model preference"}}),
        "routes": [{"route_id": "steel", "materials": {"ball_material_id": "material:100Cr6-IBC",
                                                      "inner_ring_material_id": "material:100Cr6-IBC",
                                                      "outer_ring_material_id": "material:100Cr6-IBC"},
                    "lubricant_id": "lubricant:VG32", "rationale": "Controlled route",
                    "omega_llm": {"Dw_mm": {"lower": 18, "upper": 22}, "Dpw_mm": {"lower": 74, "upper": 80},
                                  "fi": {"lower": 0.51, "upper": 0.52}, "fo": {"lower": 0.52, "upper": 0.53},
                                  "Z": {"lower": 5, "upper": 8}}}],
    })


def test_compiler_preserves_permissions_and_checks_every_user_threshold():
    brief = gearbox_brief()
    draft = proposal()
    task = compile_task(brief, draft, _OILS)
    assert task.envelope_specs["D_mm"].upper == 108 and task.envelope_specs["D_mm"].absolute_bounds.upper == 112
    assert task.envelope_specs["D_mm"].lower < 99  # A model recommendation is not a new lower limit.
    assert brief.operating["default"].facts["oil_inlet_temperature_c"].value == 60
    assert all(case.temperature_c == 68 and case.basis.authority == "ASSUMED_EXTERNAL"
               for case in task.operating_cases)
    assert all("oil_inlet_temperature_c" in case.basis.source for case in task.operating_cases)
    assert task.route_choices["inner_ring_material_id"].allowed_values == ("material:100Cr6-IBC",)
    config = route_config(task, draft.routes[0], _OILS)
    assert config.shaft_material_id == config.housing_material_id == config.cage_material_id == "material:C45-OVAKO"
    checks = task.performance_requirements.constraints
    assert [(c.constraint_id, c.metric, c.threshold, c.scope, c.verifiable_by_robas) for c in checks] == [
        ("user-1-lower", "life_current_lp_basic_h", 5, "RESEARCH", True),
        ("user-2-upper", "power_loss_w", 5000, "RESEARCH", True),
        ("user-3-upper", "steady_bearing_temperature_c", 95, "ENGINEERING", False),
    ]


def _preference(text):
    return Statement(text=text, source=UserSource(turn=2, quote=text, message=text))


def test_user_support_limits_and_goals_use_the_existing_compiler():
    displacement = "axial_relative_displacement_abs_mm"
    stiffness = "radial_stiffness_z_n_m"
    goal = "尽量提高沿径向载荷方向的刚度"
    clauses = ("内外圈轴向相对位移不超过100 μm", "沿径向载荷方向的刚度不低于200 kN/mm", goal)
    edits = [
        {"field": displacement, "authority": "USER_BOUNDED", "upper": 100, "unit": "μm", "quote": clauses[0]},
        {"field": stiffness, "authority": "USER_BOUNDED", "lower": 200, "unit": "kN/mm", "quote": clauses[1]},
        {"field": "preference", "text": goal, "objective": {"metric": stiffness, "direction": "MAX"}, "quote": goal},
    ]
    draft_result = SimpleNamespace(content=json.dumps({"edits": edits}), usage_metadata={})
    model = SimpleNamespace(bind=lambda **kwargs: SimpleNamespace(invoke=lambda messages: draft_result))
    agent = RequirementAgent(model)
    agent.brief = loaded_brief().model_copy(update={"preferences": (), "quantitative_requirements": ()})
    turn = agent.respond("。".join(clauses))
    assert not turn.rejected and turn.ready_for_design
    draft = proposal(loaded=True)
    task = compile_task(turn.brief, draft, _OILS)
    performance = task.performance_requirements
    assert [(term.metric, term.direction, term.scope) for term in performance.objectives] == [(stiffness, "MAX", "RESEARCH")]
    assert [(c.metric, c.unit, c.operator, c.threshold, c.scope) for c in performance.constraints] == [
        ("axial_relative_displacement_abs_m", "m", "<=", pytest.approx(1e-4), "RESEARCH"),
        (stiffness, "N/m", ">=", 2e8, "RESEARCH"),
    ]
    qualitative = turn.brief.model_copy(update={"preferences": (_preference("关注轴系支承"),)})
    with pytest.raises(DesignInputError, match="确认优化指标和方向"):
        compile_task(qualitative, draft, _OILS)


def test_qualitative_compactness_does_not_add_a_second_objective():
    def explicit(text, metric):
        return ObjectivePreference(**_preference(text).model_dump(), objective={"metric": metric, "direction": "MIN"})

    power = explicit("优化目标是功耗尽可能低", "power_loss_w")
    brief = gearbox_brief().model_copy(update={"preferences": (power, _preference("使轴承结构更加紧凑"))})
    task = compile_task(brief, proposal(), _OILS)
    assert "使轴承结构更加紧凑" in task.performance_requirements.user_preferences
    assert [o.metric for o in task.performance_requirements.objectives] == ["power_loss_w"]
    volume = explicit("同时最小化环形包络体积", "envelope_volume_mm3")
    task = compile_task(brief.model_copy(update={"preferences": (power, volume)}), proposal(), _OILS)
    assert [o.metric for o in task.performance_requirements.objectives] == ["power_loss_w", "envelope_volume_mm3"]


def test_user_goal_binding_enforces_separate_life_floor_power_and_volume():
    seed = gearbox_brief()
    floor = seed.quantitative_requirements[0].model_copy(update={"limit": seed.quantitative_requirements[0].limit.model_copy(
        update={"lower": 300, "source": UserSource(turn=1, message="基本额定寿命至少300小时", quote="基本额定寿命至少300小时")},
    )})
    brief = seed.model_copy(update={"quantitative_requirements": (floor,), "preferences": (
        seed.preferences[0], ObjectivePreference(**_preference("外体积尽量紧凑").model_dump(),
                                                 objective={"metric": "envelope_volume_mm3", "direction": "MIN"}),
    )})
    valid = compile_task(brief, proposal().model_copy(update={"life_metric": "life_gz_basic_h"}), _OILS)
    req = valid.performance_requirements
    assert [(x.metric, x.direction) for x in req.objectives] == [("power_loss_w", "MIN"), ("envelope_volume_mm3", "MIN")]
    assert [(x.metric, x.operator, x.threshold) for x in req.constraints] == [("life_gz_basic_h", ">=", 300)]


def test_route_proposal_cannot_replace_or_drop_a_user_goal():
    brief = gearbox_brief()
    draft = proposal().model_dump()
    assert "objectives" not in draft and "preference_treatments" not in draft
    draft["objectives"] = [{"metric": "power_loss_w", "direction": "MAX"}]
    draft["preference_treatments"] = [{"preference_index": 1, "kind": "QUALITATIVE"}]
    task = compile_task(brief, DesignProposal.model_validate(draft), _OILS)
    assert [(o.metric, o.direction) for o in task.performance_requirements.objectives] == [
        ("power_loss_w", "MIN"), ("life_current_lp_basic_h", "MAX"),
    ]


def test_semantic_requirement_handoff_keeps_fixed_values_and_separate_life_threshold():
    message = ("两个套圈都采用M50钢，滚动体用氮化硅陶瓷，采用油润滑方式，"
               "油牌号你决定，内圈过盈0.02毫米。寿命至少500小时。希望轴承更加节能。")
    edits = [
        {"field": field, "authority": "USER_FIXED", "text": text, "quote": quote}
        for field, text, quote in (
            ("inner_ring_material", "material:M50-VIMVAR-NOMINAL", "两个套圈都采用M50钢"),
            ("outer_ring_material", "M50", "两个套圈都采用M50钢"),
            ("ball_material", "material:Si3N4-JTEKT", "滚动体用氮化硅陶瓷"),
            ("lubrication_mode", "oil", "采用油润滑方式"),
            ("inner_fit", "20 μm", "内圈过盈0.02毫米"),
        )
    ]
    edits.extend([
        {"field": "lubricant", "authority": "AGENT_DECIDED", "quote": "油牌号你决定"},
        {"field": "life_h", "authority": "USER_BOUNDED", "lower": 500, "unit": "h", "quote": "寿命至少500小时"},
        {"field": "preference", "text": "减少运行能耗", "quote": "希望轴承更加节能",
         "objective": {"metric": "power_loss_w", "direction": "MIN"}},
    ])
    model = SimpleNamespace(bind=lambda **kw: SimpleNamespace(invoke=lambda messages: SimpleNamespace(
        content=json.dumps({"edits": edits}), usage_metadata={},
    )))
    agent = RequirementAgent(model)
    agent.brief = gearbox_brief().model_copy(update={
        "preferences": (), "quantitative_requirements": (), "design_choices": {},
    })
    turn = agent.respond(message)
    assert turn.ready_for_design and not turn.rejected
    raw = proposal().model_dump()
    raw["fit_inputs"] = [{"field": "inner_fit_um", "quote": "0.02毫米", "value": 20, "reason": "mm to μm"}]
    raw["routes"][0]["materials"] = {
        "inner_ring_material_id": "material:M50-VIMVAR-NOMINAL", "outer_ring_material_id": "material:M50-VIMVAR-NOMINAL",
        "ball_material_id": "material:Si3N4-JTEKT",
    }
    draft = DesignProposal.model_validate(raw)
    task = compile_task(turn.brief, draft, _OILS)
    cfg = route_config(task, draft.routes[0], _OILS)
    assert cfg.inner_fit_um == 20 and cfg.lubricant_id == "lubricant:VG32"
    assert cfg.inner_ring_material_id == cfg.outer_ring_material_id == "material:M50-VIMVAR-NOMINAL"
    assert cfg.ball_material_id == "material:Si3N4-JTEKT"
    assert task.route_choices["lubricant_id"].authority == "AGENT_DECIDED"
    assert all(task.route_choices[field].authority == "USER_FIXED"
               for field in (*raw["routes"][0]["materials"], "inner_fit_um"))
    goals, constraints = task.performance_requirements.objectives, task.performance_requirements.constraints
    assert [(goal.metric, goal.direction) for goal in goals] == [("power_loss_w", "MIN")]
    assert [(c.metric, c.operator, c.threshold) for c in constraints] == [("life_current_lp_basic_h", ">=", 500)]


def test_lubrication_compiler_accepts_saved_oil_spelling_and_preserves_unsupported_mode():
    seed = gearbox_brief()
    for mode in ("油润滑方式", "oil lubrication", "oil", "脂润滑方式"):
        entry = RoutePreference(authority="USER_FIXED", selection=mode, source=UserSource(turn=2, message=mode))
        brief = seed.model_copy(update={"design_choices": seed.design_choices | {"lubrication_mode": entry}})
        if mode == "脂润滑方式":
            with pytest.raises(DesignInputError, match="supports oil lubrication only.*脂润滑方式"):
                compile_task(brief, proposal(), _OILS)
            assert brief.design_choices["lubrication_mode"] == entry
        else:
            compile_task(brief, proposal(), _OILS)


def test_semantically_equivalent_objectives_keep_both_sources_in_one_term():
    seed = gearbox_brief()
    phrases = ["希望它更节能", "把运行时耗散的能量降下来"]
    preferences = tuple(ObjectivePreference(**_preference(phrase).model_dump(), objective={
        "metric": "power_loss_w", "direction": "MIN",
    }) for phrase in phrases)
    brief = seed.model_copy(update={"preferences": preferences})
    objectives = compile_task(brief, proposal(), _OILS).performance_requirements.objectives
    assert len(objectives) == 1 and all(phrase in objectives[0].preference_source for phrase in phrases)


def test_alias_proxy_never_unlocks_the_user_material():
    brief = gearbox_brief()
    choice = brief.design_choices["inner_ring_material"].model_copy(update={"selection": "GCr15"})
    brief = brief.model_copy(update={"design_choices": brief.design_choices | {"inner_ring_material": choice}})
    draft = proposal()
    task = compile_task(brief, draft, _OILS)
    assert "NOMINAL_PROXY" in task.route_choices["inner_ring_material_id"].source
    altered = draft.routes[0].model_copy(update={
        "materials": draft.routes[0].materials | {"inner_ring_material_id": "material:M50-VIMVAR-NOMINAL"},
    })
    config = route_config(task, altered, _OILS)
    with pytest.raises(ValueError, match="conflicts with task choice"):
        build_route_problem(task, TechnicalRoute(route_id="changed", discrete_config=config, source="test"),
                            omega_llm={}, recommendation_source="test", stage_control=_CONTROL)
    invalid = altered.model_copy(update={
        "materials": altered.materials | {"inner_ring_material_id": "material:Unknown"},
    })
    with pytest.raises(DesignInputError, match="no permitted sourced nominal record"):
        route_config(task, invalid, _OILS)


@pytest.mark.parametrize("size", [1, 7, 30, 200])
def test_initial_lhs_stratifies_each_coordinate(size):
    rows = list(_latin_hypercube(size, Random(208)))
    assert len(rows) == size
    for field in rows[0]:
        assert sorted(int(row[field] * size) for row in rows) == list(range(size))
    if size > 1:
        assert rows != list(_latin_hypercube(size, Random(209)))


@pytest.mark.parametrize("loaded", [True, False])
def test_initial_lhs_preserves_geometry_and_replenishes_rejections(loaded):
    draft = proposal(loaded=loaded)
    task = compile_task(loaded_brief() if loaded else gearbox_brief(), draft, _OILS)
    route = TechnicalRoute(route_id="steel", discrete_config=route_config(task, draft.routes[0], _OILS),
                           source="test")
    control = StageControl(seed=208, sample_count=30, max_proposals=200)
    problem = build_route_problem(task, route, omega_llm=draft.routes[0].omega_llm,
                                  recommendation_source="test", stage_control=control)
    batch = sample_initial_geometry(problem)
    assert batch == sample_initial_geometry(problem)
    assert batch.space_used == "OMEGA_INIT"
    assert len(set(batch.candidates)) == 30
    assert all(c.d_mm == 50 and checked_geometry(c, problem.omega_init) for c in batch.candidates)
    if loaded:
        assert batch.proposals == 30
        assert problem.omega_init.bounds["free_clearance_um"] == Interval(lower=6, upper=23)
        assert sorted(int((c.free_clearance_um - 6) * 30 / 17) for c in batch.candidates) == list(range(30))
        assert {c.Z for c in batch.candidates} == {5, 6, 7, 8}
    else:
        assert 30 < batch.proposals <= control.max_proposals
        assert sum(batch.rejected.values()) == batch.proposals - 30


def test_delegated_envelope_uses_documented_study_bounds_and_conditioned_sampling():
    brief = loaded_brief()
    draft = proposal(loaded=True)
    with pytest.raises(DesignInputError, match="finite sourced research domain"):
        compile_task(brief, draft.model_copy(update={"envelope_study": {}}), _OILS)
    task = compile_task(brief, draft, _OILS)
    assert task.envelope_specs["B_mm"].authority == "AGENT_DECIDED"
    assert task.envelope_specs["B_mm"].absolute_bounds.upper == 31
    assert "27 mm envelope" in task.envelope_specs["B_mm"].source
    route = TechnicalRoute(route_id="steel", discrete_config=route_config(task, draft.routes[0], _OILS), source="test")
    problem = build_route_problem(task, route, omega_llm=draft.routes[0].omega_llm,
                                  recommendation_source="test", stage_control=_CONTROL)
    batch = coarse_sample(problem, proposal=propose_dgb_geometry)
    assert len(batch.candidates) == _CONTROL.sample_count
    assert batch == coarse_sample(problem, proposal=propose_dgb_geometry)
    assert all(checked_geometry(candidate, problem.omega_hard) for candidate in batch.candidates)


def test_design_agent_cannot_choose_a_point_from_a_speed_range():
    brief = gearbox_brief()
    group = brief.operating["default"]
    speed = group.facts["inner_speed_rpm"].model_copy(update={
        "value": None, "lower": 6000, "upper": 12000, "authority": "USER_BOUNDED",
    })
    group = group.model_copy(update={"facts": group.facts | {"inner_speed_rpm": speed}})
    with pytest.raises(DesignInputError, match="inner_speed_rpm"):
        compile_task(brief.model_copy(update={"operating": {"default": group}}), proposal(), _OILS)


def test_hard_lifetime_model_and_clearance_units_are_not_invented():
    brief = gearbox_brief()
    life, power, temp = brief.quantitative_requirements
    life = life.model_copy(update={"limit": life.limit.model_copy(update={"source": life.limit.source.model_copy(
        update={"quote": "按 GZ 基本寿命至少5小时"},
    )})})
    clearance = power.model_copy(update={
        "metric": "working_clearance_mm", "limit": power.limit.model_copy(update={"upper": -0.05, "unit": "mm"}),
    })
    brief = brief.model_copy(update={"quantitative_requirements": (life, clearance, temp)})
    draft = proposal()
    with pytest.raises(DesignInputError, match="conflicts with the user's lifetime threshold"):
        compile_task(brief, draft, _OILS)
    with pytest.raises(DesignInputError, match="conflicts with the user's lifetime threshold"):
        compile_task(brief, draft.model_copy(update={"life_metric": "life_gz_tallian_h"}), _OILS)
    task = compile_task(brief, draft.model_copy(update={"life_metric": "life_gz_basic_h"}), _OILS)
    assert task.performance_requirements.constraints[0].metric == "life_gz_basic_h"
    check = task.performance_requirements.constraints[1]
    assert (check.metric, check.unit, check.threshold, check.scope) == ("working_clearance_m", "m", -0.00005, "RESEARCH")


def test_explicit_reference_temperature_controls_over_a_model_assumption():
    brief = loaded_brief()
    operating = brief.operating["default"]
    reference = operating.facts["oil_inlet_temperature_c"].model_copy(update={"value": 76.0})
    brief = brief.model_copy(update={"operating": {"default": operating.model_copy(update={
        "facts": operating.facts | {"requested_reference_temperature_c": reference},
    })}})
    case = compile_task(brief, proposal(loaded=True), _OILS).operating_cases[0]
    assert case.temperature_c == 76 and case.basis.authority == "USER_FIXED"
    assert brief.operating["default"].facts["oil_inlet_temperature_c"].value == 55


def test_single_case_has_no_aggregation_choice_even_with_extra_model_output():
    raw = proposal(loaded=True).model_dump(mode="json")
    expected = compile_task(loaded_brief(), DesignProposal.model_validate(raw), _OILS)
    raw["objectives"] = [{"aggregation": "MEAN"}]
    actual = compile_task(loaded_brief(), DesignProposal.model_validate_json(json.dumps(raw)), _OILS)
    assert actual == expected
    term, = actual.performance_requirements.objectives
    assert "target_case_id" not in term.model_dump() and "case_aggregation" not in term.model_dump()


class _ScriptedModel:
    def __init__(self, *responses):
        self.responses = iter(responses)
        self.requests = []

    def bind(self, **kwargs):
        assert kwargs["response_format"] == {"type": "json_object"}
        return self

    def invoke(self, messages):
        request = json.loads(messages[1]["content"])
        self.requests.append(request)
        response = next(self.responses)
        return SimpleNamespace(content=json.dumps(response(request) if callable(response) else response))


def test_dynamic_routes_screen_every_distinct_config_and_keep_backups(tmp_path, monkeypatch):
    from bearing_agent_system.engineering_evaluation import _checks
    from bearing_agent_system.physical_metrics import MetricEvidence

    directory = tmp_path / "Resource"
    directory.mkdir()
    (directory / "lubricantDB.csv").write_text("oilName\nVG32\n", encoding="utf-8")
    plan = proposal(loaded=True).model_dump(mode="json")
    base = plan["routes"].pop()
    for ring in ("100Cr6-IBC", "M50-VIMVAR-NOMINAL"):
        for ball in ("100Cr6-IBC", "Si3N4-JTEKT", "M50-VIMVAR-NOMINAL"):
            parts = {key: "material:" + (ball if key == "ball_material_id" else ring)
                     for key in base["materials"]}
            plan["routes"].append(dict(base, route_id=f"r{len(plan['routes'])}", materials=parts))
    plan["routes"].append(dict(base, route_id="duplicate"))
    calls = []

    def simulate(problem, candidate, case, specs, base_metrics, settings):
        calls.append(problem.route.route_id)
        metrics = {specs[0].metric: MetricEvidence(value=160, unit="MPa", status="VALID",
                   use="MODEL_RESEARCH", source="test", aggregation="peak")}
        return CaseEvaluation(case_id=case.case_id, state="EVALUATED", checks=_checks(specs, metrics), metrics=metrics)

    def select(request):
        assert request["eligible_route_ids"] == [f"r{i}" for i in range(6)]
        assert request["eligible_qualification"] == "FULLY_VERIFIED_FEASIBLE"
        assert all(len(item["candidates"]) == 30 for item in request["routes"])
        return {"lead_route_id": "r5", "evidence_ids": [request["routes"][5]["candidates"][0]["id"]]}

    monkeypatch.setattr("bearing_agent_system.engineering_evaluation._run_case", simulate)
    model = _ScriptedModel(plan, select)
    result = BearingDesignAgent(model).design(
        loaded_brief(), settings=PhysicalRunSettings(tmp_path, tmp_path / "ref", tmp_path / "runs"),
        stage_control=StageControl(seed=208, sample_count=30, max_proposals=200),
    )
    assert model.requests[0]["samples_per_route"] == 30
    assert result.lead.problem.route.route_id == "r5" and len(result.backup_route_ids) == 5
    assert set(result.rejected_routes) == {"duplicate"}
    assert len(calls) == 180


@pytest.mark.parametrize("tier", ["FULLY_VERIFIED_FEASIBLE", "CONDITIONALLY_FEASIBLE", "closest_failure"])
def test_selection_compares_verified_objectives_and_complete_violations(tmp_path, monkeypatch, tier):
    from bearing_agent_system.engineering_evaluation import _checks
    from bearing_agent_system.physical_metrics import MetricEvidence

    directory = tmp_path / "Resource"
    directory.mkdir()
    (directory / "lubricantDB.csv").write_text("oilName\nVG32\nVG46\n", encoding="utf-8")
    draft = proposal(loaded=True)
    steel = draft.routes[0]
    other = steel.model_copy(update={"route_id": "other", "lubricant_id": "lubricant:VG46"})
    draft = draft.model_copy(update={"routes": (steel, other)})
    brief = loaded_brief()
    if tier == "CONDITIONALLY_FEASIBLE":
        brief = brief.model_copy(update={"quantitative_requirements": (
            *brief.quantitative_requirements, gearbox_brief().quantitative_requirements[-1],
        )})
    readings = iter([260, 220, 230, 240, 201, 280] if tier == "closest_failure"
                    else [180, 160, 230, 240, 201, 280])

    def simulate(problem, candidate, case, specs, base_metrics, settings):
        value = next(readings)
        metrics = {specs[0].metric: MetricEvidence(value=value, unit="MPa", status="VALID",
                   use="MODEL_RESEARCH", source="test", aggregation="peak")}
        return CaseEvaluation(case_id=case.case_id, state="INVALID" if value == 201 else "EVALUATED",
                              checks=_checks(specs, metrics), metrics=metrics)

    monkeypatch.setattr("bearing_agent_system.engineering_evaluation._run_case", simulate)

    def select(request):
        first, second = request["routes"]
        assert request["eligible_qualification"] == tier
        if tier == "closest_failure":
            assert request["eligible_route_ids"] == ["steel", "other"]
            assert first["closest_failure"]["max_normalized_excess"] == pytest.approx(0.1)
        else:
            assert request["eligible_route_ids"] == ["steel"]
            obj, = first["conditional_objectives" if tier == "CONDITIONALLY_FEASIBLE" else "feasible_objectives"]
            assert (obj["best"], obj["median"], obj["unit"]) == (160, 170, "MPa")
        assert not second["feasible_objectives"]
        if tier == "CONDITIONALLY_FEASIBLE":
            # The steady temperature check is unknown, so no complete violation vector exists.
            assert second["closest_failure"] is None
        else:
            assert second["closest_failure"] == {"candidate_id": second["candidates"][0]["id"],
                                                 "max_normalized_excess": 0.2}
        assert second["constraint_summary"]["user-1-upper"]["nearest_failure"]["excess"] == 40
        return {"lead_route_id": "steel", "evidence_ids": [first["candidates"][1]["id"]],
                "selection_reason": "优先探索粗筛应力较低的配置。"}

    def choose_failed(request):
        index = 2 if tier == "closest_failure" else 0
        return {"lead_route_id": "other", "evidence_ids": [request["routes"][1]["candidates"][index]["id"]]}

    model = _ScriptedModel(draft.model_dump(mode="json"), choose_failed, select)
    settings = PhysicalRunSettings(tmp_path, tmp_path / "reference", tmp_path / "runs")
    result = BearingDesignAgent(model).design(brief, settings=settings, stage_control=_CONTROL)
    assert result.recommendation.selection_reason == "优先探索粗筛应力较低的配置。"
    assert len(model.requests) == 3 and model.requests[-1]["correction"]


@pytest.mark.parametrize("ids", [[], ["fabricated"]])
def test_agent_report_uses_only_verified_selection_evidence(tmp_path, monkeypatch, ids):
    directory = tmp_path / "Resource"
    directory.mkdir()
    (directory / "lubricantDB.csv").write_text("oilName\nVG32\n", encoding="utf-8")
    from bearing_agent_system.engineering_evaluation import summarize_stage

    def no_physics(problem, batch, settings, *, stage_id):
        assert batch == sample_initial_geometry(problem)
        assert batch.candidates and problem.task.performance_requirements.constraints
        return summarize_stage((), stage_id=stage_id)

    monkeypatch.setattr("bearing_agent_system.bearing_design_agent.evaluate_samples", no_physics)
    model = _ScriptedModel(proposal(loaded=True).model_dump(mode="json"),
                           {"lead_route_id": "steel", "evidence_ids": ids,
                            "rationale": "There are zero stresses and all thresholds passed."})
    settings = PhysicalRunSettings(tmp_path, tmp_path / "reference", tmp_path / "runs")
    result = BearingDesignAgent(model).design(loaded_brief(), settings=settings, stage_control=_CONTROL)
    assert result.task and result.screens
    if ids:
        assert result.lead is None and result.blockers
    else:
        assert result.lead and result.recommendation.rationale == (
            "Model-selected screening priority. Coarse batch: no evaluated samples."
        )
    assert len(model.requests) == 2 and model.requests[1]["routes"][0]["candidates"] == []


def _choices(brief, **request):
    source = UserSource(turn=2, message="Material request")
    return brief.model_copy(update={"design_choices": {
        key: RoutePreference(authority="USER_FIXED", selection=value, source=source) if isinstance(value, str)
        else RoutePreference(authority="USER_BOUNDED", options=value, source=source)
        for key, value in request.items()
    }})


@pytest.mark.parametrize("steel", ["100Cr6", "常规轴承钢"])
def test_group_material_permissions_filter_by_component(steel):
    brief = _choices(loaded_brief(), materials=(steel, "轴承级氮化硅"))
    choices = compile_task(brief, proposal(loaded=True), _OILS).route_choices
    assert choices["inner_ring_material_id"].allowed_values == ("material:100Cr6-IBC",)
    assert choices["outer_ring_material_id"].allowed_values == ("material:100Cr6-IBC",)
    assert set(choices["ball_material_id"].allowed_values) == {"material:100Cr6-IBC", "material:Si3N4-JTEKT"}


@pytest.mark.parametrize(("choices", "error"), [
    ({"materials": ("氮化硅", "Mystery")}, "Unknown material"),
    ({"materials": ("氮化硅",)}, "No applicable sourced material remains"),
    ({"materials": ("100Cr6", "氮化硅"), "inner_ring_material": "氮化硅"}, "Known material.*not applicable"),
    ({"materials": ("100Cr6", "氮化硅"), "inner_ring_material": "M50"}, "permissions conflict"),
    ({"inner_ring_material": ("100Cr6", "氮化硅")}, "Known material.*not applicable"),
])
def test_material_conflict_unknown_and_inapplicable_are_distinct(choices, error):
    with pytest.raises(DesignInputError, match=error):
        compile_task(_choices(loaded_brief(), **choices), proposal(loaded=True), _OILS)


def test_broad_steel_category_keeps_all_matching_directory_choices():
    brief = _choices(loaded_brief(), materials="轴承钢")
    choice = compile_task(brief, proposal(loaded=True), _OILS).route_choices["inner_ring_material_id"]
    assert choice.authority == "USER_BOUNDED"
    assert set(choice.allowed_values) == {"material:100Cr6-IBC", "material:M50-VIMVAR-NOMINAL"}
    assert "CATEGORY" in choice.source


def test_plan_interval_example_matches_route_schema():
    from bearing_agent_system.bearing_design_agent import _PLAN

    example = _PLAN.split('Example of format only: "omega_llm": ', 1)[1].splitlines()[0].removesuffix(".")
    raw = proposal().model_dump()
    raw["routes"][0]["omega_llm"] = json.loads(example)
    interval = DesignProposal.model_validate(raw).routes[0].omega_llm["Dw_mm"]
    assert (interval.lower, interval.upper) == (14, 18)


def test_approximate_speed_compiles_as_one_point_without_changing_its_source():
    brief = gearbox_brief()
    group = brief.operating["default"]
    speed = group.facts["inner_speed_rpm"].model_copy(update={
        "value": 8000, "authority": Authority.USER_APPROXIMATE, "source": UserSource(turn=6, message="约8000 rpm"),
    })
    group = group.model_copy(update={"facts": group.facts | {"inner_speed_rpm": speed}})
    task = compile_task(brief.model_copy(update={"operating": {"default": group}}), proposal(), _OILS)
    point, = task.operating_cases
    assert point.inner_speed_rpm == 8000
    assert point.field_basis["inner_speed_rpm"].authority == "USER_APPROXIMATE"


def test_design_agent_cannot_override_the_requirement_operating_point():
    raw = proposal().model_dump()
    assert "cases" not in raw
    raw["cases"] = [{"points": {"inner_speed_rpm": 12000, "axial_load_n": 0}}]
    case, = compile_task(gearbox_brief(), DesignProposal.model_validate(raw), _OILS).operating_cases
    assert (case.inner_speed_rpm, case.outer_speed_rpm, case.radial_load_n, case.axial_load_n) == (9000, 0, 4500, 1000)


def test_fit_requires_traceable_fixed_number_and_nondefault_basis():
    fact = RoutePreference(authority="USER_FIXED", selection="内圈配合量 +20 μm",
                           source=UserSource(turn=2, message="内圈配合量 +20 μm"))
    brief = loaded_brief().model_copy(update={"design_choices": {"inner_fit": fact}})
    draft = proposal(loaded=True)
    assert compile_task(brief, draft, _OILS).route_choices["inner_fit_um"].allowed_values == (20,)
    raw = draft.model_dump(mode="json")
    raw["fit_inputs"] = [{"field": "inner_fit_um", "quote": "+20 μm", "value": 20, "reason": "Fixed signed fit"}]
    task = compile_task(brief, DesignProposal.model_validate(raw), _OILS)
    assert task.route_choices["inner_fit_um"].allowed_values == (20,)
    assert route_config(task, draft.routes[0], _OILS).inner_fit_um == 20
    changed = draft.routes[0].model_copy(update={"room_temperature_c": 28})
    with pytest.raises(DesignInputError, match="configuration basis"):
        route_config(task, changed, _OILS)


@pytest.mark.parametrize(("bore", "inner", "outer", "fits"), [
    (30, 800, 0, (25, 0)), (50, 800, 0, (30, 0)), (80, 800, 0, (36, 0)),
    (50, 0, 800, (0, 45)), (50, 800, -300, (30, 45)),
])
def test_fit_reference_follows_rotating_rings_and_size(bore, inner, outer, fits):
    draft = proposal(loaded=True)
    base = compile_task(loaded_brief(), draft, _OILS)
    spec = base.envelope_specs["d_mm"].model_copy(update={"lower": bore, "upper": bore})
    case = base.operating_cases[0].model_copy(update={"inner_speed_rpm": inner, "outer_speed_rpm": outer})
    task = base.model_copy(update={"operating_cases": (case,), "envelope_specs": base.envelope_specs | {"d_mm": spec}})
    config = route_config(task, draft.routes[0], _OILS)
    assert (config.inner_fit_um, config.outer_fit_um) == fits


def test_clearance_context_offers_catalog_ranges_but_keeps_explicit_user_value():
    brief, draft = loaded_brief(), proposal(loaded=True)
    context = engineering_context(brief)["free_clearance_um"]
    assert context["groups_um"] == {"CN": {"lower": 6, "upper": 23}, "C3": {"lower": 18, "upper": 36}}
    fixed = brief.envelope["d_mm"].requested.model_copy(update={"value": 0.004})
    explicit = brief.model_copy(update={"design_values": {"free_clearance_mm": fixed}})
    task = compile_task(explicit, draft, _OILS)
    assert engineering_context(explicit, task)["free_clearance_um"]["interval"] == {"lower": 4, "upper": 4}
    assert task.internal_specs["free_clearance_um"].authority == "USER_FIXED"


def test_signed_outer_fit_survives_route_compilation():
    fact = RoutePreference(authority="USER_FIXED", selection="-10 μm",
                           source=UserSource(turn=2, message="外圈配合−0.01毫米"))
    brief = loaded_brief().model_copy(update={"design_choices": {"outer_fit": fact}})
    draft = proposal(loaded=True)
    config = route_config(compile_task(brief, draft, _OILS), draft.routes[0], _OILS)
    assert (config.inner_fit_um, config.outer_fit_um) == (30, -10)


def test_short_fit_confirmation_compiles_with_its_question_as_evidence():
    quote = "可以。"
    question = "建议内圈过盈0.02毫米，接受吗？"
    fact = RoutePreference(authority="USER_FIXED", selection="20 μm",
                           source=UserSource(turn=2, message=quote, quote=quote, context_quote=question))
    brief = loaded_brief().model_copy(update={"design_choices": {"inner_fit": fact}})
    task = compile_task(brief, proposal(loaded=True), _OILS)
    assert task.route_choices["inner_fit_um"].allowed_values == (20,)
    assert question in task.route_choices["inner_fit_um"].source


def test_saved_g02_configuration_basis_response_compiles():
    path = Path(__file__).resolve().parents[1] / "docs" / "pr05" / "closeout_model_decisions.json"
    calls = json.loads(path.read_text(encoding="utf-8"))["holdout_recheck"]["G02-pallet-roller"]
    fixture = json.loads((path.parent / "holdout_cases.json").read_text(encoding="utf-8"))[1]
    # This archived response predates structured objectives. Confirm them on the requirement side.
    response = SimpleNamespace(content=calls[0]["response"], usage_metadata={})
    replay = SimpleNamespace(bind=lambda **kwargs: SimpleNamespace(invoke=lambda messages: response))
    agent = RequirementAgent(replay)
    turn = agent.respond(fixture["message"])
    assert not turn.ready_for_design
    response.content = json.dumps({"edits": [
        {"field": "preference", "text": "优先降低峰值接触应力", "objective": {"metric": "peak_contact_stress_mpa", "direction": "MIN"}},
        {"field": "preference", "text": "希望寿命长", "objective": {"metric": "life_h", "direction": "MAX"}},
    ]})
    turn = agent.respond("确认最小化峰值接触应力、最大化寿命。")
    assert turn.ready_for_design and len(turn.brief.preferences) == 2
    raw = json.loads(calls[1]["response"])
    saved_case, = raw.pop("cases")
    raw.update(solid_temperature_c=saved_case["solid_temperature_c"], temperature_rationale=saved_case["rationale"])
    draft = DesignProposal.model_validate(raw)
    task = compile_task(turn.brief, draft, _OILS)
    assert len(task.performance_requirements.objectives) == 2
    assert len(task.performance_requirements.constraints) == 2
    for row in draft.routes:
        config = route_config(task, row, _OILS)
        build_route_problem(
            task, TechnicalRoute(route_id=row.route_id, discrete_config=config, source=row.rationale),
            omega_llm=row.omega_llm, recommendation_source=row.rationale, stage_control=_CONTROL,
        )
        assert config.inner_fit_um == 30 and config.outer_fit_um == 0 and config.room_temperature_c == 25
        raw_basis = next(entry["configuration_basis"] for entry in raw["routes"] if entry["route_id"] == row.route_id)
        for field, text in row.configuration_basis.items():
            assert text.splitlines() == [raw_basis[field]["reason"], raw_basis[field]["research_assumption"]]


def test_configuration_explanation_cannot_supply_or_override_a_fit():
    fact = RoutePreference(authority="USER_FIXED", selection="内圈配合量 +20 μm",
                           source=UserSource(turn=2, message="内圈配合量 +20 μm"))
    brief = loaded_brief().model_copy(update={"design_choices": {"inner_fit": fact}})
    raw = proposal(loaded=True).model_dump(mode="json")
    raw["fit_inputs"] = [{"field": "inner_fit_um", "quote": "+20 μm", "value": 20, "reason": "Fixed signed fit"}]
    raw["routes"][0]["configuration_basis"] = {
        "inner_fit_um": {"reason": "Study fit", "research_assumption": "Approximate", "value": 50},
    }
    draft = DesignProposal.model_validate(raw)
    task = compile_task(brief, draft, _OILS)
    assert route_config(task, draft.routes[0], _OILS).inner_fit_um == 20
    raw["routes"][0]["inner_fit_um"] = 50
    amended = DesignProposal.model_validate(raw).routes[0]
    config = route_config(task, amended, _OILS)
    with pytest.raises(ValueError, match="inner_fit_um"):
        build_route_problem(task, TechnicalRoute(route_id=amended.route_id, discrete_config=config,
                                                 source=amended.rationale),
                            omega_llm=amended.omega_llm, recommendation_source=amended.rationale,
                            stage_control=_CONTROL)


@pytest.mark.parametrize("scenario", [
    "populated", "single", "empty", "task", "route", "configuration", "settings",
    "empty_duplicate", "empty_configuration", "empty_settings", "empty_serialized",
    "serialized_stage", "serialized_candidate", "decline", "decline_wrong_field",
])
def test_revision_accepts_engine_stage_and_preserves_unchanged_route(tmp_path, monkeypatch, scenario):
    directory = tmp_path / "Resource"
    directory.mkdir()
    (directory / "lubricantDB.csv").write_text("oilName\nVG32\nVG46\n", encoding="utf-8")

    def dry_case(problem, candidate, case, specs, base_metrics, settings):
        return CaseEvaluation(case_id=case.case_id, state="EVALUATED", checks=(), metrics=base_metrics)

    monkeypatch.setattr("bearing_agent_system.engineering_evaluation._run_case", dry_case)
    initial = proposal(loaded=True)
    first = initial.routes[0]
    backup = first.model_copy(update={"route_id": "backup", "lubricant_id": "lubricant:VG46"})
    initial = initial.model_copy(update={"routes": (first, backup)})
    revised = first.model_copy(update={"omega_llm": first.omega_llm | {"Dw_mm": Interval(lower=19, upper=21)}})

    def select(request):
        route = request["routes"][0]
        return {"lead_route_id": route["route"]["route_id"], "evidence_ids": [route["candidates"][0]["id"]],
                "rationale": "Screening"}

    revision_response = {"routes": [revised.model_dump(mode="json")]}
    if scenario.startswith("decline"):
        revision_response = {"routes": [], "feedback_decline": {
            "affected_fields": ["Dw_mm" if scenario == "decline" else "B_mm"],
            "reason": "This contrast does not support narrowing the ball diameter interval",
        }}
    model = _ScriptedModel(initial.model_dump(mode="json"), select, revision_response, select)
    agent = BearingDesignAgent(model)
    settings = PhysicalRunSettings(tmp_path, tmp_path / "reference", tmp_path / "runs")
    brief = loaded_brief()
    previous = agent.design(brief, settings=settings, stage_control=_CONTROL)
    assert previous.lead and len(previous.screens) == 2
    engine = DGBBaselineEngine(settings)
    state = engine.start(previous.lead.problem, _CONTROL.seed, coarse_results=previous.lead.evidence.candidates)
    stage, _ = engine.run_stage(previous.lead.problem, state, StageLimits(max_proposals=80, max_evaluations=1))
    new = stage.candidates[0]
    assert new.candidate_id not in {item.candidate_id for item in previous.lead.evidence.candidates}
    evidence = stage
    expected_error = None
    if scenario == "single":
        evidence = new
    if scenario in ("task", "route", "configuration", "empty_configuration"):
        expected_error = "task, route and effective configuration"
    if scenario in ("settings", "empty_settings", "serialized_candidate", "serialized_stage"):
        expected_error = "physical run settings"
    if scenario == "empty_serialized":
        expected_error = "task and route provenance"
    if scenario == "task":
        evidence = new.model_copy(update={"task_signature": "foreign task"})
    if scenario == "route":
        evidence = new.model_copy(update={"route_id": "different route"})
    if scenario == "configuration":
        route = previous.lead.problem.route
        changed = route.model_copy(update={
            "discrete_config": route.discrete_config.model_copy(update={"lubricant_id": "lubricant:VG46"}),
        })
        evidence = new.model_copy(update={"candidate_id": candidate_identity(changed, new.candidate)})
    if scenario == "settings":
        other = replace(settings, timeout_s=settings.timeout_s + 1)
        evidence = evaluate_candidate(previous.lead.problem, new.candidate, other)
    if scenario.startswith("empty"):
        def stalled(*args):
            if scenario == "empty_duplicate":
                return new.candidate
            raise DesignSpaceError("No valid proposal")

        with monkeypatch.context() as patch:
            patch.setattr("bearing_agent_system.optimization_engine._propose", stalled)
            evidence, _ = engine.run_stage(previous.lead.problem, state, StageLimits(max_proposals=3, max_evaluations=1))
        assert not evidence.candidates
        if scenario == "empty_configuration":
            signature, identifier, config = evidence.source_identity
            evidence._source_identity = (signature, identifier, config.model_copy(update={"lubricant_id": "lubricant:VG46"}))
        if scenario == "empty_settings":
            settings = replace(settings, timeout_s=settings.timeout_s + 1)
    if scenario == "serialized_candidate":
        evidence = new
    feedback = DesignFeedback(route_id="steel", note="Use later candidate evidence", evidence=(evidence,),
                              affected_fields=("Dw_mm",))
    if "serialized" in scenario:
        feedback = DesignFeedback.model_validate_json(feedback.model_dump_json())
    result = agent.design(brief, settings=settings, stage_control=_CONTROL, previous=previous, feedback=feedback)
    if scenario.startswith("decline"):
        assert result.screens[0].evidence is previous.screens[0].evidence
        if scenario == "decline":
            assert result.lead and result.feedback_decline.affected_fields == ("Dw_mm",)
            assert model.requests[2]["feedback"]["affected_fields"] == ["Dw_mm"]
        else:
            assert result.lead is None and "requested adjustment fields" in result.blockers[0]
        return
    if expected_error:
        assert result.blockers and expected_error in result.blockers[0]
        assert result.lead is None
        if scenario != "empty_settings":
            assert result.backup_route_ids == ("steel", "backup")
            assert result.screens[1].evidence is previous.screens[1].evidence
        assert len(model.requests) == 2
        return
    assert result.lead and result.lead.problem.omega_init != previous.lead.problem.omega_init
    assert result.screens[1].evidence is previous.screens[1].evidence
    prompt = model.requests[2]["feedback"]
    if scenario in ("empty", "empty_duplicate"):
        assert prompt["stages"][0]["evaluations"] == 0
        reason = "DUPLICATE" if scenario == "empty_duplicate" else "EMPTY_OR_INCOMPATIBLE_PROPOSAL"
        assert prompt["stages"][0]["rejected"] == {reason: 3}
        assert prompt["stages"][0]["stop_reason"] == "PROPOSAL_LIMIT"
        return
    if scenario == "single":
        assert prompt["representative_candidates"][0]["candidate_id"] == new.candidate_id
        return
    assert prompt["stages"][0]["stage_id"] == stage.stage_id
    assert prompt["stages"][0]["improved"] == stage.improved
    assert prompt["stages"][0]["stop_reason"] == stage.stop_reason
    assert prompt["representative_candidates"][0]["candidate_id"] == new.candidate_id
    assert prompt["representative_candidates"][0]["cases"]


def test_first_response_pump_ring_choices_compile_without_restricting_ball():
    quote = "套圈材料允许在常规轴承钢和M50高温轴承钢之间选择"
    edits = [{"field": k, "authority": "USER_BOUNDED", "quote": quote,
              "options": ["常规轴承钢", "M50高温轴承钢"]}
             for k in ("outer_ring_material", "inner_ring_material")]
    responses = iter([{"edits": edits}])
    model = SimpleNamespace(bind=lambda **kw: SimpleNamespace(invoke=lambda messages: SimpleNamespace(
        content=json.dumps(next(responses)), usage_metadata={},
    )))
    agent = RequirementAgent(model)
    agent.brief = loaded_brief().model_copy(update={"design_choices": {}})
    turn = agent.respond(quote)
    assert turn.ready_for_design and not turn.rejected
    choices = compile_task(turn.brief, proposal(loaded=True), _OILS).route_choices
    for name in ("inner_ring_material_id", "outer_ring_material_id"):
        assert choices[name].allowed_values == ("material:100Cr6-IBC", "material:M50-VIMVAR-NOMINAL")
    assert choices["ball_material_id"].authority == "AGENT_DECIDED"


@pytest.mark.parametrize("recover", [True, False])
def test_selection_retry_reuses_evaluated_screen_and_never_invents_lead(tmp_path, monkeypatch, recover):
    directory = tmp_path / "Resource"
    directory.mkdir()
    (directory / "lubricantDB.csv").write_text("oilName\nVG32\n", encoding="utf-8")
    calls = []

    def dry_case(problem, candidate, case, specs, base_metrics, settings):
        calls.append(candidate)
        return CaseEvaluation(case_id=case.case_id, state="EVALUATED", checks=(), metrics=base_metrics)

    monkeypatch.setattr("bearing_agent_system.engineering_evaluation._run_case", dry_case)

    def select(request):
        assert calls and request["routes"] == model.requests[1]["routes"]
        if len(model.requests) == 3:
            assert request["correction"]
        row = request["routes"][0]
        return {"lead_route_id": row["route"]["route_id"], "evidence_ids": [row["candidates"][0]["id"]]}

    invalid = {"lead_route_id": "steel", "evidence_ids": []}
    model = _ScriptedModel(proposal(loaded=True).model_dump(mode="json"), invalid, select if recover else invalid, select)
    agent = BearingDesignAgent(model)
    settings = PhysicalRunSettings(tmp_path, tmp_path / "reference", tmp_path / "runs")
    brief = loaded_brief()
    result = agent.design(brief, settings=settings, stage_control=_CONTROL)
    assert len(model.requests) == 3
    assert len(calls) == sum(len(row.cases) for screen in result.screens for row in screen.evidence.candidates)
    if not recover:
        assert result.blockers and not result.lead and result.screens
        before = len(calls)
        result = agent.design(brief, settings=settings, stage_control=_CONTROL, previous=result)
        assert len(calls) == before and len(model.requests) == 4
    assert result.lead and not result.blockers and result.recommendation.evidence_ids


def test_revision_rejects_silent_empty_and_reuses_coarse_on_box_only_change(tmp_path, monkeypatch):
    directory = tmp_path / "Resource"
    directory.mkdir()
    (directory / "lubricantDB.csv").write_text("oilName\nVG32\n", encoding="utf-8")
    calls = []

    def dry_case(problem, candidate, case, specs, base_metrics, settings):
        calls.append(candidate)
        return CaseEvaluation(case_id=case.case_id, state="EVALUATED", checks=(), metrics=base_metrics)

    monkeypatch.setattr("bearing_agent_system.engineering_evaluation._run_case", dry_case)
    initial = proposal(loaded=True)
    revised = initial.routes[0].model_copy(
        update={"omega_llm": initial.routes[0].omega_llm | {"Dw_mm": Interval(lower=19, upper=21)}},
    )

    def select(request):
        route = request["routes"][0]
        return {"lead_route_id": route["route"]["route_id"], "evidence_ids": [route["candidates"][0]["id"]]}

    model = _ScriptedModel(
        initial.model_dump(mode="json"), select,
        {"routes": []},  # silent empty revision without feedback_decline -> blocked
        {"routes": [revised.model_dump(mode="json")]},  # box-only revision -> reuses coarse & skips _select
    )
    agent = BearingDesignAgent(model)
    settings = PhysicalRunSettings(tmp_path, tmp_path / "reference", tmp_path / "runs")
    brief = loaded_brief()
    first = agent.design(brief, settings=settings, stage_control=_CONTROL)
    coarse_calls = len(calls)
    fb = DesignFeedback(route_id="steel", note="adjust Dw", evidence=(first.lead.evidence,), affected_fields=("Dw_mm",))
    silent = agent.design(brief, settings=settings, stage_control=_CONTROL, previous=first, feedback=fb)
    assert silent.blockers and not silent.lead
    updated = agent.design(brief, settings=settings, stage_control=_CONTROL, previous=first, feedback=fb)
    assert not updated.blockers and updated.lead.problem.omega_init != first.lead.problem.omega_init
    assert len(calls) == coarse_calls  # zero redundant coarse RoBAS calls
    assert len(model.requests) == 4  # skipped redundant _select LLM call on existing-route revision
