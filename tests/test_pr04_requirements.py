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
        _turn(), _turn(_bound("D_mm", 108, authority="USER_SOFT_BOUND", operation="replace")),
        _turn(_bound("D_mm", 115, authority="USER_SOFT_BOUND", operation="replace"),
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
              questions=(question,)),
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
    agent = RequirementAgent(_Model(_turn(questions=(question,)), update))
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
