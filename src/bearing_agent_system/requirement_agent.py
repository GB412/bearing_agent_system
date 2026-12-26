"""Lightweight model-assisted requirement capture with a deterministic write boundary."""

import json
import math
import re
import unicodedata
from typing import get_args

from openai import OpenAIError
from pydantic import ValidationError

from .design_task import Authority
from .dgb_geometry import ROBAS_MAX_BALL_COUNT
from .requirement_models import (
    ChoiceField,
    Dimension,
    DisplacementLimit,
    ExternalResolution,
    InternalField,
    NumericFact,
    ObjectivePreference,
    OperatingConditions,
    OperatingField,
    ProposedEdit,
    QuantitativeRequirement,
    RejectedEdit,
    RequirementBrief,
    RequirementMetric,
    RequirementQuestion,
    RequirementTurn,
    RoutePreference,
    SizeRequirement,
    Statement,
    StiffnessMetric,
    TurnDraft,
    UserSource,
)
from .route_choice_values import (
    MATERIAL_PARTS,
    lubrication_mode,
    material_catalog_hint,
    material_label,
    oil_key,
)

_DIMS = get_args(Dimension)
_OPERATING = get_args(OperatingField)
_INTERNAL = get_args(InternalField)
_CHOICES = get_args(ChoiceField)
_MATERIAL_FIELDS = (*MATERIAL_PARTS, "materials")
_FIT_CHOICES = ("inner_fit", "outer_fit", "assembly_temperature")
_METRICS = get_args(RequirementMetric)
_SPEEDS = ("inner_speed_rpm", "outer_speed_rpm")
_LOADS = ("radial_load_n", "axial_load_n")
_THERMAL = ("ambient_temperature_c", "oil_inlet_temperature_c",
            "bearing_temperature_c", "requested_reference_temperature_c")
_METRIC_UNITS = {
    "life_h": "h", "power_loss_w": "W", "peak_contact_stress_mpa": "MPa",
    "bearing_temperature_limit_c": "degC", "min_film_thickness_mm": "mm",
    "working_clearance_mm": "mm", "load_capacity_n": "N",
    **dict.fromkeys(get_args(StiffnessMetric), "N/m"), **dict.fromkeys(get_args(DisplacementLimit), "mm"),
}
UNIT_FACTORS: dict[str, dict[str, float]] = {
    "mm": {"mm": 1, "cm": 10, "m": 1000, "um": 0.001},
    "N": {"N": 1, "kN": 1000},
    "N/m": {"N/m": 1, "kN/m": 1e3, "MN/m": 1e6, "N/mm": 1e3, "kN/mm": 1e6, "N/μm": 1e6},
    "rpm": {"rpm": 1, "rps": 60},
    "degC": {"degC": 1, "°C": 1, "C": 1},
    "h": {"h": 1},
    "W": {"W": 1, "kW": 1000},
    "MPa": {"MPa": 1},
}
_ALIASES = {
    "kn": "kN", "n": "N", "kw": "kW", "w": "W", "mpa": "MPa", "rpm": "rpm", "rps": "rps",
    "hour": "h", "hours": "h", "h": "h",
    "摄氏度": "degC", "度": "degC", "转/分钟": "rpm", "转每分钟": "rpm", "转/分": "rpm", "转": "rpm",
    "千牛": "kN", "牛顿": "N", "牛": "N", "瓦": "W", "兆帕": "MPa", "小时": "h",
    "毫米": "mm", "厘米": "cm", "米": "m", "微米": "um", "μm": "um",
    "牛/米": "N/m", "千牛/米": "kN/m", "兆牛/米": "MN/m", "牛/毫米": "N/mm", "千牛/毫米": "kN/mm", "牛/微米": "N/μm",
}
_LABELS = {
    "d_mm": "安装内径", "D_mm": "允许外径", "B_mm": "允许宽度",
    "inner_speed_rpm": "内圈转速", "outer_speed_rpm": "外圈转速",
    "radial_load_n": "单轴承径向载荷", "axial_load_n": "单轴承轴向载荷",
    "Dw_mm": "钢球直径", "Dpw_mm": "节圆直径", "Z": "钢球数量",
    "free_clearance_mm": "初始游隙", "fi": "内沟曲率系数", "fo": "外沟曲率系数",
    "ambient_temperature_c": "环境温度", "oil_inlet_temperature_c": "进油温度",
    "bearing_temperature_c": "轴承温度", "requested_reference_temperature_c": "给定套圈参考温度",
    "power_loss_w": "摩擦功耗", "life_h": "寿命", "peak_contact_stress_mpa": "峰值接触应力",
    "bearing_temperature_limit_c": "稳态温度上限", "working_clearance_mm": "工作游隙",
    "materials": "轴承材料", "inner_ring_material": "内圈材料", "outer_ring_material": "外圈材料",
    "ball_material": "滚动体材料", "cage_material": "保持架材料",
    "shaft_material": "轴材料", "housing_material": "轴承座材料",
    "lubrication_mode": "润滑方式", "lubricant": "润滑油牌号",
    "inner_fit": "内圈配合", "outer_fit": "外圈配合", "assembly_temperature": "装配基准温度",
}
_FIT_NUMBER = re.compile(
    r"(?<![A-Za-z0-9.])(?P<sign>[+−－-]?)\s*(?P<value>[0-9]+(?:\.[0-9]+)?|\.[0-9]+)\s*"
    r"(?P<unit>mm|um|μm|µm|毫米|微米|degC|°C|℃|C|摄氏度|度)?",
    re.IGNORECASE,
)

