"""Focused deterministic tests for the simplified RequirementAgent."""

import json
from types import SimpleNamespace

import pytest

from bearing_agent_system.design_task import Authority, Interval
from bearing_agent_system.dgb_geometry import ROBAS_MAX_BALL_COUNT
from bearing_agent_system.requirement_agent import RequirementAgent, fit_measurement
from bearing_agent_system.requirement_models import EditRef, RequirementQuestion


class _Model:
    def __init__(self, *responses):
        self.responses = iter(responses)
        self.requests = []

    def bind(self, **kwargs):
        return self

    def invoke(self, messages):
        self.requests.append(messages)
        reply = next(self.responses)
        if isinstance(reply, Exception):
            raise reply
        content = reply if isinstance(reply, str) else json.dumps(reply, ensure_ascii=False)
        return SimpleNamespace(content=content, usage_metadata={"input_tokens": 10, "output_tokens": 5, "total_tokens": 15})


def _base_edits():
    return [
        {"field": "d_mm", "value": 50, "unit": "mm", "authority": "USER_FIXED"},
        {"field": "D_mm", "upper": 110, "unit": "mm", "authority": "USER_SOFT_BOUND"},
        {"field": "D_mm", "upper": 112, "unit": "mm", "authority": "USER_BOUNDED", "scope": "absolute"},
        {"field": "B_mm", "lower": 20, "upper": 30, "unit": "mm", "authority": "USER_BOUNDED"},
        {"field": "inner_speed_rpm", "value": 8000, "unit": "rpm", "authority": "USER_FIXED"},
        {"field": "outer_speed_rpm", "value": 0, "unit": "rpm", "authority": "USER_FIXED"},
        {"field": "radial_load_n", "value": 5, "unit": "kN", "authority": "USER_FIXED"},
        {"field": "axial_load_n", "value": 1, "unit": "kN", "authority": "USER_FIXED"},
        {"field": "preference", "text": "功耗最低",
         "objective": {"metric": "power_loss_w", "direction": "MIN"}},
    ]


def test_material_catalog_in_prompt_keeps_component_scope():
    model = _Model({"reply": "氮化硅仅支持滚动体，请确认外圈材料。", "block_reason": "外圈材料不适用"})
    turn = RequirementAgent(model).respond("外圈用氮化硅。")
    messages, = model.requests
    catalog = json.loads(messages[0]["content"].split("当前状态：", 1)[1])["material_catalog"].splitlines()
    assert "Si3N4-JTEKT (ceramic): ball_material" in catalog
    assert any("M50-VIMVAR-NOMINAL" in row and "outer_ring_material" in row for row in catalog)
    assert not turn.ready_for_design and not turn.brief.design_choices


def test_ready_without_application_and_normalizes_units():
    agent = RequirementAgent(_Model({"edits": _base_edits(), "reply": "已记录基本尺寸与工况。"}))
    turn = agent.respond("内径50，外径优先不超110绝对不超112，宽20到30，内圈8000转，外圈固定，径向5kN轴向1kN，功耗最低")
    assert turn.ready_for_design
    assert not turn.rejected
    assert turn.brief.application is None
    assert turn.brief.revision == 1
    facts = turn.brief.operating["default"].facts
    assert facts["radial_load_n"].value == 5000.0 and facts["radial_load_n"].unit == "N"
    assert facts["axial_load_n"].value == 1000.0
    assert facts["outer_speed_rpm"].value == 0.0
    assert "已记录基本尺寸与工况。" in turn.reply


def test_unit_conversion_and_invalid_unit_rejection():
    edits = [
        *_base_edits(),
        {"field": "ambient_temperature_c", "value": 300, "unit": "K", "authority": "USER_FIXED"},
        {"field": "power_loss_w", "upper": 0.5, "unit": "kW", "authority": "USER_BOUNDED"},
        {"field": "axial_stiffness_n_m", "lower": 200, "unit": "N/μm", "authority": "USER_BOUNDED"},
        {"field": "life_h", "lower": 500, "unit": "kg", "authority": "USER_BOUNDED"},
    ]
    turn = RequirementAgent(_Model({"edits": edits, "reply": "收到参数。"})).respond("测试单位转换")
    assert not turn.ready_for_design
    assert len(turn.rejected) == 1 and turn.rejected[0].field == "life_h"
    assert "收到参数。" in turn.reply and "注：以下项未写入" in turn.reply
    assert turn.brief.operating["default"].facts["ambient_temperature_c"].value == pytest.approx(26.85)
    limits = {item.metric: item.limit.bounds() for item in turn.brief.quantitative_requirements}
    assert limits["power_loss_w"] == (None, 500.0)
    assert limits["axial_stiffness_n_m"] == (2e8, None)


