import json
from types import SimpleNamespace

import pytest

from bearing_agent_system.requirement_agent import RequirementAgent


class _Model:
    def __init__(self, *turns):
        self.turns = iter(turns)

    def bind(self, **config):
        assert config["response_format"] == {"type": "json_object"}
        return self

    def invoke(self, messages):
        turn = next(self.turns)
        if isinstance(turn, dict):
            turn = turn | {"edits": [{"quote": messages[-1]["content"]} | edit for edit in turn.get("edits", [])]}
        return SimpleNamespace(content=turn if isinstance(turn, str) else json.dumps(turn),
                               usage_metadata={"input_tokens": 10, "output_tokens": 8, "total_tokens": 18})


def _num(field, value, unit, **extra):
    return {"field": field, "value": value, "unit": unit, "authority": "USER_FIXED"} | extra


def _bound(field, upper, **extra):
    return {"field": field, "upper": upper, "unit": "mm", "authority": "USER_BOUNDED"} | extra


def _turn(*edits, questions=()):
    return {"edits": list(edits), "questions": list(questions)}


def _question(text, field, unit, **ref):
    return {"text": text, "target": {"field": field, **ref}, "unit": unit}


_MESSAGE = ("我在齿轮箱用。内径50mm，外径110mm，宽27mm。内圈6000rpm，外圈固定。"
            "单轴承径向5kN，无轴向载荷。环境45℃，进油55℃。优先功耗。")
_EDITED = (
    {"field": "application", "text": "齿轮箱"},
    _num("d_mm", 50, "mm"), _num("D_mm", 110, "mm"), _num("B_mm", 27, "mm"),
    _num("inner_speed_rpm", 6000, "rpm"),
    _num("outer_speed_rpm", 0, "rpm", implicit_zero=True, quote="外圈固定"),
    _num("radial_load_n", 5000, "N"),
    _num("axial_load_n", 0, "N", implicit_zero=True, quote="无轴向载荷"),
    _num("ambient_temperature_c", 45, "℃"), _num("oil_inlet_temperature_c", 55, "℃"),
    {"field": "preference", "text": "优先功耗"},
)


@pytest.mark.parametrize("withdraw", [False, True])
def test_grounded_first_material_lock_blocks_until_corrected_or_withdrawn(withdraw):
    quote = "两套圈必须用高温轴承钢M50"
    fields = ("inner_ring_material", "outer_ring_material")
    def choices(text, authority, citation):
        return [{"field": field, "authority": authority, "text": text, "quote": citation} for field in fields]

    correction = "撤回两套圈的M50要求，套圈材料交给你" if withdraw else "确认两套圈均固定使用M50"
    last = _turn(*choices(None if withdraw else "M50", "AGENT_DECIDED" if withdraw else "USER_FIXED", correction))
    if withdraw:
        last.update(clarification_withdrawn=True, resolution_quote=correction)
    agent = RequirementAgent(_Model(
        _turn(*_EDITED, *choices("M50-VIMVAR-NOMINAL", "USER_BOUNDED", quote)),
        _turn(*choices(None, "AGENT_DECIDED", "其他材料你来定")), last,
    ))
    rejected = agent.respond(_MESSAGE + quote)
    assert not rejected.ready_for_design and not rejected.brief.design_choices
    assert {row.field for row in rejected.rejected} == set(fields)
    assert "内圈材料" in rejected.reply and "外圈材料" in rejected.reply
    assert not agent.respond("其他材料你来定").ready_for_design
    fixed = agent.respond(correction)
    assert fixed.ready_for_design and not fixed.rejected
    for field in fields:
        assert fixed.brief.design_choices[field].authority == ("AGENT_DECIDED" if withdraw else "USER_FIXED")
        assert fixed.brief.design_choices[field].selection == (None if withdraw else "M50")


def test_first_turn_invented_material_edit_does_not_create_a_lock():
    agent = RequirementAgent(_Model(_turn(*_EDITED,
        {"field": "inner_ring_material", "authority": "USER_FIXED", "text": "M50", "quote": "我在齿轮箱用"},
        {"field": "outer_ring_material", "authority": "USER_FIXED", "text": "M50", "quote": "两套圈必须M50"},
    )))
    turn = agent.respond(_MESSAGE)
    assert turn.ready_for_design and not turn.brief.design_choices
    assert {edit.field for edit in turn.rejected} == {"inner_ring_material", "outer_ring_material"}