PROMPT_VERSION = "requirement-v29"
_SYSTEM = """你是单列深沟球轴承需求工程师，帮助用户明确可计算的单工况设计需求。
只返回 JSON。例如，用户补充“单只轴承径向载荷为 1.5 kN”时，可以这样回答：
{"edits":[{"field":"radial_load_n","value":1.5,"unit":"kN","authority":"USER_FIXED"}],"reply":"已记录单只轴承的径向载荷为 1.5 kN。","block_reason":null,"external_resolution":null}

【核心原则】
1. 仅提交本轮用户新增、修改或明确撤回的条目到 edits；咨询、假设、尚未确认的建议不要写入。
2. 在 reply 中用自然简洁的中文确认关键条件、回答咨询。结合已有信息和本轮答复自主组织追问，相关的缺失条件尽量在同一轮问清，避免重复询问已明确或已委托的内容。
3. 用户不懂的专业参数（材料、油品、内部几何、配合等）标记 authority="AGENT_DECIDED" 交由设计 Agent 决定，不强迫用户补齐。
4. 按 material_catalog 核对用户指定的材料和适用部件，保留用户给出的类别或牌号。无法满足时写明 block_reason 并请用户确认替代方案，不擅自代选。

【字段与取值】
- 有量纲的数值保留原数值，unit 写标准单位符号。用户省略单位时沿用上轮对应问题的单位，无法确定就先追问。
- 数值字段：定值用 value（authority 用 USER_FIXED 或 USER_APPROXIMATE），范围/硬约束用 lower 和/或 upper（USER_BOUNDED；优先软边界用 USER_SOFT_BOUND，仅用于外形尺寸 d_mm/D_mm/B_mm）。外形绝对装配限另写 scope="absolute" 和 authority="USER_BOUNDED"。
- 静止/无载荷等明确为零的工况写 value=0、authority="USER_FIXED"。单工况要求内外圈转速与径向、轴向载荷均有明确计算值；若用户给的是范围，先记录范围并在 reply 中请用户选定本次计算值。
- 温度区分：ambient_temperature_c（环境）、oil_inlet_temperature_c（进油）、bearing_temperature_c（工况/目标温度）、requested_reference_temperature_c（仅用户显式指定套圈/固体参考温度时填写）。
- 选项字段（材料、油品、润滑、配合等）：固定写 authority="USER_FIXED" + text；多选写 authority="USER_BOUNDED" + options；委托写 authority="AGENT_DECIDED"。油润滑写 lubrication_mode + text="oil"；配合/装配温度在 text 中保留正负号与单位（如 "+20 μm"、"25 °C"）。
- 用途与偏好：用途写 application + text（可选）；优化方向逐条写 preference + text，硬约束不自动作为优化目标。每个明确的优化目标都要附 objective={"metric":...,"direction":"MIN"|"MAX"}（可用 power_loss_w, life_h, peak_contact_stress_mpa, peak_local_film_temperature_c, working_clearance_m, envelope_volume_mm3, bore_diameter_mm, outside_diameter_mm, width_mm 及刚度/位移 _m 指标）。只有定性偏好时，询问要优化的指标和方向。修改/删除旧偏好用 target 指明原文本，撤回条目用 operation="remove"。
- 权限保护：修改已有锁定值或放宽已有边界时，必须确认用户本轮明确同意后才写 confirmed=true。

【能力边界与外部澄清】
- 若用户要求超出当前能力（非单列深沟球轴承、要求脂润滑、要求多工况同时计算等），在 block_reason 写一句简明阻断说明并在 reply 中请用户确认调整；用户同意调整后将 block_reason 置 null。
- 若存在 external_question（例如系统询问是否放宽外形软边界），根据本轮用户答复设置 external_resolution：
  - ACCEPTED：用户明确同意并给出有效新数值（同时在 edits 提交对应软边界修改且 confirmed=true，保留 USER_SOFT_BOUND）；
  - DECLINED：用户明确拒绝修改、维持原条件；
  - ANSWERED：针对非软边界一般澄清问题给出了明确答复；
  - PENDING：答复含糊、未给具体数值或超出绝对边界。"""