@pytest.mark.parametrize("legacy", [{}, {"authorization": "explicit"}])
def test_changing_fixed_or_relaxing_bound_requires_confirmation(legacy):
    agent = RequirementAgent(_Model(
        {"edits": _base_edits(), "reply": "初始已确认。"},
        {"edits": [{"field": "d_mm", "value": 60, "unit": "mm", "authority": "USER_FIXED", **legacy}],
         "reply": "尝试改内径。"},
        {"edits": [{"field": "d_mm", "value": 60, "unit": "mm", "authority": "USER_FIXED", "confirmed": True}],
         "reply": "已按确认修改内径。"},
    ))
    first = agent.respond("初始需求")
    assert first.ready_for_design
    blocked = agent.respond("随便说说60")
    assert not blocked.ready_for_design and "可以开始设计" not in blocked.reply
    assert blocked.brief.envelope["d_mm"].requested.value == 50.0
    assert blocked.rejected[0].field == "d_mm"
    confirmed = agent.respond("确认内径改成60mm")
    assert confirmed.ready_for_design
    assert confirmed.brief.envelope["d_mm"].requested.value == 60.0


def test_geometry_conflict_is_rejected_without_corrupting_brief():
    agent = RequirementAgent(_Model(
        {"edits": _base_edits(), "reply": "ok"},
        {"edits": [{"field": "D_mm", "upper": 120, "unit": "mm", "authority": "USER_SOFT_BOUND", "confirmed": True}],
         "reply": "尝试放宽外径。"},
        {"edits": [{"field": "d_mm", "value": 115, "unit": "mm", "authority": "USER_FIXED", "confirmed": True}],
         "reply": "尝试放大内径。"},
    ))
    agent.respond("初始需求")
    over_abs = agent.respond("外径放宽到120")
    assert not over_abs.ready_for_design
    assert over_abs.brief.envelope["D_mm"].requested.upper == 110.0
    bore_gt_od = agent.respond("内径改成115")
    assert not bore_gt_od.ready_for_design
    assert bore_gt_od.brief.envelope["d_mm"].requested.value == 50.0


def test_physical_bounds_and_solver_ball_count_check():
    edits = [
        *_base_edits(),
        {"field": "Z", "value": ROBAS_MAX_BALL_COUNT + 1, "authority": "USER_FIXED"},
        {"field": "fi", "value": 0.5, "authority": "USER_FIXED"},
        {"field": "radial_load_n", "value": -100, "unit": "N", "authority": "USER_FIXED", "confirmed": True},
    ]
    turn = RequirementAgent(_Model({"edits": edits, "reply": "检查边界。"})).respond("测试物理边界")
    assert not turn.ready_for_design
    rejected_fields = {item.field for item in turn.rejected}
    assert {"fi", "radial_load_n"} <= rejected_fields
    assert any(str(ROBAS_MAX_BALL_COUNT) in b for b in turn.blockers)


def test_operating_range_blocks_until_single_point_selected():
    edits = _base_edits()
    edits[4] = {"field": "inner_speed_rpm", "lower": 6000, "upper": 12000, "unit": "rpm", "authority": "USER_BOUNDED"}
    agent = RequirementAgent(_Model(
        {"edits": edits, "reply": "请指定本次计算采用的转速。"},
        {"edits": [{"field": "inner_speed_rpm", "value": 10000, "unit": "rpm", "authority": "USER_FIXED"}],
         "reply": "已按 10000 rpm 计算。"},
    ))
    first = agent.respond("内圈6000到12000转")
    assert not first.ready_for_design
    assert any("内圈转速的具体计算值" in b for b in first.blockers)
    second = agent.respond("就按10000转算")
    assert second.ready_for_design
    assert second.brief.operating["default"].facts["inner_speed_rpm"].value == 10000.0


def test_temperature_limit_needs_thermal_context_or_delegation():
    edits = [
        *_base_edits(),
        {"field": "bearing_temperature_limit_c", "upper": 95, "unit": "degC", "authority": "USER_BOUNDED"},
    ]
    agent = RequirementAgent(_Model(
        {"edits": edits, "reply": "请提供环境温度或供油温度。"},
        {"edits": [{"field": "ambient_temperature_c", "value": 45, "unit": "degC", "authority": "USER_FIXED"}],
         "reply": "已记录环境温度。"},
    ))
    first = agent.respond("轴承稳态温度不超过95度")
    assert not first.ready_for_design
    assert any("温度" in b for b in first.blockers)
    second = agent.respond("环境温度45度")
    assert second.ready_for_design