@pytest.mark.parametrize(("field", "quote", "raw", "standard", "expected"), [
    ("lubrication_mode", "采用油润滑方式", "油润滑方式", "oil", "oil"),
    ("lubrication_mode", "使用oil lubrication", "oil lubrication", "oil", "oil"),
    ("inner_ring_material", "两个套圈都采用M50钢", "M50钢", "material:M50-VIMVAR-NOMINAL", "M50钢"),
    ("outer_ring_material", "两个套圈都采用M50钢", "M50", "M50-VIMVAR-NOMINAL", "M50钢"),
    ("ball_material", "滚动体采用氮化硅陶瓷", "氮化硅陶瓷", "material:Si3N4-JTEKT", "氮化硅陶瓷"),
    ("ball_material", "滚动体采用氮化硅陶瓷", "氮化硅陶瓷", "陶瓷", "氮化硅陶瓷"),
    ("inner_ring_material", "套圈用高温轴承钢", "高温轴承钢", "轴承钢", "高温轴承钢"),
    ("lubricant", "油牌号为ISO VG 32", "ISO VG 32", "lubricant:VG32", "VG32"),
    ("lubricant", "用SAE10W-30", "SAE10W-30", "lubricant:SAE 10W-30", "SAE 10W-30"),
    ("inner_fit", "内圈过盈0.02毫米", "0.02毫米", "20 μm", "20 μm"),
])
def test_raw_and_standard_choices_share_user_evidence(field, quote, raw, standard, expected):
    for text in (raw, standard):
        edit = {"field": field, "text": text, "quote": quote, "authority": "USER_FIXED"}
        turn = RequirementAgent(_Model(_turn(*_EDITED, edit))).respond(_MESSAGE + quote)
        selected = turn.brief.design_choices[field]
        assert turn.ready_for_design and not turn.rejected
        assert selected.selection == expected and selected.authority == "USER_FIXED"
        assert selected.source.quote == quote and selected.source.message == _MESSAGE + quote


@pytest.mark.parametrize(("field", "text", "message", "quote", "ready"), [
    ("lubrication_mode", "oil", "油润滑怎么样？", "油润滑", True),
    ("lubrication_mode", "oil", "不用油润滑", "油润滑", False),
    ("ball_material", "material:Si3N4-JTEKT", "不要使用氮化硅陶瓷球", "氮化硅陶瓷球", False),
    ("inner_ring_material", "M50", "优先考虑M50", "M50", True),
    ("lubrication_mode", "oil", "润滑油牌号你们选", "润滑油牌号你们选", True),
])
def test_real_citation_does_not_make_a_nonbinding_or_negated_choice_authorized(field, text, message, quote, ready):
    agent = RequirementAgent(_Model(_turn(*_EDITED), _turn({
        "field": field, "text": text, "quote": quote, "authority": "USER_FIXED",
    })))
    assert agent.respond(_MESSAGE).ready_for_design
    turn = agent.respond(message)
    assert turn.ready_for_design is ready and not turn.brief.design_choices
    assert turn.rejected[0].field == field


def test_existing_exclusion_clarification_blocks_and_can_be_withdrawn():
    message = "不要用陶瓷球"
    withdrawal = "撤回不准用陶瓷的要求，球材交给你们定。"
    agent = RequirementAgent(_Model(_turn(*_EDITED) | {"clarification": {
        "question": "现在不能直接表达排除类别。允许哪些滚动体材料？",
        "targets": [{"field": "ball_material"}], "quote": message,
    }}, _turn({"field": "ball_material", "authority": "AGENT_DECIDED", "quote": withdrawal}) | {
        "clarification_withdrawn": True, "resolution_quote": withdrawal,
    }))
    assert not agent.respond(_MESSAGE + message).ready_for_design
    turn = agent.respond(withdrawal)
    assert turn.ready_for_design and turn.brief.design_choices["ball_material"].authority == "AGENT_DECIDED"