def _unit(symbol: str | None) -> str | None:
    if not symbol:
        return None
    normalized = unicodedata.normalize("NFKC", symbol).replace(" ", "")
    return normalized if normalized == "mPa" else _ALIASES.get(normalized.lower(), normalized)


def _expected_unit(name: str) -> str | None:
    if name in _METRICS:
        return _METRIC_UNITS[name]
    return next((unit for suffix, unit in (("_mm", "mm"), ("_rpm", "rpm"),
                                         ("_n", "N"), ("_c", "degC")) if name.endswith(suffix)), None)


def _normalize_number(value: float, unit: str | None, expected: str | None) -> float:
    if expected == "degC" and unit == "K":
        return value - 273.15
    if unit is None and expected is None:
        return float(value)
    factor = UNIT_FACTORS.get(expected, {}).get(unit)
    if factor is None or not math.isfinite(value * factor):
        raise ValueError(f"不支持的单位或无效数值：{unit or '未提供'}")
    return value * factor


def fit_measurement(field: str, text: str) -> float | None:
    """Parse one signed fit value in μm or assembly reference temperature in °C."""
    normalized = unicodedata.normalize("NFKC", text)
    matches = list(_FIT_NUMBER.finditer(normalized))
    if len(matches) != 1:
        return None
    match = matches[0]
    value = float(match["value"])
    prefix = normalized[:match.start()].rstrip()
    if match["sign"] in ("-", "−", "－") or prefix.endswith("负"):
        value = -abs(value)
    unit = _unit(match["unit"])
    factors = UNIT_FACTORS["degC"] if field == "assembly_temperature" else {"um": 1, "mm": 1000}
    return value * factors[unit] if unit in factors and math.isfinite(value) else None


