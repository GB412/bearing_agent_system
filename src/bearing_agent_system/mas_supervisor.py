"""Structured decisions for the V2 design workflow."""

import json
from typing import Literal

from pydantic import Field, ValidationInfo, field_validator

from .design_task import Number, TaskModel, Text

Action = Literal["BUILD_OR_REVISE_ROUTE", "RUN_OR_CONTINUE_SEARCH", "DIAGNOSE", "ACTIVATE_ALTERNATIVE",
                 "CLARIFY_REQUIREMENT", "FINISH"]

_PROMPT = """你是深沟球轴承研究设计总控。依据本轮真实数据选一个动作，只返回单个 JSON 对象。
必填字段：action、reason（简明中文，说明证据与下一步的因果关系）；仅附带当前动作所需可选字段，禁止输出未定义的键（不要输出 retained_diagnoses）。
如有 correction，针对报错字段重新输出完整合法 JSON。不要替专业模块直接定参数或改权限。

可选动作：
- BUILD_OR_REVISE_ROUTE：构建或修订路线配置/优先域。采纳诊断建议时填 route_id、diagnosis_id、suggestion_index（须在 revision_indices 中）；总控自主修订时省略后两项。
  若 pending_revisions 非空，须采纳修订，或在继续搜索/结束时通过 retain_reason 简述暂不采纳的理由。
- RUN_OR_CONTINUE_SEARCH：在当前激活路线上继续跑一个数值搜索阶段（route_id 可省略，填时须为当前激活路线）。
- DIAGNOSE：仅在存在未解异常（违约集中、高计算异常率、搜索连续停滞、跨路线取舍不明）时按需调用，reason 写明具体疑问，不重复请求同一分析。
- ACTIVATE_ALTERNATIVE：切换到另一条合法路线，**必须填写非当前的 route_id**；此动作本身不执行搜索。
- CLARIFY_REQUIREMENT：仅当必须由用户补充信息或授权放宽软边界时使用，填写 question；放宽外形软限另填 soft_field（d_mm/D_mm/B_mm）与 proposed_limit_mm。
- FINISH：已获得满足硬约束且边际收益收敛的代表方案，或再搜索已无合理依据时果断结束。

调度原则：
1. 参考 route_comparison 综合比较各路线的已评点数、可行数、异常率、最优目标和停滞阶段数（stagnant_stages）。
2. 当领先路线已高度可行且连续 2～3 阶段无实质改善（<1%）、备选路线已充分评估或明显落后、且无未解硬约束违约时，应优先考虑 FINISH，不要在健康路线上无限空转。
3. 严格区分零评价、真实违约、计算异常（如 HG1S_ARRAY_BOUNDS 不等于物理不可行）、未验证项与研究模型内可行性；不把未验证项说成通过，不把有限搜索说成工程认证。"""


class SupervisorDecision(TaskModel):
    action: Action
    reason: Text
    route_id: Text | None = Field(default=None, validate_default=True)
    diagnosis_id: int | None = Field(default=None, ge=1, strict=True)
    suggestion_index: int | None = Field(default=None, ge=0, strict=True, validate_default=True)
    retain_reason: Text | None = Field(default=None, validate_default=True)
    question: Text | None = None
    soft_field: Literal["d_mm", "D_mm", "B_mm"] | None = None
    proposed_limit_mm: Number | None = None

    @field_validator("route_id")
    @classmethod
    def check_route_id(cls, route_id, info: ValidationInfo):
        if info.context is not None and info.data.get("action") == "ACTIVATE_ALTERNATIVE":
            active = info.context.get("active_route")
            alternatives = [key for key in info.context.get("routes", {}) if key != active]
            if not route_id or route_id not in alternatives:
                raise ValueError(f"ACTIVATE_ALTERNATIVE requires route_id from {alternatives}")
        return route_id

    @field_validator("retain_reason")
    @classmethod
    def respond_to_revision(cls, reason, info: ValidationInfo):
        if info.context is not None:
            pending = info.context.get("pending_revisions", {})
            action = info.data.get("action")
            if not reason and ((action == "FINISH" and pending) or (
                action == "RUN_OR_CONTINUE_SEARCH" and info.context.get("active_route") in pending
            )):
                raise ValueError("Address the diagnosis or explain why the current plan is retained")
        return reason

    @field_validator("suggestion_index")
    @classmethod
    def check_reference(cls, index, info: ValidationInfo):
        # Only live responses have the current engineering context. Logs remain readable.
        if info.context is not None and (index is not None or info.data.get("diagnosis_id") is not None):
            route_id = info.data.get("route_id") or info.context.get("active_route")
            route = info.context.get("routes", {}).get(route_id, {})
            if (info.data.get("action") != "BUILD_OR_REVISE_ROUTE"
                    or not route.get("diagnosis_id") or info.data.get("diagnosis_id") != route["diagnosis_id"]
                    or index not in route.get("revision_indices", ())):
                raise ValueError("Cite the current diagnosis_id and an allowed revision index")
        return index


class SupervisorAgent:
    def __init__(self, model):
        self.model = model.bind(response_format={"type": "json_object"}, max_tokens=1100)

    def decide(self, context: dict) -> SupervisorDecision:
        result = self.model.invoke([{"role": "system", "content": _PROMPT},
                                    {"role": "user", "content": json.dumps(context, ensure_ascii=False)}])
        return SupervisorDecision.model_validate_json(result.content, context=context)