def test_sourced_exclusion_with_invalid_authority_still_blocks_handoff():
    message = "不要使用陶瓷球；润滑方式目前还没定。"
    draft = {"field": "ball_material", "operation": "set", "text": "不使用陶瓷球",
             "authority": "USER_EXCLUDED", "quote": "不要使用陶瓷球"}
    agent = RequirementAgent(_Model(_turn(*_EDITED, draft)))
    turn = agent.respond(_MESSAGE + message)
    assert not turn.ready_for_design and "滚动体材料" in turn.blockers[0]
    assert not turn.brief.design_choices and turn.rejected[0].field == "ball_material"


def test_clear_withdrawal_can_resolve_choice_without_exact_model_flag():
    exclusion = "不要使用陶瓷球"
    vague = "还是等等，球材由你们定吗？"
    confirmed = "撤回刚才不许用陶瓷球的要求，球材由你们定。"

    def resolution(quote):
        return _turn({"field": "ball_material", "authority": "AGENT_DECIDED", "quote": "球材由你们定"}) | {
            "clarification_resolved": True, "resolution_quote": quote,
        }

    agent = RequirementAgent(_Model(_turn(*_EDITED, {
        "field": "ball_material", "authority": "USER_EXCLUDED", "text": "陶瓷球", "quote": exclusion,
    }), resolution(vague), resolution(confirmed)))
    assert not agent.respond(_MESSAGE + exclusion).ready_for_design
    assert not agent.respond(vague).ready_for_design
    turn = agent.respond(confirmed)
    assert turn.ready_for_design and turn.brief.design_choices["ball_material"].authority == "AGENT_DECIDED"


def test_wrong_first_fit_conversion_rejects_and_blocks_handoff():
    quote = "内圈过盈0.02毫米"
    turn = RequirementAgent(_Model(_turn(*_EDITED, {
        "field": "inner_fit", "authority": "USER_FIXED", "text": "200 μm", "quote": quote,
    }))).respond(_MESSAGE + quote)
    assert not turn.ready_for_design and "内圈配合" in turn.blockers[0]
    assert not turn.brief.design_choices


@pytest.mark.parametrize("representation", [{"text": "70℃"}, {"value": "70℃"}, {"value": 70, "unit": "degC"}])
def test_fixed_solid_reference_survives_use_of_reference_delegation_field(representation):
    quote = "本次计算采用70℃的给定套圈参考温度"
    edit = {"field": "reference_temperature", "authority": "USER_FIXED", "quote": quote} | representation
    turn = RequirementAgent(_Model(_turn(*_EDITED, edit))).respond(_MESSAGE + quote)
    assert turn.ready_for_design and not turn.rejected
    assert "reference_temperature" not in turn.brief.design_choices
    fact = turn.brief.operating["default"].facts["requested_reference_temperature_c"]
    assert (fact.value, fact.unit, fact.authority, fact.source.quote) == (70, "degC", "USER_FIXED", quote)


def test_wrong_first_fixed_reference_value_blocks_design():
    quote = "这次计算的固体参考温度用70℃"
    edit = {"field": "reference_temperature", "authority": "USER_FIXED", "quote": quote, "text": "80℃"}
    agent = RequirementAgent(_Model(_turn(*_EDITED, edit), _turn(_num("requested_reference_temperature_c", 70, "℃"))))
    rejected = agent.respond(_MESSAGE + quote)
    assert not rejected.ready_for_design and "给定套圈参考温度" in rejected.blockers[0]
    assert rejected.rejected[0].field == "requested_reference_temperature_c"
    assert agent.respond(quote).ready_for_design


def test_ambient_temperature_never_falls_back_to_fixed_reference():
    edit = {"field": "reference_temperature", "authority": "USER_FIXED", "quote": "环境45℃", "text": "45℃"}
    turn = RequirementAgent(_Model(_turn(*_EDITED, edit))).respond(_MESSAGE)
    facts = turn.brief.operating["default"].facts
    assert turn.rejected[0].field == "reference_temperature"
    assert "requested_reference_temperature_c" not in facts and facts["ambient_temperature_c"].value == 45