def _numeric(edit: ProposedEdit, source: UserSource, previous: NumericFact | None,
             external: RequirementQuestion | None) -> NumericFact:
    expected = _expected_unit(edit.field)
    authority = edit.authority
    if not edit.has_number:
        if authority not in (None, Authority.AGENT_DECIDED):
            raise ValueError("缺少数值")
        if authority == Authority.AGENT_DECIDED and edit.field not in (*_DIMS, *_INTERNAL):
            raise ValueError("外部工况不能直接委托给设计 Agent")
        return NumericFact(authority=authority, unit=expected, reported_unit=None, source=source)

    if (edit.value is not None and authority not in (Authority.USER_FIXED, Authority.USER_APPROXIMATE)
            or edit.value is None and authority not in (Authority.USER_BOUNDED, Authority.USER_SOFT_BOUND,
                                                       Authority.USER_APPROXIMATE)):
        raise ValueError("权限与定值或范围表达不一致")
    if edit.field in _DIMS and edit.scope == "absolute" and authority != Authority.USER_BOUNDED:
        raise ValueError("绝对装配边界必须为 USER_BOUNDED")
    if authority == Authority.USER_SOFT_BOUND and edit.field not in _DIMS:
        raise ValueError("软边界仅适用于外形尺寸")
    if edit.field in _METRICS and authority != Authority.USER_BOUNDED:
        raise ValueError("定量硬约束权限必须为 USER_BOUNDED")

    external_unit = (external.unit if external and external.target and external.target.field == edit.field else None)
    reported = _unit(edit.unit) or _unit(external_unit) or (previous.reported_unit if previous else None) or expected

    values = {}
    for key in ("value", "lower", "upper"):
        raw = getattr(edit, key)
        if raw is None:
            continue
        number = _normalize_number(raw, reported, expected)
        if edit.field in (*_DIMS, "Dw_mm", "Dpw_mm", "Z", "fi", "fo") and number <= 0:
            raise ValueError("几何参数必须大于 0")
        if edit.field in ("fi", "fo") and number <= 0.5:
            raise ValueError("沟曲率系数必须大于 0.5")
        if edit.field == "Z" and not number.is_integer():
            raise ValueError("钢球数量必须为整数")
        if expected == "degC" and number <= -273.15:
            raise ValueError("温度必须高于绝对零度")
        if (edit.field not in (*_SPEEDS, "free_clearance_mm", "working_clearance_mm")
                and expected != "degC" and number < 0):
            raise ValueError("该参数不能为负数")
        values[key] = number
    return NumericFact(**values, authority=authority, unit=expected, reported_unit=reported, source=source)


def _relaxes(previous, candidate, field: str) -> bool:
    if isinstance(previous, NumericFact) and previous.authority in (
        Authority.USER_FIXED, Authority.USER_BOUNDED, Authority.USER_SOFT_BOUND,
    ):
        if candidate is None or candidate.authority in (None, Authority.AGENT_DECIDED):
            return True
        if candidate.authority == Authority.USER_APPROXIMATE and field not in (*_SPEEDS, *_LOADS):
            return True
        if previous.authority == Authority.USER_FIXED:
            return candidate.authority != Authority.USER_FIXED or previous.value != candidate.value
        if previous.authority == Authority.USER_BOUNDED and candidate.authority == Authority.USER_SOFT_BOUND:
            return True
        lo, hi = previous.bounds()
        new_lo, new_hi = candidate.bounds()
        return ((lo is not None and (new_lo is None or new_lo < lo))
                or (hi is not None and (new_hi is None or new_hi > hi)))
    if isinstance(previous, RoutePreference) and previous.authority != Authority.AGENT_DECIDED:
        if candidate is None or candidate.authority == Authority.AGENT_DECIDED:
            return True
        before = set(previous.options or ((previous.selection,) if previous.selection else ()))
        after = set(candidate.options or ((candidate.selection,) if candidate.selection else ()))
        return not after <= before
    return False


