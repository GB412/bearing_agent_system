"""Structured decisions for the V2 design workflow."""

import json
from typing import Literal

from pydantic import Field

from .design_task import Number, TaskModel, Text

Action = Literal["BUILD_OR_REVISE_ROUTE", "RUN_OR_CONTINUE_SEARCH", "DIAGNOSE", "ACTIVATE_ALTERNATIVE",
                 "CLARIFY_REQUIREMENT", "FINISH"]

_PROMPT = """你是深沟球轴承研究设计总控。依据本轮真实结果选一个动作，返回 JSON。
字段 action 和 reason 必填。以下动作以外禁止。不要替专业模块自行定参数或修改权限。
- BUILD_OR_REVISE_ROUTE：构建或修订。可选 route_id 和 suggestion_index（从零开始），只引用该路线当前报告。
- RUN_OR_CONTINUE_SEARCH：在合法路线继续一个阶段，可选 route_id，省略时为当前路线。
- DIAGNOSE：在所选或当前路线确有疑问时分析阶段或粗筛证据。空阶段也可有搜索证据。
- ACTIVATE_ALTERNATIVE：选择现有合法备选，须给出 route_id。
- CLARIFY_REQUIREMENT：用 question 询问必要用户信息。如拟申请放宽外形软限，另给出
  soft_field（d_mm、D_mm、B_mm 之一）和 proposed_limit_mm（拟申请的那个端点）。只有用户能授权。
- FINISH：当证据足以交付、只能提供条件方案或再搜索已没有合理依据时结束。允许提前结束。
reason 写明证据与下一步的关系。尽量利用已经得到的数值与前沿，按需诊断，不固定每个阶段的下一步。
COMPLETE 或 NO_ACTION 不决定流程结束。诊断建议可以拒绝。没有生效的修订不可算为改善。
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