def test_reference_temperature_question_is_not_a_fixed_condition():
    quote = "套圈参考温度70℃"
    edit = {"field": "reference_temperature", "authority": "USER_FIXED", "quote": quote, "text": "70℃"}
    turn = RequirementAgent(_Model(_turn(*_EDITED, edit))).respond(_MESSAGE + f"{quote}怎么样？")
    assert "requested_reference_temperature_c" not in turn.brief.operating["default"].facts


def test_unrelated_real_quote_cannot_authorize_release_of_material_lock():
    quote = "内圈固定M50"
    agent = RequirementAgent(_Model(_turn(*_EDITED, {
        "field": "inner_ring_material", "authority": "USER_FIXED", "text": "M50", "quote": quote,
    }), _turn({"field": "inner_ring_material", "operation": "remove", "authorization": "explicit"})))
    assert agent.respond(_MESSAGE + quote).ready_for_design
    turn = agent.respond("齿轮箱继续按现有需求设计。")
    assert turn.rejected and turn.brief.design_choices["inner_ring_material"].selection == "M50"


@pytest.mark.parametrize("mode", ["collaborative", "autonomous"])
def test_ready_same_turn_with_typed_raw_conditions_and_delegation(mode):
    agent = RequirementAgent(_Model(_turn(
        *_EDITED, {"field": "materials", "authority": "AGENT_DECIDED"},
        questions=("材料型号确定了吗？",),
    )), mode=mode)
    result = agent.respond(_MESSAGE + "材料你们定。")
    assert result.ready_for_design and not result.questions and result.brief.revision == 1
    facts = result.brief.operating["default"].facts
    assert facts["radial_load_n"].value == 5000 and facts["axial_load_n"].value == 0
    assert facts["ambient_temperature_c"].value == 45 and facts["oil_inlet_temperature_c"].value == 55
    assert "requested_reference_temperature_c" not in facts
    assert result.brief.design_choices["materials"].authority == "AGENT_DECIDED"
    assert not result.brief.design_values


def test_numeric_grounding_preserves_other_facts_and_disallows_bad_units_or_guesses():
    agent = RequirementAgent(_Model(_turn(
        {"field": "application", "text": "电机"},
        _num("inner_speed_rpm", 6000, "rpm", quote="电机可能12000rpm"),
        _num("radial_load_n", 5, "N", quote="径向5kN"),
        _num("ambient_temperature_c", 45, "℃", quote="环境45℃"),
        _num("requested_reference_temperature_c", 45, "℃", quote="套圈参考温度45℃"),
        _num("outer_speed_rpm", 0, "rpm", quote="外圈我也不清楚"),
        _num("B_mm", 25, "mm", quote="环境45℃"),
    )))
    text = "电机可能12000rpm，径向5kN，环境45℃。外圈我也不清楚。"
    result = agent.respond(text)
    assert set(result.changed) == {"application", "ambient_temperature_c"}
    assert {item.field for item in result.rejected} == {
        "inner_speed_rpm", "radial_load_n", "requested_reference_temperature_c",
        "outer_speed_rpm", "B_mm",
    }
    assert not result.ready_for_design and len(result.questions) <= 2


def test_soft_boundary_revision_conflict_recovery_and_same_context_unit():
    agent = RequirementAgent(_Model(
        _turn(*[e for e in _EDITED if e["field"] != "D_mm"],
              _bound("D_mm", 100, authority="USER_SOFT_BOUND", quote="外径最好不超过100mm"),
              _bound("D_mm", 112, scope="absolute", quote="绝对安装上限112mm")),
        _turn(), _turn(_bound("D_mm", 108, authority="USER_SOFT_BOUND", operation="replace",
                             authorization="explicit")),
        _turn(_bound("D_mm", 115, authority="USER_SOFT_BOUND", operation="replace", authorization="explicit"),
              _num("radial_load_n", 4, "kN", operation="replace")),
        {"resolve_conflicts": ["D_mm"], "resolution_quote": "先撤回刚才115的设想"},
    ))
    initial = agent.respond(_MESSAGE.replace("外径110mm", "外径最好不超过100mm，绝对安装上限112mm"))
    assert initial.ready_for_design
    hypothetical = agent.respond("先别改，放到108会怎样？")
    assert hypothetical.brief == initial.brief
    widened = agent.respond("外径软限现在放到108吧。")
    assert widened.ready_for_design
    assert widened.brief.envelope["D_mm"].requested.upper == 108
    conflicted = agent.respond("外径软限改115毫米，另外径向改4kN。")
    assert not conflicted.ready_for_design and conflicted.questions
    assert conflicted.brief.envelope["D_mm"] == widened.brief.envelope["D_mm"]
    assert conflicted.brief.operating["default"].facts["radial_load_n"].value == 4000
    clear = agent.respond("先撤回刚才115的设想，其他保持现状。")
    assert clear.ready_for_design and clear.brief == conflicted.brief