def _replace(previous, candidate, edit: ProposedEdit):
    if previous is not None and candidate is not None:
        if previous.model_dump(exclude={"source", "reported_unit"}) == candidate.model_dump(
            exclude={"source", "reported_unit"},
        ):
            return previous
    if edit.operation == "remove" and previous is None:
        raise ValueError("没有对应的现有条目可撤回")
    if _relaxes(previous, candidate, edit.field) and not edit.confirmed:
        raise ValueError("修改锁定值或放宽已有边界需要用户明确确认")
    return candidate


def _entry(mapping, name, value):
    edited = mapping.copy()
    if value is None:
        edited.pop(name, None)
    else:
        edited[name] = value
    return edited


def _normalize_choice(field: str, value: str) -> str:
    if field in _MATERIAL_FIELDS:
        return material_label(value)
    if field in _FIT_CHOICES:
        parsed = fit_measurement(field, value)
        if parsed is None:
            raise ValueError("配合或装配温度缺少有效数值与单位")
        return f"{parsed:.15g} " + ("°C" if field == "assembly_temperature" else "μm")
    if field == "lubrication_mode":
        return lubrication_mode(value)
    return oil_key(value).upper() if field == "lubricant" else value.strip()


def _apply_envelope(brief: RequirementBrief, edit: ProposedEdit, number, external: RequirementQuestion | None):
    name = edit.field
    old = brief.envelope.get(name, SizeRequirement())
    key = "absolute" if edit.scope == "absolute" else "requested"
    soft_question = (external if external and external.permission_range is not None
                     and external.target and external.target.field == name else None)
    if soft_question and edit.scope != "active":
        raise ValueError("软边界审批只能修改生效软边界，不能改动绝对边界")
    updated_fact = number(getattr(old, key))
    if soft_question:
        original = old.requested
        if (not original or original.authority != Authority.USER_SOFT_BOUND
                or not updated_fact or updated_fact.authority != Authority.USER_SOFT_BOUND
                or not edit.confirmed or not updated_fact.has_number):
            raise ValueError("请明确同意并给出新的软边界数值")
        lo, hi = original.bounds()
        new_lo, new_hi = updated_fact.bounds()
        allowed = soft_question.permission_range
        if ((new_lo is not None and (not allowed.contains(new_lo) or new_lo > (lo if lo is not None else allowed.lower)))
                or (new_hi is not None and (not allowed.contains(new_hi) or new_hi < (hi if hi is not None else allowed.upper)))):
            raise ValueError("新软边界必须保留原允许区间且不超过绝对边界")
        merged = updated_fact.model_dump() | {
            "lower": lo if new_lo is None else new_lo,
            "upper": hi if new_hi is None else new_hi,
        }
        updated_fact = NumericFact.model_validate(merged)
    value = old.model_copy(update={key: updated_fact})
    return brief.model_copy(update={"envelope": _entry(brief.envelope, name, value)})


def _apply_choice(brief: RequirementBrief, edit: ProposedEdit, source: UserSource):
    name = edit.field
    old = brief.design_choices.get(name)
    value = None
    if edit.operation != "remove":
        if name == "reference_temperature" and edit.authority != Authority.AGENT_DECIDED:
            raise ValueError("指定套圈参考温度请使用 requested_reference_temperature_c")
        selection = (_normalize_choice(name, edit.text)
                     if edit.text and edit.authority != Authority.AGENT_DECIDED else None)
        options = tuple(dict.fromkeys(_normalize_choice(name, item) for item in edit.options))
        if edit.authority == Authority.USER_FIXED and selection and not options and not edit.has_number:
            value = RoutePreference(authority=edit.authority, selection=selection, source=source)
        elif edit.authority == Authority.USER_BOUNDED and options and not selection and not edit.has_number:
            value = RoutePreference(authority=edit.authority, options=options, source=source)
        elif edit.authority == Authority.AGENT_DECIDED and not edit.options and not edit.has_number:
            value = RoutePreference(authority=edit.authority, source=source)
        else:
            raise ValueError("选项内容与权限不一致")
    return brief.model_copy(update={"design_choices": _entry(brief.design_choices, name, _replace(old, value, edit))})


