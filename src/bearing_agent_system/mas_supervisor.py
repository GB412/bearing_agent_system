"""Structured decisions for the V2 design workflow."""

import json
from typing import Literal

from pydantic import Field

from .design_task import Number, TaskModel, Text

Action = Literal["BUILD_OR_REVISE_ROUTE", "RUN_OR_CONTINUE_SEARCH", "DIAGNOSE", "ACTIVATE_ALTERNATIVE",
                 "CLARIFY_REQUIREMENT", "FINISH"]

_PROMPT = """你是深沟球轴承研究设计总控。依据本轮真实结果选一个动作，返回 JSON。
字段 action 和 reason 必填。以下动作以外禁止。不要替专业模块自行定参数或修改权限。
- BUILD_OR_REVISE_ROUTE：构建或修订。要依据诊断改变优先域或路线配置必须选择本动作。
  可选 route_id 和 suggestion_index（从零开始），只引用该路线当前报告。若已有互相冲突的推荐域，
  等待新建议或判断现有合法备选是否值得激活。选中诊断建议后也要核对 latest_revision 的实际字段变化。
- RUN_OR_CONTINUE_SEARCH：只执行当前路线已有 problem 上的一个阶段。若已有 optimizer state 则原样续跑。
  reason 仅用于说明，不能缩窄推荐域、固定参数、指定候选或让优化器围绕某点搜索。route_id 可省略，填时必须是当前路线。
- DIAGNOSE：在所选或当前路线确有疑问时分析阶段或粗筛证据。空阶段也可有搜索证据。
- ACTIVATE_ALTERNATIVE：只激活已有的另一条合法路线，须给出 route_id；此动作本身不运行新的搜索。
- CLARIFY_REQUIREMENT：用 question 询问必要用户信息。如拟申请放宽外形软限，另给出
  soft_field（d_mm、D_mm、B_mm 之一）和 proposed_limit_mm（拟申请的那个端点）。只有用户能授权。
- FINISH：当证据足以交付、只能提供条件方案或再搜索已没有合理依据时结束。允许提前结束。
reason 写明证据与下一步的关系。尽量利用已经得到的数值与前沿，按需诊断，不固定每个阶段的下一步。
COMPLETE 或 NO_ACTION 不决定流程结束。诊断建议可以拒绝。没有生效的修订不可算为改善。
latest_clarification 提供实际问题、用户原话及校验结果。请回应用户明确提出的继续、保留、切换或结束，
即使 brief 完全没变。该回复只可在现有权限内执行。
latest_user_message 是本会话真实用户原话。用户若明确要求初算后先问再继续，应等待其答复后才下发后续计算。
omega_init 是优先盒。在 omega_hard 内落于优先盒之外的点仍可能合法，不能据此确定计算异常的根因。
诊断对照点可参与全局 Pareto。PORTFOLIO_ONLY 表示交付证据，原优化状态没有导入该点。
START_IMPORT_INPUT 表示提交初始化，可能经引擎按有效输入去重。STAGE_EVALUATED 表示阶段实际评价。
remaining 是外层行动轮数，stage_limits 中的候选评价上限属于单阶段；EXE 启动另计，一个候选可有多个工况。
qualifications 是各资格的候选数，pareto.count 仅是非支配候选数。两个计数不可互换。
improved 仅指新增非支配向量。objective_progress 分资格提供方向、实际极值和改善幅度；
low_extreme_gain 只提示近三阶段极值的低边际收益，仍需考虑内部折中及首次达标。
区分零评价、真实违约、执行异常、未验证及研究模型内可行性。禁止把未验证指标说成通过，
或把有限搜索说成工程无解或工程认证。字段可省略时不要添加未定义的键。"""


class SupervisorDecision(TaskModel):
    action: Action
    reason: Text
    route_id: Text | None = None
    suggestion_index: int | None = Field(default=None, ge=0, strict=True)
    question: Text | None = None
    soft_field: Literal["d_mm", "D_mm", "B_mm"] | None = None
    proposed_limit_mm: Number | None = None


class SupervisorAgent:
    def __init__(self, model):
        self.model = model.bind(response_format={"type": "json_object"}, max_tokens=1100)

    def decide(self, context: dict) -> SupervisorDecision:
        result = self.model.invoke([{"role": "system", "content": _PROMPT},
                                    {"role": "user", "content": json.dumps(context, ensure_ascii=False)}])
        return SupervisorDecision.model_validate_json(result.content)