def test_invalid_model_output_and_invalid_edits_do_not_overwrite_facts():
    agent = RequirementAgent(_Model(
        _turn(*_EDITED),
        " ", _turn(_num("d_mm", 52, "mm"), {"field": "radial_load_n", "value": True},
                   {"field": "preference", "text": "寿命尽可能长"}),
    ))
    baseline = agent.respond(_MESSAGE)
    failed = agent.respond("我想再看一下。")
    assert failed.error_type and failed.brief == baseline.brief and not failed.ready_for_design
    partly = agent.respond("内径52毫米。寿命尽可能长。")
    assert set(partly.changed) == {"preference"}
    assert partly.brief.envelope["d_mm"] == baseline.brief.envelope["d_mm"]
    assert {r.field for r in partly.rejected} == {"radial_load_n", "d_mm"}


def test_conflicting_set_blocks_handoff_without_overwriting_dimensions():
    request = _turn(_bound("D_mm", 48))
    request["clarification"] = {"question": "哪一个尺寸正确？", "quote": "外径必须不超过48mm"}
    request["reply"] = "已将外径改为48mm。"
    agent = RequirementAgent(_Model(_turn(*_EDITED), request,
                                    {"resolve_conflicts": ["D_mm"], "resolution_quote": "错误要求撤回"}))
    initial = agent.respond(_MESSAGE)
    conflict = agent.respond("内径不改，外径必须不超过48mm。")
    assert not conflict.ready_for_design and conflict.questions and conflict.brief == initial.brief
    assert "已将外径改为" not in conflict.reply
    withdrawn = agent.respond("48毫米的错误要求撤回，保留原来的外径。")
    assert withdrawn.ready_for_design and withdrawn.brief == initial.brief


def test_zero_from_current_language_and_short_confirmation_needs_real_sources():
    question = "外圈是固定的吗？"
    agent = RequirementAgent(_Model(
        _turn(_num("outer_speed_rpm", 0, "rpm", implicit_zero=True, quote="外圈固定"),
              _num("axial_load_n", 0, "N", implicit_zero=True, quote=None),
              questions=(_question(question, "outer_speed_rpm", "rpm"),)),
        _turn(_num("outer_speed_rpm", 0, "rpm", implicit_zero=True, quote="是的。", context_quote=question),
              _num("axial_load_n", 0, "N", implicit_zero=True, quote="它就是纯径向吃力的")),
    ))
    denied = agent.respond("外圈不是固定的，轴向载荷还不清楚。")
    assert {edit.field for edit in denied.rejected} == {"outer_speed_rpm", "axial_load_n"}
    explicit = agent.respond("是的。它就是纯径向吃力的。")
    assert set(explicit.changed) == {"outer_speed_rpm", "axial_load_n"}
    assert explicit.brief.operating["default"].facts["outer_speed_rpm"].source.context_quote == question


def test_grounded_semantic_clarification_blocks_until_resolved_without_new_confirmation():
    question = "低于100mm的限值能取100mm吗？"
    agent = RequirementAgent(_Model(
        _turn(*_EDITED), {"clarification": {"question": question, "quote": "严格低于100mm"}},
        {"reply": "保持原条件。"}, {"clarification_resolved": True, "reply": "按原条件继续。",
                                  "resolution_quote": "新的限制作废"},
    ))
    initial = agent.respond(_MESSAGE)
    pending = agent.respond("另有一种方案可能要求外径严格低于100mm，先确认能不能这样限定。")
    assert pending.questions == (question,) and not pending.ready_for_design and pending.brief == initial.brief
    assert not agent.respond("先给我看看已有条件。").ready_for_design
    resolved = agent.respond("新的限制作废，我沿用原来的外径条件。")
    assert resolved.ready_for_design and not resolved.questions and resolved.brief == initial.brief