def _apply_statement(brief: RequirementBrief, edit: ProposedEdit, source: UserSource):
    removing = edit.operation == "remove"
    if not removing and not edit.text:
        raise ValueError("缺少文本内容")
    value = None if removing else Statement(text=edit.text, source=source)
    if edit.field == "application":
        return brief.model_copy(update={"application": _replace(brief.application, value, edit)})
    items = list(brief.preferences)
    if value is not None and edit.objective is not None:
        value = ObjectivePreference(text=value.text, source=value.source, objective=edit.objective)
    if edit.operation in ("remove", "replace") and edit.target:
        index = next((i for i, item in enumerate(items) if item.text == edit.target), None)
        if index is None:
            raise ValueError("未找到要修改的已有偏好")
        items.pop(index)
    elif removing:
        raise ValueError("撤回偏好需通过 target 指明原文本")
    if value is not None:
        for index, item in enumerate(items):
            if item.text == value.text:
                if isinstance(value, ObjectivePreference) and not isinstance(item, ObjectivePreference):
                    items[index] = value
                break
        else:
            items.append(value)
    return brief.model_copy(update={"preferences": tuple(items)})


def _apply(brief: RequirementBrief, edit: ProposedEdit, source: UserSource,
           external: RequirementQuestion | None = None) -> RequirementBrief:
    name = edit.field
    removing = edit.operation == "remove"
    if removing and (edit.has_number or edit.options):
        raise ValueError("撤回条目不应附带新数值或选项")
    if edit.scope == "absolute" and name not in _DIMS:
        raise ValueError("绝对边界仅适用于外形尺寸")

    def number(previous):
        return _replace(previous, None if removing else _numeric(edit, source, previous, external), edit)

    if name in _DIMS:
        return _apply_envelope(brief, edit, number, external)
    if name in _OPERATING or name == "case_note":
        old = brief.operating.get("default", OperatingConditions())
        if name == "case_note":
            if not edit.text or removing:
                raise ValueError("工况备注需提供说明文本")
            entry = old if any(note.text == edit.text for note in old.notes) else old.model_copy(
                update={"notes": (*old.notes, Statement(text=edit.text, source=source))}
            )
        else:
            entry = old.model_copy(update={"facts": _entry(old.facts, name, number(old.facts.get(name)))})
        return brief.model_copy(update={"operating": _entry(brief.operating, "default", entry)})
    if name in _INTERNAL:
        return brief.model_copy(update={"design_values": _entry(
            brief.design_values, name, number(brief.design_values.get(name)),
        )})
    if name in _CHOICES:
        return _apply_choice(brief, edit, source)
    if name in _METRICS:
        items = list(brief.quantitative_requirements)
        index = next((i for i, item in enumerate(items) if item.metric == name), None)
        value = number(items[index].limit if index is not None else None)
        if index is not None:
            items.pop(index)
        if value is not None:
            items.insert(index if index is not None else len(items),
                         QuantitativeRequirement(metric=name, limit=value))
        return brief.model_copy(update={"quantitative_requirements": tuple(items)})
    if name in ("application", "preference"):
        return _apply_statement(brief, edit, source)
    raise ValueError(f"不支持的需求字段：{name}")