def test_choices_normalization_and_fit_measurement():
    assert fit_measurement("inner_fit", "+20 μm") == 20.0
    assert fit_measurement("outer_fit", "-0.01 mm") == -10.0
    assert fit_measurement("assembly_temperature", "25 °C") == 25.0
    assert fit_measurement("inner_fit", "无数值") is None

    edits = [
        *_base_edits(),
        {"field": "inner_ring_material", "text": "100Cr6常规轴承钢", "authority": "USER_FIXED"},
        {"field": "ball_material", "options": ["氮化硅", "100Cr6"], "authority": "USER_BOUNDED"},
        {"field": "lubrication_mode", "text": "油润滑", "authority": "USER_FIXED"},
        {"field": "lubricant", "text": "ISO VG32", "authority": "USER_FIXED"},
        {"field": "inner_fit", "text": "+25 μm", "authority": "USER_FIXED"},
        {"field": "cage_material", "authority": "AGENT_DECIDED"},
    ]
    turn = RequirementAgent(_Model({"edits": edits, "reply": "已记录配置。"})).respond("配置材料润滑和配合")
    assert turn.ready_for_design
    choices = turn.brief.design_choices
    assert choices["inner_ring_material"].selection == "100Cr6"
    assert choices["ball_material"].options == ("氮化硅", "100Cr6")
    assert choices["lubrication_mode"].selection == "oil"
    assert choices["lubricant"].selection == "VG32"
    assert choices["inner_fit"].selection == "25 μm"
    assert choices["cage_material"].authority == Authority.AGENT_DECIDED


def test_block_reason_blocks_and_clears_next_turn():
    agent = RequirementAgent(_Model(
        {"edits": _base_edits(), "block_reason": "当前仅支持油润滑，不支持脂润滑", "reply": "请确认是否改用油润滑。"},
        {"edits": [{"field": "lubrication_mode", "text": "oil", "authority": "USER_FIXED"}],
         "block_reason": None, "reply": "已改为油润滑。"},
    ))
    first = agent.respond("用脂润滑")
    assert not first.ready_for_design
    assert "当前仅支持油润滑，不支持脂润滑" in first.blockers
    second = agent.respond("行，改用油润滑")
    assert second.ready_for_design


def test_external_soft_bound_question_accept_decline_and_pending():
    question = RequirementQuestion(
        text="是否允许将外径软上限放宽至 111 mm？",
        target=EditRef(field="D_mm"), unit="mm", permission_range=Interval(lower=50, upper=112),
    )
    agent = RequirementAgent(_Model(
        {"edits": _base_edits(), "reply": "ready"},
        {"reply": "请给出具体上限数值。", "external_resolution": "ANSWERED"},
        {"edits": [{"field": "D_mm", "upper": 111, "authority": "USER_SOFT_BOUND", "confirmed": True}],
         "external_resolution": "PENDING"},
        {"edits": [{"field": "D_mm", "upper": 115, "authority": "USER_SOFT_BOUND", "confirmed": True}],
         "external_resolution": "ACCEPTED", "reply": "尝试115"},
        {"edits": [{"field": "D_mm", "upper": 111, "authority": "USER_SOFT_BOUND", "confirmed": True}],
         "external_resolution": "ACCEPTED", "reply": "已放宽至111mm"},
    ))
    agent.respond("初始需求")
    agent.record_external_question(question)

    ambiguous = agent.respond("可以考虑", external_question=question)
    assert ambiguous.external_resolution == "PENDING" and not ambiguous.ready_for_design
    assert ambiguous.brief.envelope["D_mm"].requested.upper == 110.0

    pending = agent.respond("111还需要讨论", external_question=question)
    assert pending.external_resolution == "PENDING" and pending.brief == ambiguous.brief

    over = agent.respond("115", external_question=question)
    assert over.external_resolution == "PENDING" and not over.ready_for_design
    assert over.brief.envelope["D_mm"].requested.upper == 110.0

    accepted = agent.respond("111", external_question=question)
    assert accepted.external_resolution == "ACCEPTED" and accepted.ready_for_design
    assert accepted.brief.envelope["D_mm"].requested.upper == 111.0
    assert accepted.brief.envelope["D_mm"].absolute.upper == 112.0


def test_model_error_and_invalid_json_preserve_brief():
    agent = RequirementAgent(_Model(
        {"edits": _base_edits(), "reply": "ready"},
        TimeoutError("network down"),
        "not valid json",
    ))
    first = agent.respond("初始需求")
    snapshot = first.brief.model_dump()
    err1 = agent.respond("再补充一下")
    assert err1.error_type == "TimeoutError" and not err1.ready_for_design
    assert err1.brief.model_dump() == snapshot
    err2 = agent.respond("再试一次")
    assert err2.error_type == "ValidationError" and not err2.ready_for_design
    assert err2.brief.model_dump() == snapshot