def test_external_clarification_can_ask_without_turning_a_ready_brief_into_a_blocker():
    question = "外径还可以协商吗？"
    agent = RequirementAgent(_Model(_turn(*_EDITED), _turn(questions=(question,))))
    initial = agent.respond(_MESSAGE)
    result = agent.respond("先看看当前方案。", clarification_hint="如有必要可询问外径放宽权限")
    assert result.ready_for_design and result.questions == (question,) and result.brief == initial.brief


def test_explicit_cases_share_only_user_stated_default_conditions():
    agent = RequirementAgent(_Model(_turn(
        *[e for e in _EDITED if e["field"] != "inner_speed_rpm"],
        _num("inner_speed_rpm", 3000, "rpm", case="低速"),
        _num("inner_speed_rpm", 6000, "rpm", case="高速"),
    )))
    result = agent.respond(_MESSAGE.replace("内圈6000rpm", "内圈低速3000rpm、高速6000rpm"))
    assert result.ready_for_design
    assert tuple(result.brief.operating) == ("default", "低速", "高速")
    assert result.brief.operating["高速"].facts["inner_speed_rpm"].value == 6000
    assert "radial_load_n" not in result.brief.operating["高速"].facts


def test_range_chinese_units_and_explicit_hard_requirements():
    agent = RequirementAgent(_Model(_turn(
        _num("d_mm", 4, "厘米", quote="孔四厘米"),
        _bound("B_mm", 22, lower=18, quote="宽18到22毫米"),
        {"field": "inner_speed_rpm", "lower": 6000, "upper": 12000, "unit": "rpm",
         "authority": "USER_BOUNDED", "quote": "内圈6000-12000rpm"},
        {"field": "life_h", "lower": 20000, "unit": "小时", "authority": "USER_BOUNDED", "quote": "至少两万小时"},
        {"field": "materials", "authority": "USER_BOUNDED", "options": ["M50", "100Cr6"]},
    )))
    result = agent.respond("孔四厘米，宽18到22毫米，内圈6000-12000rpm，寿命必须至少两万小时，材料M50或100Cr6。")
    assert result.brief.envelope["d_mm"].requested.value == 40
    assert result.brief.envelope["B_mm"].requested.bounds() == (18, 22)
    assert result.brief.operating["default"].facts["inner_speed_rpm"].bounds() == (6000, 12000)
    assert result.brief.quantitative_requirements[0].limit.lower == 20000
    assert result.brief.design_choices["materials"].options == ("M50", "100Cr6")


def test_short_number_uses_quoted_context_and_preserves_answer_with_update():
    question = "安装内径是多少毫米？"
    update = _turn(_num("d_mm", 50, "mm", quote="50", context_quote=question))
    update["reply"] = "孔径与轴配合有关。"
    agent = RequirementAgent(_Model(_turn(questions=(_question(question, "d_mm", "mm"),)), update))
    agent.respond("我得找一下孔径。")
    result = agent.respond("50。这个尺寸是干嘛的？")
    assert result.brief.envelope["d_mm"].requested.value == 50
    assert result.reply == "孔径与轴配合有关。"
    no_context = RequirementAgent(_Model(_turn(_num("d_mm", 50, "mm", quote="50", context_quote="50"))))
    assert no_context.respond("50").rejected
    same_turn = RequirementAgent(_Model(_turn(
        _num("oil_inlet_temperature_c", 60, "degC", quote="60", context_quote="进油60摄氏度"),
    )))
    assert same_turn.respond("进油60摄氏度，别当室温。").changed == ("oil_inlet_temperature_c",)


def test_fabricated_update_with_real_but_unrelated_quote_cannot_supply_numeric_value():
    agent = RequirementAgent(_Model(
        _turn(*_EDITED),
        _turn(_num("D_mm", 95, "mm", quote="先别动", operation="replace"),
              {"field": "d_mm", "operation": "remove", "quote": "撤回内径"},
              {"field": "materials", "authority": "AGENT_DECIDED", "quote": "材料交给你们"}),
    ))
    before = agent.respond(_MESSAGE)
    result = agent.respond("先别动，我只是想看一眼。")
    assert result.brief == before.brief
    assert {edit.field for edit in result.rejected} == {"D_mm", "d_mm", "materials"}