def _envelope_conflict(brief: RequirementBrief) -> tuple[str, ...]:
    bounds = {}
    for dim in _DIMS:
        size = brief.envelope.get(dim)
        facts = [f for f in (size.requested, size.absolute)
                 if f and f.authority != Authority.USER_APPROXIMATE] if size else []
        limits = [f.bounds() for f in facts]
        lo = max((x for x, _ in limits if x is not None), default=-math.inf)
        hi = min((y for _, y in limits if y is not None), default=math.inf)
        if lo > hi:
            return (dim,)
        if size and size.requested and size.absolute and size.requested.authority != Authority.USER_APPROXIMATE:
            abs_lo, abs_hi = size.absolute.bounds()
            if any((abs_lo is not None and v < abs_lo) or (abs_hi is not None and v > abs_hi)
                   for v in size.requested.bounds() if v is not None):
                return (dim,)
        bounds[dim] = (lo, hi)
    if bounds["d_mm"][0] >= bounds["D_mm"][1]:
        return ("d_mm", "D_mm")
    return ()


def _blockers(brief: RequirementBrief, block_reason: str | None) -> tuple[str, ...]:
    needed = [block_reason] if block_reason else []
    for key in _DIMS:
        size = brief.envelope.get(key)
        fact = size.requested if size else None
        if not (size and ((size.absolute and size.absolute.has_number) or (
            fact and (fact.authority == Authority.AGENT_DECIDED
                      or fact.has_number and fact.authority != Authority.USER_APPROXIMATE)
        ))):
            needed.append(_LABELS[key])
    for key, fact in brief.design_values.items():
        if not fact.resolved_internal():
            needed.append(f"{_LABELS.get(key, key)}的固定值或完整上下限")
        elif key == "Z" and fact.has_number:
            lo, hi = fact.bounds()
            if lo > ROBAS_MAX_BALL_COUNT or hi < 3:
                needed.append(f"钢球数量超出求解器范围（3～{ROBAS_MAX_BALL_COUNT}）")
    facts = brief.operating.get("default", OperatingConditions()).facts
    for key in (*_SPEEDS, *_LOADS):
        fact = facts.get(key)
        if not fact or fact.value is None:
            needed.append(_LABELS[key] + ("的具体计算值" if fact and fact.has_number else ""))
    if not any(isinstance(p, ObjectivePreference) for p in brief.preferences):
        needed.append("优化指标和方向")
    if (any(req.metric == "bearing_temperature_limit_c" for req in brief.quantitative_requirements)
            and "reference_temperature" not in brief.design_choices
            and not any(fact.has_number for case in brief.operating.values()
                        for key, fact in case.facts.items() if key in _THERMAL)):
        needed.append("与温度上限相关的环境或供油温度")
    return tuple(needed)


def _prompt_brief(value):
    """Strip source transcripts from brief state sent to the LLM."""
    if isinstance(value, dict):
        return {k: _prompt_brief(v) for k, v in value.items() if k != "source"}
    if isinstance(value, list):
        return [_prompt_brief(v) for v in value]
    return value


