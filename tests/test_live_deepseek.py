"""Opt-in checks against the same DeepSeek requirement agent used by the workbench."""

import os

import pytest

from bearing_agent_system.bearing_design_task import _route_choices
from bearing_agent_system.llm_client import make_deepseek_model
from bearing_agent_system.requirement_agent import RequirementAgent
from bearing_agent_system.route_choice_values import material_ids

pytestmark = pytest.mark.live


@pytest.fixture
def agent():
    if os.getenv("RUN_DEEPSEEK_LIVE") != "1":
        pytest.skip("Set RUN_DEEPSEEK_LIVE=1 to use the paid DeepSeek API")
    return RequirementAgent(make_deepseek_model(), mode="autonomous")


def test_drive_permissions_and_loads(agent):
    turn = agent.respond(
        "工业传动设备单列深沟球轴承。内径固定50 mm，外径优先95～100 mm，绝对不能超过110 mm，"
        "宽度优先20～24 mm，绝对不能超过28 mm。放宽前必须征得同意。内圈8000 rpm，外圈固定。"
        "径向载荷6000 N，轴向载荷1500 N。套圈参考温度80℃，油润滑，允许全钢和混合陶瓷路线。"
        "硬约束为基本额定寿命不低于2000 h，最大赫兹接触应力不超过1500 MPa，总摩擦功耗不超过80 W。"
        "优化目标为摩擦功耗最小化、基本额定寿命最大化。"
    )
    assert turn.ready_for_design, (turn.error_type, turn.blockers, turn.rejected)
    brief = turn.brief
    for key, preferred, end in [("D_mm", (95, 100), 110), ("B_mm", (20, 24), 28)]:
        spec = brief.envelope[key]
        assert spec.requested.authority == "USER_SOFT_BOUND"
        assert spec.requested.bounds() == preferred and spec.absolute.upper == end
    facts = brief.operating["default"].facts
    assert (facts["radial_load_n"].value, facts["axial_load_n"].value) == (6000, 1500)
    assert {r.metric: r.limit.bounds() for r in brief.quantitative_requirements} == {
        "life_h": (2000, None), "power_loss_w": (None, 80), "peak_contact_stress_mpa": (None, 1500),
    }
    choices = _route_choices(brief, {})
    expected = material_ids("轴承钢") | material_ids("陶瓷球")
    assert set(choices["ball_material_id"].allowed_values) == {"material:" + name for name in expected}


def test_pump_temperature_and_ring_materials(agent):
    turn = agent.respond(
        "高温工业循环泵单列深沟球轴承，系统自主选择材料、润滑剂和内部结构。内径固定45 mm，"
        "外径85～105 mm，宽度22～28 mm。内圈5000 rpm，外圈不动，径向3000 N、轴向700 N。"
        "环境温度90℃，进油温度100℃，采用油润滑。套圈材料允许在常规轴承钢和M50高温轴承钢之间选择。"
        "基本额定寿命不低于500 h，最大赫兹接触应力不超过2400 MPa，总摩擦功耗不超过200 W，"
        "整体稳态工作温度不超过130℃。优化目标为摩擦功耗最小化和寿命最大化。"
    )
    assert turn.ready_for_design, (turn.error_type, turn.blockers, turn.rejected)
    facts = turn.brief.operating["default"].facts
    assert facts["outer_speed_rpm"].value == 0
    assert (facts["ambient_temperature_c"].value, facts["oil_inlet_temperature_c"].value) == (90, 100)
    limits = {r.metric: r.limit.bounds() for r in turn.brief.quantitative_requirements}
    assert limits["bearing_temperature_limit_c"] == (None, 130)
    choices = _route_choices(turn.brief, {})
    for key in ("inner_ring_material_id", "outer_ring_material_id"):
        assert set(choices[key].allowed_values) == {"material:" + item for item in material_ids("轴承钢")}
    assert choices["ball_material_id"].authority == "AGENT_DECIDED"