def test_open_envelope_can_be_delegated_but_unresolved_interface_still_blocks():
    base = [edit for edit in _EDITED if edit["field"] not in ("d_mm", "D_mm", "B_mm")]
    delegated = [{"field": name, "authority": "AGENT_DECIDED", "quote": "外径和宽度由你们设计"}
                 for name in ("D_mm", "B_mm")]
    question = "已经安装的轴要求什么内径？"
    agent = RequirementAgent(_Model(
        _turn(*base, *delegated, questions=(question,)),
        _turn({"field": "d_mm", "authority": "AGENT_DECIDED", "quote": "连轴一起设计，孔也由你们定"}),
    ))
    message = _MESSAGE.replace("内径50mm，外径110mm，宽27mm", "外径和宽度由你们设计")
    waiting = agent.respond(message)
    assert not waiting.ready_for_design and waiting.questions == (question,)
    result = agent.respond("连轴一起设计，孔也由你们定。")
    assert result.ready_for_design and set(result.pending_design_bounds) == {"D_mm", "B_mm", "d_mm"}
    assert all(not size.requested.has_number for size in result.brief.envelope.values())


@pytest.mark.parametrize(("mode", "count"), [("collaborative", 2), ("autonomous", 1)])
def test_interaction_modes_actually_change_the_question_limit(mode, count):
    agent = RequirementAgent(_Model(_turn(questions=("用在哪里？", "孔径是多少毫米？"))), mode=mode)
    assert len(agent.respond("想弄个轴承。").questions) == count


def test_real_quote_with_ambiguous_authorization_does_not_release_absolute_limit():
    question = "请明确是取消112毫米安装极限，还是暂时保留？"
    speculative = _turn({"field": "D_mm", "scope": "absolute", "operation": "remove",
                         "authorization": "explicit", "quote": "取消112毫米的安装极限"})
    speculative["clarification"] = {"question": question, "quote": "是否要取消112毫米的安装极限",
                                    "targets": [{"field": "D_mm", "scope": "absolute"}]}
    agent = RequirementAgent(_Model(
        _turn(*_EDITED, _bound("D_mm", 112, scope="absolute")), speculative, _turn(),
        _turn({"field": "D_mm", "scope": "absolute", "operation": "remove",
               "authorization": "explicit", "quote": "正式取消外径的绝对安装上限"}),
    ))
    baseline = agent.respond(_MESSAGE + "绝对安装上限112mm。")
    pending = agent.respond("我还在考虑是否要取消112毫米的安装极限。")
    assert not pending.ready_for_design and pending.brief == baseline.brief
    assert pending.questions == (question,) and pending.rejected
    assert not agent.respond("我会问问安装组。").ready_for_design
    released = agent.respond("安装组确认换机座，正式取消外径的绝对安装上限，工作外径仍按之前的。")
    assert released.ready_for_design and released.brief.envelope["D_mm"].absolute is None
    assert released.brief.envelope["D_mm"].requested.value == 110


@pytest.mark.parametrize(("proposed", "quote"), [
    ({"field": "B_mm", "authority": "AGENT_DECIDED", "operation": "replace"}, "宽度要不要交给设计"),
    ({"field": "materials", "authority": "USER_BOUNDED", "options": ["M50", "GCr15"], "operation": "replace"},
     "材料考虑加个GCr15，原来是M50，还没定"),
])
def test_real_quote_without_explicit_authorization_cannot_unlock_or_expand(proposed, quote):
    agent = RequirementAgent(_Model(
        _turn(*_EDITED, {"field": "materials", "authority": "USER_FIXED", "text": "M50"}),
        _turn(proposed),
    ))
    old = agent.respond(_MESSAGE + "材料用M50。")
    blocked = agent.respond(quote)
    assert not blocked.ready_for_design and blocked.brief == old.brief
    assert blocked.rejected and blocked.questions