class RequirementAgent:
    """One in-process requirement conversation. Model proposals pass deterministic validation."""

    def __init__(self, model):
        self.model = model.bind(response_format={"type": "json_object"}, max_tokens=2000)
        self.brief = RequirementBrief()
        self._history: list[dict[str, str]] = []
        self._block_reason: str | None = None
        self._external_question: RequirementQuestion | None = None
        self._turn = 0

    def status(self) -> tuple[str, ...]:
        return _blockers(self.brief, self._block_reason)

    def record_external_question(self, question: RequirementQuestion) -> None:
        """Record a question displayed by the workflow without mutating the brief."""
        self._external_question = question
        self._history = [*self._history[-9:], {"role": "assistant", "content": question.text}]

    def respond(self, message: str, *, external_question: RequirementQuestion | None = None) -> RequirementTurn:
        if not message.strip():
            raise ValueError("需要非空的用户输入")
        self._turn += 1
        active_external = external_question or self._external_question
        self._external_question = None
        context = {
            "brief": _prompt_brief(self.brief.model_dump(mode="json", exclude_defaults=True)),
            "blockers": self.status(),
            "external_question": active_external.model_dump(exclude_none=True) if active_external else None,
            "material_catalog": material_catalog_hint(),
            "fields": (*_DIMS, *_OPERATING, *_INTERNAL, *_CHOICES, *_METRICS,
                       "application", "case_note", "preference"),
        }
        messages = [
            {"role": "system", "content": _SYSTEM + "\n当前状态：" + json.dumps(context, ensure_ascii=False, separators=(",", ":"))},
            *self._history,
            {"role": "user", "content": message},
        ]
        usage = {}
        try:
            response = self.model.invoke(messages)
            usage = {key: int((response.usage_metadata or {}).get(key, 0))
                     for key in ("input_tokens", "output_tokens", "total_tokens")}
            draft = TurnDraft.model_validate_json(response.content)
        except (OpenAIError, OSError, ValidationError) as exc:
            reply = ("模型返回格式无效，请重试。" if isinstance(exc, ValidationError)
                     else "需求模型服务暂时不可用，原有参数已保留，请重试。")
            return RequirementTurn(brief=self.brief, ready_for_design=False, blockers=self.status(),
                                   reply=reply, usage=usage, error_type=type(exc).__name__,
                                   external_resolution="PENDING" if active_external else None)

        previous = updated = self.brief
        changed_fields: list[str] = []
        rejected: list[RejectedEdit] = []
        soft_target = (active_external.target.field if active_external
                       and active_external.permission_range is not None and active_external.target else None)

        for raw in draft.edits:
            name = str(raw.get("field") or "unknown")
            try:
                edit = ProposedEdit.model_validate(raw)
                if edit.field == soft_target and draft.external_resolution != "ACCEPTED":
                    raise ValueError("请明确同意后再修改软边界")
                source = UserSource(turn=self._turn, message=message)
                trial = _apply(updated, edit, source, active_external)
                conflict = _envelope_conflict(trial)
                if conflict:
                    raise ValueError("外形尺寸边界存在冲突，已保留原有边界")
                if trial != updated:
                    changed_fields.append(edit.field)
                updated = trial
            except (ValidationError, ValueError) as exc:
                reason = "提取格式不完整" if isinstance(exc, ValidationError) else str(exc).splitlines()[0]
                rejected.append(RejectedEdit(field=name, reason=reason))

        changed = tuple(dict.fromkeys(changed_fields))
        if updated != previous:
            self.brief = updated.model_copy(update={"revision": previous.revision + 1})
        self._block_reason = draft.block_reason

        blockers = self.status()
        ready = not blockers and not rejected
        resolution: ExternalResolution | None = None
        if active_external:
            resolution = "PENDING"
            if active_external.permission_range is not None:
                if soft_target in changed:
                    resolution = "ACCEPTED"
                elif draft.external_resolution == "DECLINED" and not any(r.field == soft_target for r in rejected):
                    resolution = "DECLINED"
            elif ready:
                if draft.external_resolution in ("ANSWERED", "DECLINED"):
                    resolution = draft.external_resolution
                elif changed:
                    resolution = "ANSWERED"
            ready = ready and resolution != "PENDING"

        reply = draft.reply.strip()
        if rejected:
            notes = "；".join(f"{_LABELS.get(item.field, item.field)}（{item.reason}）" for item in rejected)
            reply = "\n".join(filter(None, (reply, f"注：以下项未写入，已保留原值：{notes}。")))
        if ready and (changed or not reply):
            reply = "\n".join(filter(None, (reply, "需求已齐备，可以开始设计计算。")))
        elif blockers and not reply:
            reply = "请补充" + "、".join(blockers) + "。"
        elif not reply and active_external:
            reply = active_external.text

        self._history = [*self._history[-8:], {"role": "user", "content": message},
                         {"role": "assistant", "content": reply}]

        return RequirementTurn(
            brief=self.brief, ready_for_design=ready, blockers=blockers,
            pending_design_bounds=self.brief.pending_design_bounds(),
            reply=reply, changed=changed, rejected=tuple(rejected), usage=usage,
            external_resolution=resolution,
        )