def test_failed_critical_edits_keep_old_values_unready_until_each_is_addressed():
    agent = RequirementAgent(_Model(
        _turn(*_EDITED),
        _turn(_num("axial_load_n", 600, "W", operation="replace", quote="轴向改600W"),
              _num("inner_speed_rpm", 7200, "N", operation="replace", quote="内圈改7200N")),
        _turn(_num("axial_load_n", 600, "N", operation="replace")),
        {"clarification_resolved": True, "resolution_quote": "我只是问载荷"},
        {"clarification_withdrawn": True, "resolution_quote": "转速这项不用改"},
    ))
    baseline = agent.respond(_MESSAGE)
    failed = agent.respond("轴向改600W，内圈改7200N。")
    assert not failed.ready_for_design and failed.brief == baseline.brief
    partial = agent.respond("轴向载荷是600牛。")
    assert partial.changed == ("axial_load_n",) and not partial.ready_for_design
    unrelated = agent.respond("我只是问载荷。")
    assert not unrelated.ready_for_design and unrelated.brief == partial.brief
    restored = agent.respond("转速这项不用改，继续沿用6000rpm。")
    assert restored.ready_for_design and restored.brief == partial.brief


def test_short_answer_to_failed_load_clarification_uses_its_field_and_unit():
    prompt = "请重述尚未生效的单轴承轴向载荷（N）修改，或明确保留原要求。"
    agent = RequirementAgent(_Model(
        _turn(*_EDITED),
        _turn(_num("axial_load_n", 650, "W", operation="replace")),
        _turn(_num("axial_load_n", 650, None, operation="replace", quote="650", context_quote=prompt)),
    ))
    agent.respond(_MESSAGE)
    failed = agent.respond("轴向改650W。")
    assert failed.questions == (prompt,) and not failed.ready_for_design
    corrected = agent.respond("650")
    assert corrected.ready_for_design
    assert corrected.brief.operating["default"].facts["axial_load_n"].value == 650


@pytest.mark.parametrize("field", [
    "ambient_temperature_c", "oil_inlet_temperature_c", "bearing_temperature_c",
    "requested_reference_temperature_c", "unspecified_temperature_c",
])
def test_failed_temperature_revision_blocks_handoff_until_same_field_is_corrected(field):
    baseline_edits = [edit for edit in _EDITED if edit["field"] != field]
    agent = RequirementAgent(_Model(
        _turn(*baseline_edits, _num(field, 45, "degC", quote="该温度45℃")),
        _turn(_num(field, 60, "W", operation="replace")),
        _turn(),
        _turn(_num(field, 60, "degC", operation="replace")),
    ))
    original = agent.respond(_MESSAGE + "该温度45℃。")
    rejected = agent.respond("刚才该温度应该改成60W。")
    assert original.ready_for_design and rejected.brief == original.brief
    assert rejected.rejected and rejected.questions and not rejected.ready_for_design
    assert not agent.respond("其余要求不变。").ready_for_design
    corrected = agent.respond("单位写错了，该温度实际是60℃。")
    assert corrected.ready_for_design and corrected.changed == (field,)
    assert corrected.brief.operating["default"].facts[field].value == 60


@pytest.mark.parametrize(("field", "unit", "case"), [
    ("D_mm", "mm", None),
    ("d_mm", "cm", None),
    ("inner_speed_rpm", "rpm", "另一个工况"),
])
def test_short_answer_cannot_borrow_a_question_for_another_field_unit_or_case(field, unit, case):
    question = ("热机时内圈是多少 rpm？" if case else "轴承孔径是多少毫米？")
    ref = (_question(question, "inner_speed_rpm", "rpm", case="热机")
           if case else _question(question, "d_mm", "mm"))
    agent = RequirementAgent(_Model(
        _turn(questions=(ref,)),
        _turn(_num(field, 50, unit, case=case, quote="50", context_quote=question)),
    ))
    agent.respond("我查一下。")
    result = agent.respond("50")
    assert not result.changed and result.rejected


def test_historical_number_without_matching_question_cannot_be_reused_for_load():
    question = "安装外径能取80毫米吗？"
    agent = RequirementAgent(_Model(
        _turn(questions=(_question(question, "D_mm", "mm"),)),
        _turn(_num("radial_load_n", 80, "N", quote="可以", context_quote=question)),
    ))
    agent.respond("旧壳体就这么大。")
    result = agent.respond("可以")
    assert result.rejected and not result.brief.operating
