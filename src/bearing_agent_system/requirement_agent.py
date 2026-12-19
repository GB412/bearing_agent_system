"""Standalone model-assisted demand capture, with a deterministic write boundary."""

import json
import math
import re
import unicodedata
from typing import Literal, get_args

from openai import OpenAIError
from pydantic import ValidationError

from .design_task import Authority
from .dgb_geometry import ROBAS_MAX_BALL_COUNT
from .requirement_models import (
    ChoiceField,
    Clarification,
    Dimension,
    DisplacementLimit,
    EditRef,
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
    MATERIAL_ALIASES,
    MATERIAL_CATEGORIES,
    MATERIAL_PARTS,
    applicable_materials,
    explicit_material_codes,
    label_key,
    lubrication_mode,
    material_catalog_hint,
    material_ids,
    material_tokens,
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
_FIXED_REFERENCE = "requested_reference_temperature_c"
_THERMAL = ("ambient_temperature_c", "oil_inlet_temperature_c",
            "bearing_temperature_c", _FIXED_REFERENCE)
_METRIC_UNITS = {
    "life_h": "h", "power_loss_w": "W", "peak_contact_stress_mpa": "MPa",
    "bearing_temperature_limit_c": "degC", "min_film_thickness_mm": "mm",
    "working_clearance_mm": "mm", "load_capacity_n": "N",
    **dict.fromkeys(get_args(StiffnessMetric), "N/m"), **dict.fromkeys(get_args(DisplacementLimit), "mm"),
}
_KEY_FIELDS = (*_DIMS, *_OPERATING, *_METRICS, *_CHOICES, *_INTERNAL, "application", "preference")
UNIT_FACTORS: dict[str, dict[str, float]] = {
    "mm": {"mm": 1.0, "cm": 10.0, "m": 1000.0, "um": 0.001, "µm": 0.001,
           "μm": 0.001,
           "毫米": 1.0, "厘米": 10.0, "微米": 0.001},
    "N": {"N": 1.0, "kN": 1000.0},
    "N/m": {"N/m": 1.0, "kN/m": 1e3, "MN/m": 1e6, "N/mm": 1e3, "kN/mm": 1e6, "N/μm": 1e6,
            "牛/米": 1.0, "千牛/米": 1e3, "兆牛/米": 1e6, "牛/毫米": 1e3, "千牛/毫米": 1e6, "牛/微米": 1e6},
    "rpm": {"rpm": 1.0, "rps": 60.0},
    "degC": {"degC": 1.0, "℃": 1.0, "°C": 1.0, "C": 1.0},
    "h": {"h": 1.0, "小时": 1.0, "hour": 1.0, "hours": 1.0},
    "W": {"W": 1.0, "kW": 1000.0},
    "MPa": {"MPa": 1.0, "兆帕": 1.0},
}
_ALIASES = {
    unit: unicodedata.normalize("NFKC", unit) for group in UNIT_FACTORS.values() for unit in group
}
_ALIASES.update({
    "K": "K", "摄氏度": "degC", "度": "degC", "°C": "°C", "转/分钟": "rpm", "转每分钟": "rpm",
    "转/分": "rpm", "转": "rpm", "千牛": "kN", "牛顿": "N", "牛": "N", "瓦": "W",
    "毫米": "mm", "厘米": "cm", "米": "m", "微米": "um", "μm": "um", "小时": "h", "兆帕": "MPa",
})
_NUMERAL_VALUES = dict(zip("零一二三四五六七八九", range(10), strict=True)) | {
    "〇": 0, "两": 2, "十": 10, "百": 100, "千": 1_000, "万": 10_000, "亿": 100_000_000,
}
_NUMBER = re.compile(
    r"(?<![A-Za-z0-9.])(?P<value>[+-]?(?:[0-9]+(?:\.[0-9]+)?|\.[0-9]+)"
    rf"(?:[eE][+-]?[0-9]+)?[万亿]?|[{''.join(_NUMERAL_VALUES)}]+)"
    r"\s*(?:(?P<unit>" + "|".join(map(re.escape, sorted(_ALIASES, key=len, reverse=True)))
    + r")(?![A-Za-z]))?"
)
_LABELS = {
    "Dw_mm": "钢球直径", "Dpw_mm": "节圆直径", "Z": "钢球数量", "free_clearance_mm": "初始游隙",
    "fi": "内沟曲率系数", "fo": "外沟曲率系数",
    "power_loss_w": "摩擦功耗", "life_h": "寿命", "peak_contact_stress_mpa": "最大赫兹接触应力",
    "materials": "轴承材料", "shaft_material": "轴材料", "housing_material": "轴承座材料",
    "d_mm": "安装内径", "D_mm": "允许外径", "B_mm": "允许宽度",
    "inner_speed_rpm": "轴承内圈转速", "outer_speed_rpm": "外圈转速或是否固定",
    "radial_load_n": "单轴承径向载荷", "axial_load_n": "单轴承轴向载荷",
    "inner_ring_material": "内圈材料", "outer_ring_material": "外圈材料", "ball_material": "滚动体材料",
    "lubrication_mode": "润滑方式", "lubricant": "润滑油牌号", "cage_material": "保持架材料",
    "inner_fit": "内圈配合", "outer_fit": "外圈配合", "assembly_temperature": "装配基准温度",
    "axial_stiffness_n_m": "轴向刚度", "radial_stiffness_y_n_m": "Y 向径向刚度",
    "radial_stiffness_z_n_m": "Z 向径向刚度",
    "axial_relative_displacement_abs_mm": "轴向套圈相对位移绝对值",
    "radial_relative_displacement_y_abs_mm": "Y 向套圈相对位移绝对值",
    "radial_relative_displacement_z_abs_mm": "Z 向套圈相对位移绝对值",
    _FIXED_REFERENCE: "给定套圈参考温度", "reference_temperature": "参考温度的设计委托",
}
PROMPT_VERSION = "requirement-v21"
_SYSTEM = """你是单列深沟球轴承的需求分析 Agent。理解用户意图，按本轮原话更新需求。只返回一个 JSON 对象，格式如下。
{"edits":[{"field":"D_mm","upper":110,"unit":"mm","authority":"USER_BOUNDED","quote":"外径不超过110 mm"}],"questions":[],"reply":""}
clarification、clarification_resolved、clarification_withdrawn、resolution_quote、resolve_conflicts 都是可选的顶层字段，不能放进 edits。

【事实与来源】
以程序状态 brief 为已生效事实。只提交本轮新增或修改的内容，冲突回退后用户重申但 brief 缺失的值也要提交。
每条 edit 写 field 和 quote。quote 逐字引用本轮最小完整证据，保留对象、方向、数值、单位、比较词和否定条件。
本轮能独立说明的事实只引用本轮。短答需借用上下文时，context_quote 逐字引用对应字段、工况和边界的待答问题。
咨询、假设、未确定项不写入。仅有上下文不代表用户授权。用户接受具体选项时按固定值记录。

【数值与工况】
数值用原单位 unit，忽略字段后缀，换算交给程序。中文数量展开为数字。定值用 value 和 USER_FIXED，近似值用 USER_APPROXIMATE。
范围和硬阈值用 authority="USER_BOUNDED"，下限 lower，上限 upper，只写给定的端点，未知端点留空。优先尺寸用 USER_SOFT_BOUND，
只有安装尺寸的绝对边界另写 scope="absolute" 和 USER_BOUNDED，其他字段省略 scope。严格不等式不能直接改为闭区间。
例：{"field":"working_clearance_mm","lower":0,"upper":20,"unit":"μm","authority":"USER_BOUNDED","quote":"工作游隙0～20 μm"}。
运行条件以单只轴承为准。转速、载荷分别引用对应套圈或方向。数字零值照录。
所有用语言明确表达的零载荷或静止转速（含追问后的答复）都必须写 value=0、implicit_zero=true、authority="USER_FIXED"。
缺失、很小、未测或有歧义均不得推断为零。
用户指定独立工况时，每个工况写一组带 case 的运行参数，约束用相同 case 标签。只将明确共用的条件放入默认组。设备额定值不能直接当作轴承工况。
区分环境、进油、工作与给定套圈温度。给定套圈温度写 requested_reference_temperature_c，reference_temperature 只表示委托。
配合和装配温度用 inner_fit、outer_fit、assembly_temperature 的 text，保留正负号和单位。
刚度与位移按轴向 X、径向 Y/Z 区分，载荷方向为 Z。位移限制只支持套圈相对位移分量绝对值，方向或口径不明先澄清。

【选型】
离散选项必须写 authority。固定 USER_FIXED 只填 text，允许范围 USER_BOUNDED 只填 options，完全委托 AGENT_DECIDED 不填值。
范围内自主选择仍保留范围。排除后任选只提交一次 exclude，例如
{"field":"ball_material","operation":"exclude","authority":"USER_BOUNDED","text":"陶瓷球","quote":"禁止陶瓷球，其余自选"}。
每个部件合并成一条。材料写目录类别或牌号短名，修饰词留在 quote，不指定供应商。将路线描述拆成各部件允许项。套圈分别写 inner_ring_material 和 outer_ring_material，
滚动体写 ball_material。仅当三者的允许集合相同时才用 materials，混合陶瓷只用陶瓷球，套圈仍为钢制。整体委托不能覆盖部件限制。油润滑用 lubrication_mode 的 text="oil"。

【用途与目标】
用途写 application，偏好按顺序分别写 preference，内容用 text。仅在明确要求优化时加 objective，例如
{"field":"preference","text":"降低功耗","objective":{"metric":"power_loss_w","direction":"MIN"},"quote":"功耗最低"}。
目标方向 MIN 或 MAX。可用 power_loss_w、life_h、peak_contact_stress_mpa、peak_local_film_temperature_c、working_clearance_m、
envelope_volume_mm3、bore_diameter_mm、outside_diameter_mm、width_mm、各刚度字段及位移字段对应的 _m 指标。
门槛、背景期望不自动变成目标。不自行选择权重、寿命模型或代表工况。

【变更与澄清】
operation 新增用 set，补全已有范围或更正用 replace，撤回已存要求用 remove。修改旧偏好用 target 指明原文本。
撤销要求、改变锁定或放宽限制须当轮明确授权，在对应 edit 写 authorization="explicit"。permission_range 只改用户明确同意并给出数值的软边界端点，保留 USER_SOFT_BOUND 和原绝对边界。
撤回未生效的尺寸冲突用 resolve_conflicts 字段名数组，保留原值。仅在 pending_clarification 或 external_question 存在时，明确答复写 clarification_resolved=true，
拒绝修改或撤回申请写 clarification_withdrawn=true，均用 resolution_quote 引用本轮原话。模糊答复保留待确认状态。
超出单列深沟球轴承范围、硬要求无对应字段或授权有歧义时，必须用顶层 clarification 阻止交接，例如
{"edits":[],"clarification":{"question":"当前仅支持单列深沟球轴承，是否调整类型？","quote":"设计滚子轴承"},"questions":[],"reply":""}。
不同物理量不能替代，无法表达的要求不能只放进 reply。只在 questions 中追问交接所缺的必要信息，已知字段标明 target 和适用单位，
例如 {"text":"安装内径是多少毫米？","target":{"field":"d_mm"},"unit":"mm"}。可委托的专业细节留给设计。
reply 默认空字符串，仅回答用户明确的咨询，不复述需求和状态。"""
_MODE_PROMPTS = {
    "autonomous": "用弱交互方式推进。每轮只问一个最重要的阻塞事项。主动把可委托的细节留给后续设计，"
                  "不发起可选讨论；用户明确提问时仍简洁解答。",
    "collaborative": "用人机协同方式沟通。每轮可合并询问至多两个相关的阻塞事项，"
                     "必要时用一两句话解释关键假设或范围取舍，方便用户指出不合适的地方。",
}


def _read_number(token: str) -> float:
    """Parse Arabic digits, Chinese numerals, or an Arabic number with a magnitude suffix."""
    try:
        return float(token)
    except ValueError:
        pass
    if token[-1] in "万亿":
        try:
            return float(token[:-1]) * _NUMERAL_VALUES[token[-1]]
        except ValueError:
            pass
    digits = [_NUMERAL_VALUES[char] for char in token]
    if max(digits) < 10:
        return float("".join(str(int(digit)) for digit in digits))
    total = section = 0.0
    digit = None
    for number in digits:
        if number < 10:
            digit = number
        elif number < 10000:
            section += (digit if digit is not None else 1) * number
            digit = None
        else:
            total += (section + (digit or 0) or 1) * number
            section, digit = 0.0, None
    return total + section + (digit or 0)


def _minus_prefix(prefix: str) -> bool:
    prefix = prefix.rstrip()
    # A dash between numbers (e.g. 0 - 5 μm) separates range endpoints.
    return prefix.endswith("负") or (
        prefix.endswith(("−", "-", "－")) and not prefix[:-1].rstrip()[-1:].isdigit()
    )


def _numbers(quote: str, *, signed: bool = False) -> list[tuple[float, str | None]]:
    text = unicodedata.normalize("NFKC", quote)
    text = re.sub(r"(?<=[0-9]),(?=[0-9]{3}(?![0-9]))", "", text)
    readings = []
    for match in _NUMBER.finditer(text):
        value = _read_number(match["value"])
        # The numeric token itself only includes an attached ASCII sign.
        if signed and _minus_prefix(text[:match.start()]):
            value = -abs(value)
        readings.append((value, _ALIASES.get(match["unit"])))
    return readings


def fit_measurement(field: str, text: str) -> float | None:
    """Resolve one sourced fit value in µm or assembly reference temperature in °C."""
    numbers = _numbers(text, signed=True)
    if len(numbers) != 1:
        return None
    number, unit = numbers[0]
    factors = UNIT_FACTORS["degC"] if field == "assembly_temperature" else {"um": 1, "mm": 1000}
    return number * factors[unit] if unit in factors and math.isfinite(number) else None


def _reference_readings(quote: str) -> list[tuple[float, str]]:
    if not any(term in quote.casefold() for term in ("套圈参考温度", "固体参考温度", "solid reference temperature")):
        return []
    return [(number, unit) for number, unit in _numbers(quote) if unit in (*UNIT_FACTORS["degC"], "K")]


def _fixed_reference_edit(proposal: dict, readings: list[tuple[float, str]]) -> dict:
    # Accept the misplaced fixed reference through the usual numeric validation path.
    if len(readings) != 1:
        raise ValueError("请单独给出本工况的套圈参考温度和单位")
    value = proposal.get("value")
    unit = proposal.get("unit")
    if value is None or isinstance(value, str):
        text = value if isinstance(value, str) else proposal.get("text")
        supplied = _numbers(text) if isinstance(text, str) else readings
        if len(supplied) != 1:
            raise ValueError("需要一个明确的套圈参考温度数值")
        value, supplied_unit = supplied[0]
        unit = supplied_unit or unit
    return proposal | {"value": value, "unit": unit or readings[0][1]}


def _choice_value(field: str, value: str, quote: str) -> str:
    if field in _FIT_CHOICES:
        normalized = fit_measurement(field, value)
        original = fit_measurement(field, quote)
        if normalized is not None or original is not None:
            if normalized is None or original is None or not math.isclose(normalized, original, abs_tol=1e-9):
                raise ValueError("配合或装配温度的数值及单位与原话不符")
            return f"{original:.15g} " + ("°C" if field == "assembly_temperature" else "μm")
    if field == "lubrication_mode":
        return lubrication_mode(value)
    return oil_key(value).upper() if field == "lubricant" else value


def _normalize_number(value: float, unit: str | None, expected: str | None) -> float:
    if expected == "degC" and unit == "K":
        return value - 273.15
    if unit is None and expected is None:
        return float(value)
    factor = UNIT_FACTORS.get(expected, {}).get(unit)
    if factor is None or not math.isfinite(value * factor):
        raise ValueError("数值或单位无效")
    return value * factor


def _unit(unit: str | None, expected: str | None) -> str | None:
    if unit is None:
        return None
    normalized = _ALIASES.get(unicodedata.normalize("NFKC", unit), unit)
    if normalized in UNIT_FACTORS.get(expected, {}) or (expected == "degC" and normalized == "K"):
        return normalized
    raise ValueError(f"单位不适用于 {expected or '无量纲参数'}")


def _expected_unit(name: str) -> str | None:
    if name in _METRICS:
        return _METRIC_UNITS[name]
    return next((unit for suffix, unit in (("_mm", "mm"), ("_rpm", "rpm"),
                                         ("_n", "N"), ("_c", "degC")) if name.endswith(suffix)), None)


def _ref(field, case=None, scope="active") -> EditRef:
    if field in _OPERATING:
        case = case if case != "default" else None
    elif field not in _METRICS:
        case = None
    return EditRef(field=field, case=case, scope=scope if field in _DIMS else "active")


def _original_quote(message: str, quote: str) -> str:
    """Allow spacing at a number/unit boundary only. Keep the actual source span."""
    if quote in message:
        return quote
    parts = re.split(r"(?<=\d)[ \t]*(?=[a-zA-Z°℃μµ])", quote)
    match = re.search(r"[ \t]*".join(map(re.escape, parts)), message)
    return match[0] if match else quote


def _numeric_citation(edit: ProposedEdit, source: UserSource) -> str:
    """Scope numeric evidence without interpreting how the user expressed zero."""
    quote = edit.quote
    if quote[0].isdigit() and not re.search(r"(?<![\d.])" + re.escape(quote), source.message):
        raise ValueError("请引用完整数值，不能截取其中部分数字")
    clause = quote
    if edit.field in _METRICS or (edit.field in _LOADS and quote[0].isdigit()):
        # A bare number can omit the comparison or load direction.
        parts = re.split(r"[，、。；;\n]|,(?!\d{3}\b)", source.message)
        matches = [part for part in parts if quote in part]
        if not matches and edit.field in _METRICS:
            units = UNIT_FACTORS.get(_expected_unit(edit.field), {})
            matches = [part for part in parts if part in quote and any(u in units for _, u in _numbers(part))]
        clause = matches[0] if len(matches) == 1 else quote
    if edit.field in _METRICS:
        lower = re.search(r"至少|不(?:得|能|应|可)?(?:低于|小于|少于)|下限|>=|≥", clause)
        upper = re.search(r"至多|最多|不(?:得|能|应|可)?(?:高于|大于|超过)|上限|<=|≤", clause)
        if (lower and edit.lower is None) or (upper and edit.upper is None):
            raise ValueError("约束方向与原话不符，请确认该指标的上限或下限")
    if edit.field in _LOADS or edit.implicit_zero:
        if edit.field in _SPEEDS:
            own, other = ("内圈", "外圈") if edit.field == "inner_speed_rpm" else ("外圈", "内圈")
        else:
            own, other = ("径向", "轴向") if edit.field == "radial_load_n" else ("轴向", "径向")
        if other in clause and own not in clause and not edit.implicit_zero:
            raise ValueError("载荷方向与引用不符")
        if other in quote:
            if own not in quote and edit.implicit_zero and edit.field in _LOADS:
                # A pure load can include the magnitude for the other axis.
                return ""
            parts = re.split(r"[，、。；;\n]|,(?!\d{3}\b)|(?<=\d)(?=径向|轴向)", quote)
            relevant = [part for part in parts if own in part]
            if len(relevant) != 1 or other in relevant[0]:
                raise ValueError("请分别引用各方向载荷或各套圈转速")
            return relevant[0]
    return quote


def _numeric(edit: ProposedEdit, source: UserSource, previous: NumericFact | None,
             question: RequirementQuestion | None) -> NumericFact:
    expected = _expected_unit(edit.field)
    authority = edit.authority
    if not edit.has_number:
        if authority not in (None, Authority.AGENT_DECIDED):
            raise ValueError("缺少用户数值")
        if authority == Authority.AGENT_DECIDED and edit.field not in (*_DIMS, *_INTERNAL):
            raise ValueError("外部工况需要用户提供依据")
        return NumericFact(authority=authority, unit=expected, reported_unit=None, source=source)
    if (edit.value is not None and authority not in (Authority.USER_FIXED, Authority.USER_APPROXIMATE)
            or edit.value is None and authority not in (Authority.USER_BOUNDED, Authority.USER_SOFT_BOUND,
                                                       Authority.USER_APPROXIMATE)):
        raise ValueError("权限与定值或范围的表达不一致")
    if edit.field in _DIMS and edit.scope == "absolute" and authority != Authority.USER_BOUNDED:
        raise ValueError("绝对装配边界必须明确为硬限")
    if authority == Authority.USER_SOFT_BOUND and edit.field not in _DIMS:
        raise ValueError("软设计边界适用于外形尺寸，工况按用户原条件记录")
    if edit.field in _METRICS and authority != Authority.USER_BOUNDED:
        raise ValueError("定量硬要求须为明确比较边界，期望值请作为偏好记录")

    if edit.implicit_zero and (edit.value != 0 or edit.field not in (*_SPEEDS, *_LOADS)):
        raise ValueError("语义零值只适用于用户明确说明的载荷或转速")
    if edit.implicit_zero and edit.context_quote and not question:
        raise ValueError("简短确认需要对应上轮的同一工况问题")
    asked_unit = _unit(question.unit, expected) if question else None
    bare_number = _NUMBER.fullmatch(unicodedata.normalize("NFKC", edit.quote).rstrip("。.!?"))
    inherited_unit = asked_unit or (
        previous.reported_unit if previous and not edit.context_quote and not bare_number else None
    )
    reported = _unit(edit.unit, expected) or inherited_unit or (expected if edit.implicit_zero else None)
    if expected and reported is None:
        raise ValueError("需要明确单位")

    signed = edit.field in ("free_clearance_mm", "working_clearance_mm")
    tokens = _numbers(_numeric_citation(edit, source), signed=signed)
    if not tokens and question and question.permission_range is None and edit.context_quote and not edit.implicit_zero:
        tokens = _numbers(edit.context_quote, signed=signed)
    supported_units = UNIT_FACTORS.get(expected, {})
    shared_units = {unit for _, unit in tokens if unit is not None}
    shared_unit = next(iter(shared_units)) if len(shared_units) == 1 else None
    evidence = []
    for raw, unit in tokens:
        if unit is None:
            unit = shared_unit or (inherited_unit if not shared_units else None)
        if (unit in supported_units or expected == "degC" and unit == "K"
                or expected is None and unit is None):
            evidence.append(_normalize_number(raw, unit, expected))

    new = {}
    for key in ("value", "lower", "upper"):
        value = getattr(edit, key)
        if value is None:
            continue
        number = _normalize_number(value, reported, expected)
        if (not edit.implicit_zero or evidence) and not any(
            math.isclose(number, known, rel_tol=1e-12, abs_tol=1e-9) for known in evidence
        ):
            raise ValueError("引用未提供该数值或相容单位")
        positive = edit.field in (*_DIMS, "Dw_mm", "Dpw_mm", "Z", "fi", "fo")
        nonnegative = edit.field not in (*_SPEEDS, "free_clearance_mm", "working_clearance_mm")
        if positive and number <= 0 or nonnegative and expected != "degC" and number < 0:
            raise ValueError("参数超出允许的物理取值")
        if expected == "degC" and number <= -273.15:
            raise ValueError("温度必须高于绝对零度")
        if edit.field == "Z" and not number.is_integer():
            raise ValueError("球数必须为整数")
        new[key] = number
    return NumericFact(**new, authority=authority, unit=expected, reported_unit=reported, source=source)


def _relaxes(previous, candidate, field: str) -> bool:
    if isinstance(previous, NumericFact) and previous.authority in (
        Authority.USER_FIXED, Authority.USER_BOUNDED, Authority.USER_SOFT_BOUND,
    ):
        if candidate is None or candidate.authority in (None, Authority.AGENT_DECIDED, Authority.USER_APPROXIMATE):
            return True
        if previous.authority == Authority.USER_FIXED:
            return candidate.authority != Authority.USER_FIXED or (field in _DIMS and previous.value != candidate.value)
        if previous.authority == Authority.USER_BOUNDED and candidate.authority == Authority.USER_SOFT_BOUND:
            return True
        lo, hi = previous.bounds()
        new_lo, new_hi = candidate.bounds()
        return ((lo is not None and (new_lo is None or new_lo < lo))
                or (hi is not None and (new_hi is None or new_hi > hi)))
    if isinstance(previous, RoutePreference) and previous.authority != Authority.AGENT_DECIDED:
        if candidate is None or candidate.authority == Authority.AGENT_DECIDED:
            return True
        allowed_before = previous.options or (previous.selection,)
        allowed_after = candidate.options or (candidate.selection,)
        return not set(allowed_after) <= set(allowed_before)
    return False


def _replace(previous, candidate, edit: ProposedEdit):
    if previous is not None and candidate is not None:
        if previous.model_dump(exclude={"source", "reported_unit"}) == candidate.model_dump(
            exclude={"source", "reported_unit"},
        ):
            return previous
        known = not isinstance(previous, NumericFact) or previous.has_number or previous.authority is not None
        # Supplying a missing endpoint completes an internal range. Relaxations still require approval.
        if edit.field in _INTERNAL and not previous.resolved_internal():
            known = False
        if edit.operation == "set" and known:
            raise ValueError("已有用户要求，修改需要明确更正或授权")
    if edit.operation == "remove" and previous is None:
        raise ValueError("没有对应的现有要求可撤回")
    if _relaxes(previous, candidate, edit.field) and edit.authorization != "explicit":
        raise ValueError("改变锁定配置、放宽已有范围或解除限制需要用户明确授权")
    return candidate


def _entry(mapping, name, value):
    edited = mapping.copy()
    if value is None:
        edited.pop(name, None)
    else:
        edited[name] = value
    return edited


class _MaterialFormatError(ValueError):
    """A grounded material proposal can be reformatted without changing permissions."""


_RINGS = ("inner_ring_material", "outer_ring_material")
_CATEGORY = re.compile("|".join(map(re.escape, sorted(MATERIAL_CATEGORIES, key=len, reverse=True))))


def _ring_only(edit: ProposedEdit) -> bool:
    # Only split a collective field when its own evidence explicitly scopes it.
    return (edit.field == "materials" and any(term in edit.quote for term in ("套圈", "内外圈"))
            and not any(term in edit.quote for term in ("滚动体", "钢球", "陶瓷球", "球材")))


def _check_material(edit: ProposedEdit, cited: str, selected: tuple[str, ...], withdrawal: bool) -> str | None:
    """Validate each option and keep an explicitly cited grade (including nominal proxies)."""
    if edit.operation == "set":
        parts = re.split(r"[，,。；;\n]", cited)
        marker = {"inner_ring_material": "内圈", "outer_ring_material": "外圈",
                  "ball_material": "滚动体", "cage_material": "保持架"}.get(edit.field)
        if marker and any(marker in part for part in parts):
            # Keep unlabelled continuations (e.g. a second grade after a comma).
            cited = "，".join(part for part in parts if marker in part or not re.search(
                r"内圈|外圈|滚动体|保持架|润滑油|油品", part))
    codes = explicit_material_codes(cited)
    if edit.operation == "set" and selected and any(
        token[0].isalpha() and token[-1].isdigit() and token not in codes for token in material_tokens(cited)
    ):
        raise ValueError("材料引文包含未确认的牌号，请单独确认材料范围")
    evidence = label_key(cited)
    stated_grades = set(codes.values())
    stated_grades.update(record[0] for alias, record in MATERIAL_ALIASES.items()
                         if not alias.isascii() and alias in evidence)
    # Match the most specific catalog expression once. M50轴承钢 describes one grade.
    for code in codes:
        evidence = evidence.replace(label_key(code) + "轴承钢", label_key(code))
    stated_categories = [material_ids(match[0]) for match in _CATEGORY.finditer(evidence)]
    if "全钢" in cited:
        stated_categories.append(material_ids("轴承钢"))
    if (edit.authority == Authority.AGENT_DECIDED and edit.operation == "set"
            and (material_ids(edit.text or "") or edit.options or (stated_grades or stated_categories) and not withdrawal)):
        raise ValueError("材料范围与完全委托冲突，请确认允许的材料")
    ids = set()
    needs_format = False
    for label in selected:
        matches = material_ids(label)
        if not matches:
            if not explicit_material_codes(label) and (
                any(c.isdigit() or c.isascii() and c.isalpha() for c in label)
                or not any(cat in cited for cat in MATERIAL_CATEGORIES)
            ):
                raise ValueError("材料目录无法识别该选项")
            needs_format = True
            continue
        if edit.field in MATERIAL_PARTS and not matches & applicable_materials(edit.field):
            raise ValueError("该部件没有适用的材料记录")
        if edit.operation == "set" and label_key(label) in MATERIAL_CATEGORIES and matches not in stated_categories:
            if any(matches > group for group in stated_categories):
                raise _MaterialFormatError("保留用户给出的具体材料类别")
            if any(matches < group for group in stated_categories):
                raise ValueError("不能未经确认缩小材料类别")
        if edit.operation == "set" and explicit_material_codes(label) and not matches <= stated_grades:
            raise ValueError("请保留原有类别，不能自行指定具体牌号或供应商")
        ids.update(matches)
    if needs_format:
        raise _MaterialFormatError("请用目录中的标准牌号或类别表达材料选项")
    if edit.operation == "set" and selected and _ring_only(edit):
        raise _MaterialFormatError("套圈要求请分别写入内圈与外圈")
    if codes and ids and ids.isdisjoint(codes.values()):
        raise ValueError("结构化材料与引文中的已知材料牌号不一致")
    # Replacement and exclusion quotes may also mention the previous grade.
    if edit.operation == "set" and ids:
        stated = stated_grades.union(*stated_categories)
        if stated and stated != ids:
            raise ValueError("材料选项与引文中的牌号或类别不一致")
        if edit.authority == Authority.USER_BOUNDED and edit.text and edit.options:
            raise _MaterialFormatError("限定材料只填写备选列表，不同时填写单一选择")
    return next(iter(codes)) if len(codes) == 1 and ids else None


def _apply(brief: RequirementBrief, edit: ProposedEdit, source: UserSource,
           question: RequirementQuestion | None = None, *, withdrawal=False):
    name = edit.field
    case = edit.case or "default"
    removing = edit.operation == "remove"
    if edit.authorization == "ambiguous":
        raise ValueError("请先澄清用户授权的具体改动")
    if removing and (edit.has_number or edit.options):
        raise ValueError("撤回应指向已存条目，不能带拟删除的数值或选项")
    if edit.operation == "exclude" and name not in MATERIAL_PARTS:
        raise ValueError("该排除要求需明确可接受的选项")

    def number(previous):
        return _replace(previous, None if removing else _numeric(edit, source, previous, question), edit)

    if edit.scope == "absolute" and name not in _METRICS and (
        name not in _DIMS or not removing and not edit.has_number
    ):
        raise ValueError("绝对装配边界必须有实际尺寸限制")
    if name in _DIMS:
        old = brief.envelope.get(name, SizeRequirement())
        key = "absolute" if edit.scope == "absolute" else "requested"
        value = old.model_copy(update={key: number(getattr(old, key))})
        if question and question.permission_range is not None:
            original, changed = old.requested, value.requested
            if (not original or original.authority != Authority.USER_SOFT_BOUND
                    or not changed or changed.authority != Authority.USER_SOFT_BOUND
                    or edit.authorization != "explicit" or not changed.has_number):
                raise ValueError("请明确同意并给出新的软边界数值")
            lower, upper = original.bounds()
            changed_lower, changed_upper = changed.bounds()
            allowed = question.permission_range
            if ((changed_lower is not None and (not allowed.contains(changed_lower)
                                                 or changed_lower > (lower if lower is not None else allowed.lower)))
                or (changed_upper is not None and (not allowed.contains(changed_upper)
                                                     or changed_upper < (upper if upper is not None else allowed.upper)))):
                raise ValueError("授权范围必须保留原允许区间且不能超过绝对边界")
            updated = changed.model_dump() | {
                "lower": lower if changed_lower is None else changed_lower,
                "upper": upper if changed_upper is None else changed_upper,
            }
            value = value.model_copy(update={"requested": NumericFact.model_validate(updated)})
        return brief.model_copy(update={"envelope": _entry(brief.envelope, name, value)})
    if name in _OPERATING or name == "case_note":
        old = brief.operating.get(case, OperatingConditions())
        if name == "case_note":
            if not edit.text or removing:
                raise ValueError("工况备注需有原始说明")
            entry = old if any(note.text == edit.text for note in old.notes) else old.model_copy(
                update={"notes": (*old.notes, Statement(text=edit.text, source=source))}
            )
        else:
            entry = old.model_copy(update={"facts": _entry(old.facts, name, number(old.facts.get(name)))})
        return brief.model_copy(update={"operating": _entry(brief.operating, case, entry)})
    if name in _INTERNAL:
        return brief.model_copy(update={"design_values": _entry(
            brief.design_values, name, number(brief.design_values.get(name)),
        )})
    if name in _CHOICES:
        old = brief.design_choices.get(name)
        cited = edit.quote
        if question and edit.context_quote and not (
            _numbers(cited) if name in _FIT_CHOICES else explicit_material_codes(cited)
        ):
            cited = edit.context_quote
        value = None
        if not removing:
            if name == "reference_temperature" and edit.authority != Authority.AGENT_DECIDED:
                raise ValueError("参考温度委托字段只接受明确委托，给定温度需作为定量工况保存")
            selection = (_choice_value(name, edit.text, cited)
                         if edit.text and edit.authority != Authority.AGENT_DECIDED else None)
            options = tuple(dict.fromkeys(_choice_value(name, item, cited) for item in edit.options))
            selected = options or ((selection,) if selection else ())
            if name in _MATERIAL_FIELDS:
                grade = _check_material(edit, cited, selected, withdrawal)
                if selection and grade:
                    selection = grade
            if edit.operation == "exclude":
                exclusions = [material_ids(item) for item in selected]
                if edit.authority != Authority.USER_BOUNDED or not exclusions or not all(exclusions):
                    raise ValueError("请明确要排除的材料牌号或类别")
                permitted = applicable_materials(name)
                if old and old.authority != Authority.AGENT_DECIDED:
                    permitted.intersection_update(set().union(*(material_ids(item) for item in old.options or (old.selection,))))
                remaining = permitted - set().union(*exclusions)
                if not remaining:
                    raise ValueError("排除要求与当前材料权限冲突，或目录中无可用备选")
                if remaining == permitted and old and old.authority != Authority.AGENT_DECIDED:
                    return brief
                value = RoutePreference(authority=Authority.USER_BOUNDED,
                                        options=tuple(f"material:{item}" for item in sorted(remaining)), source=source)
                return brief.model_copy(update={"design_choices": _entry(brief.design_choices, name, value)})
            if edit.authority == Authority.USER_FIXED and selection and not options and not edit.has_number:
                value = RoutePreference(authority=edit.authority, selection=selection, source=source)
            elif edit.authority == Authority.USER_BOUNDED and options and not selection and not edit.has_number:
                value = RoutePreference(authority=edit.authority, options=options, source=source)
            elif edit.authority == Authority.AGENT_DECIDED and not edit.options and not edit.has_number:
                value = RoutePreference(authority=edit.authority, source=source)
            else:
                raise ValueError("选项结构与用户权限不一致")
        value = _replace(old, value, edit)
        return brief.model_copy(update={"design_choices": _entry(brief.design_choices, name, value)})
    if name in _METRICS:
        items = list(brief.quantitative_requirements)
        index = next((i for i, item in enumerate(items) if (item.metric, item.case) == (name, edit.case)), None)
        value = number(items[index].limit if index is not None else None)
        if index is not None:
            items.pop(index)
        if value is not None:
            items.insert(index if index is not None else len(items),
                         QuantitativeRequirement(metric=name, case=edit.case, limit=value))
        return brief.model_copy(update={"quantitative_requirements": tuple(items)})
    if name in ("application", "preference"):
        if not removing and not edit.text:
            raise ValueError("缺少用户表达的内容")
        value = None if removing else Statement(text=edit.text, source=source)
        if name == "application":
            return brief.model_copy(update={"application": _replace(brief.application, value, edit)})
        items = list(brief.preferences)
        if value is not None and edit.objective is not None:
            value = ObjectivePreference(text=value.text, source=value.source, objective=edit.objective)
        if edit.operation in ("remove", "replace"):
            index = next((i for i, item in enumerate(items) if item.text == edit.target), None)
            if index is None:
                raise ValueError("请明确要修改的已有偏好")
            items.pop(index)
        if value is not None and all(item.text != value.text for item in items):
            items.append(value)
        return brief.model_copy(update={"preferences": tuple(items)})
    raise ValueError("需求字段未获支持")


def _intersect(size: SizeRequirement | None):
    facts = [fact for fact in (size.requested, size.absolute)
             if fact and fact.authority != Authority.USER_APPROXIMATE] if size else []
    limits = [fact.bounds() for fact in facts]
    return (max((lo for lo, _ in limits if lo is not None), default=-math.inf),
            min((hi for _, hi in limits if hi is not None), default=math.inf))


def _geometry_conflict(brief: RequirementBrief) -> tuple[str, ...]:
    bounds = {dim: _intersect(brief.envelope.get(dim)) for dim in _DIMS}
    for dim in _DIMS:
        lo, hi = bounds[dim]
        size = brief.envelope.get(dim)
        if lo > hi:
            return (dim,)
        if size and size.requested and size.absolute and size.requested.authority != Authority.USER_APPROXIMATE:
            absolute_lo, absolute_hi = size.absolute.bounds()
            if any((absolute_lo is not None and value < absolute_lo)
                   or (absolute_hi is not None and value > absolute_hi)
                   for value in size.requested.bounds() if value is not None):
                return (dim,)
    if bounds["d_mm"][0] >= bounds["D_mm"][1]:
        return ("d_mm", "D_mm")
    return ()


def _blockers(brief: RequirementBrief, conflict: tuple[str, ...]) -> tuple[str, ...]:
    needed = [f"安装边界有冲突，请核对{'和'.join(_LABELS[key] for key in conflict)}"] if conflict else []
    if not brief.application:
        needed.append("轴承的使用场景")
    for key in _DIMS:
        size = brief.envelope.get(key)
        fact = size.requested if size else None
        if key not in conflict and not (
            size and ((size.absolute and size.absolute.has_number) or
                      (fact and (fact.authority == Authority.AGENT_DECIDED
                                 or fact.has_number and fact.authority != Authority.USER_APPROXIMATE)))
        ):
            needed.append(_LABELS[key])
    for key, fact in brief.design_values.items():
        if not fact.resolved_internal():
            needed.append(f"{_LABELS.get(key, key)}的固定值或完整上下限")
        elif key == "Z" and fact.has_number:
            lower, upper = fact.bounds()
            if lower > ROBAS_MAX_BALL_COUNT or upper < 3:
                needed.append(f"钢球数量超出当前求解器范围，请在 3～{ROBAS_MAX_BALL_COUNT} 颗内选择")
    common = brief.operating.get("default", OperatingConditions()).facts
    cases = {name: cond for name, cond in brief.operating.items() if name != "default" and cond.facts}
    cases = cases or {"default": OperatingConditions()}
    missing = {req.case for req in brief.quantitative_requirements if req.case and req.case not in cases}
    if missing:
        needed.append("请补充约束对应的运行工况：" + "、".join(sorted(missing)))
    for case, conditions in cases.items():
        values = common | conditions.facts
        for key in (*_SPEEDS, *_LOADS):
            fact = values.get(key)
            if not fact or not fact.has_number:
                needed.append(_LABELS[key] if case == "default" else f"{case}工况的{_LABELS[key]}")
    if not brief.preferences:
        needed.append("希望优先优化的方向")
    if (any(req.metric == "bearing_temperature_limit_c" for req in brief.quantitative_requirements)
            and "reference_temperature" not in brief.design_choices
            and not any(fact.has_number for case in brief.operating.values()
                        for key, fact in case.facts.items() if key in _THERMAL)):
        needed.append("与温度上限相关的实际环境或供油温度")
    return tuple(needed)


def _requires_confirmation(proposal: dict, message: str, was_ready: bool) -> bool:
    """A grounded failed restriction must be resolved before handoff."""
    name = proposal.get("field")
    if name not in _KEY_FIELDS:
        return False
    quote = proposal.get("quote")
    if not isinstance(quote, str) or not quote.strip() or quote not in message:
        # A paraphrase may be invalid as evidence but still point to a real user limit.
        if name not in _METRICS:
            return False
        values = (proposal.get("upper"), proposal.get("lower"), proposal.get("value"))
        units = UNIT_FACTORS.get(_expected_unit(name), {})
        return any(value in values and unit in units for value, unit in _numbers(message))
    if name in _METRICS or proposal.get("operation") in ("replace", "remove", "exclude"):
        return True
    authority = proposal.get("authority")
    if authority in (Authority.USER_FIXED, Authority.USER_BOUNDED, Authority.USER_SOFT_BOUND, "USER_EXCLUDED"):
        return True
    if name not in _CHOICES:
        return was_ready
    if name in _MATERIAL_FIELDS and (authority == Authority.AGENT_DECIDED or proposal.get("options")):
        return True
    if proposal.get("context_quote") and proposal.get("text"):
        return True
    return authority is None and bool(proposal.get("text") or proposal.get("options")
                                      or proposal.get("value") is not None)


def _failed_change(targets: tuple[EditRef, ...], quote: str) -> Clarification:
    names = []
    for target in targets:
        name = _LABELS.get(target.field, target.field)
        if target.scope == "absolute":
            name += "的绝对安装边界"
        if target.case:
            name = f"{target.case}工况的{name}"
        names.append(name)
    unit = _expected_unit(targets[0].field) if len(targets) == 1 else None
    if unit:
        names[0] += f"（{unit}）"
    if all(target.field in _MATERIAL_FIELDS for target in targets):
        return Clarification(question=f"请确认{'、'.join(names)}允许使用哪些牌号或材料类别。"
                             "如有不同限制，请按部件分别说明。", quote=quote, targets=targets)
    return Clarification(question=f"请重述尚未生效的{'、'.join(names)}修改，或明确保留原要求。",
                         quote=quote, targets=targets, unit=unit)


class RequirementAgent:
    """One in-process conversation. Model proposals never mutate the brief directly."""

    def __init__(self, model, *, mode: Literal["collaborative", "autonomous"] = "collaborative"):
        if mode not in ("collaborative", "autonomous"):
            raise ValueError("Unknown requirement interaction mode")
        self.model = model.bind(response_format={"type": "json_object"}, max_tokens=3000)
        self.mode = mode
        self.brief = RequirementBrief()
        self._history = []
        self._conflict = ()
        self._clarification = None
        self._questions: tuple[RequirementQuestion, ...] = ()
        self._turn = 0

    def status(self) -> tuple[str, ...]:
        blockers = _blockers(self.brief, self._conflict)
        return (*blockers, self._clarification.question) if self._clarification else blockers

    def record_external_question(self, question: RequirementQuestion) -> None:
        """Record a question displayed to the user without recording an approval."""
        self._questions = (question,)
        self._history = [*self._history[-7:], {"role": "assistant", "content": question.text}]

    def _draft(self, messages, usage) -> TurnDraft:
        response = self.model.invoke(messages)
        for key in ("input_tokens", "output_tokens", "total_tokens"):
            usage[key] = usage.get(key, 0) + int((response.usage_metadata or {}).get(key, 0))
        return TurnDraft.model_validate_json(response.content)

    def _repair_materials(self, message: str, brief: RequirementBrief,
                          errors: list[tuple[ProposedEdit, _MaterialFormatError]],
                          usage: dict[str, int]) -> tuple[RequirementBrief, list[str]] | None:
        """Retry one batch of new material facts atomically, outside the dialogue history."""
        expected = {}
        for edit, _ in errors:
            fields = _RINGS if _ring_only(edit) else (edit.field,)
            for field in fields:
                if field in expected or field in brief.design_choices:
                    return None
                expected[field] = edit
        prompt = (
            "修正轴承材料提取。只返回 JSON {\"edits\":[...]}。每个指定字段恰好一项，沿用原 quote 和 authority。"
            "USER_BOUNDED 仅写 options 数组，USER_FIXED 仅写 text。牌号用短名，类别保留原类别，"
            "牌号和钢种连写时只写牌号。按目录理解材料，不得编造、遗漏或扩大选项。"
            "只说类别时用目录里的中文类别，例如轴承钢、常规轴承钢、陶瓷球，不要展开成具体牌号或供应商 ID。"
            "钢制但未限定钢种用轴承钢，明确常规钢种才用常规轴承钢。不能将常规轴承钢改为轴承钢。"
            "仅按指定字段处理，无把握时返回空数组。"
        )
        if not brief.application:
            prompt += "若用户明确写了用途，可另补一条 application，text 和 quote 均为同一原文片段。"
        data = {"message": message, "targets": list(expected), "catalog": material_catalog_hint(),
                "failed": [{"edit": e.model_dump(mode="json", exclude_defaults=True), "reason": str(reason)}
                           for e, reason in errors]}
        try:
            draft = self._draft([{"role": "system", "content": prompt},
                                 {"role": "user", "content": json.dumps(data, ensure_ascii=False)}], usage)
        except (OpenAIError, OSError, ValidationError):
            # A second call must never discard the first call's accepted facts.
            return None
        if draft.model_dump(exclude_defaults=True).keys() - {"edits"}:
            return None
        changed = []
        for raw in draft.edits:
            try:
                edit = ProposedEdit.model_validate(raw)
                if edit.model_dump(exclude_defaults=True).keys() - {"field", "quote", "text", "options", "authority"}:
                    return None
                if edit.field in changed or edit.quote not in message:
                    return None
                if edit.field == "application":
                    if brief.application or edit.text != edit.quote:
                        return None
                else:
                    original = expected.get(edit.field)
                    if not original or edit.quote != original.quote or edit.authority != original.authority:
                        return None
                    before = set().union(*(material_ids(v) for v in original.options or (original.text or "",)))
                    after = set().union(*(material_ids(v) for v in edit.options or (edit.text or "",)))
                    if len(edit.options) < len(original.options) or not before <= after:
                        return None
                    if before and all(map(material_ids, original.options)) and after != before:
                        return None
                source = UserSource(turn=self._turn, message=message, quote=edit.quote)
                brief = _apply(brief, edit, source)
                changed.append(edit.field)
            except ValueError:
                return None
        return (brief, changed) if expected.keys() <= set(changed) else None

    def respond(self, message: str, *, clarification_hint: str | None = None,
                external_question: RequirementQuestion | None = None) -> RequirementTurn:
        if not message.strip():
            raise ValueError("需要非空的用户输入")
        self._turn += 1
        context = {"mode": self.mode, "brief": self.brief.model_dump(mode="json"),
                   "blockers": self.status(), "clarification_hint": clarification_hint,
                   "pending_clarification": self._clarification.model_dump() if self._clarification else None,
                   "last_questions": [q.model_dump() for q in self._questions],
                   "external_question": external_question.model_dump() if external_question else None,
                   "material_catalog": material_catalog_hint(),
                   "fields": (*_DIMS, *_OPERATING, *_INTERNAL, *_CHOICES, *_METRICS,
                              "application", "case_note", "preference")}
        messages = [{"role": "system", "content": _SYSTEM + "\n" + _MODE_PROMPTS[self.mode]
                     + "\n程序状态：" + json.dumps(context, ensure_ascii=False)},
                    *self._history[-8:], {"role": "user", "content": message}]
        usage = {}
        try:
            draft = self._draft(messages, usage)
        except (OpenAIError, OSError, ValidationError) as exc:
            reply = ("模型返回的需求格式无效，请重试。" if isinstance(exc, ValidationError)
                     else "需求模型服务暂时不可用，原有参数已保留，请重试。")
            return RequirementTurn(brief=self.brief, ready_for_design=False, blockers=self.status(),
                                   reply=reply,
                                   usage=usage, error_type=type(exc).__name__,
                                   external_resolution="PENDING" if external_question else None)

        previous = updated = self.brief
        accepted = []
        changed_fields = []
        rejected = []
        repairable = []
        failed: list[EditRef] = []
        conflicting_assertions = set()
        was_ready = not _blockers(previous, ())
        clarification = draft.clarification
        if clarification and clarification.quote not in message:
            clarification = None
        resolution_supported = draft.resolution_quote is not None and draft.resolution_quote in message
        choice_withdrawal = resolution_supported and draft.clarification_withdrawn
        requested_resolutions = set(draft.resolve_conflicts) if resolution_supported else set()
        external_soft = external_question is not None and external_question.permission_range is not None
        external_target = external_question.target if external_soft else None
        withdrawal = bool(external_question and resolution_supported and draft.clarification_withdrawn)
        if external_soft and withdrawal:
            requested_resolutions.clear()

        def reject(proposal, exc, *, rings=False):
            name = proposal.get("field")
            rejected.append(RejectedEdit(field=str(name or "unknown"), reason=str(exc).splitlines()[0]))
            if _requires_confirmation(proposal, message, was_ready):
                case = proposal.get("case")
                target = _ref(name, case if isinstance(case, str) and case.strip() else None,
                              "absolute" if proposal.get("scope") == "absolute" else "active")
                if rings:
                    failed.extend(_ref(field) for field in _RINGS)
                else:
                    failed.append(external_target if external_target and name == external_target.field else target)

        for proposed in draft.edits:
            name = proposed.get("field")
            quote = proposed.get("quote")
            if isinstance(quote, str) and name in (*_METRICS, *_OPERATING, *_INTERNAL, *_DIMS):
                quote = _original_quote(message, quote)
                proposed = proposed | {"quote": quote}
            fixed_reference = (_reference_readings(quote) if name == "reference_temperature"
                               and proposed.get("authority") == Authority.USER_FIXED
                               and proposed.get("operation") != "remove"
                               and isinstance(quote, str) and quote in message else [])
            if fixed_reference:
                name = _FIXED_REFERENCE
                proposed = proposed | {"field": name}
            if (name in ("application", "case_note", "preference", *_CHOICES)
                    and isinstance(proposed.get("value"), str) and "text" not in proposed):
                proposed = proposed | {"text": proposed["value"], "value": None}
            try:
                if fixed_reference:
                    proposed = _fixed_reference_edit(proposed, fixed_reference)
                edit = ProposedEdit.model_validate(proposed)
                if edit.quote not in message:
                    raise ValueError("引用必须来自本轮用户原话")
                if edit.context_quote and not any(edit.context_quote in item["content"] for item in messages[1:-1]):
                    if edit.context_quote not in message or edit.quote not in edit.context_quote:
                        raise ValueError("上下文引用未在实际对话中出现")
                    edit = edit.model_copy(update={"quote": edit.context_quote, "context_quote": None})
                if (edit.field in (*_FIT_CHOICES, "free_clearance_mm", "working_clearance_mm")
                        and _NUMBER.match(unicodedata.normalize("NFKC", edit.quote.lstrip()))
                        and any(_minus_prefix(message[:m.start()]) for m in re.finditer(re.escape(edit.quote), message))):
                    raise ValueError("请引用带正负号的完整配合、游隙或装配温度数值")
                if edit.operation == "remove" and edit.field in self._conflict:
                    raise ValueError("请先明确撤回的是冲突提议还是原有尺寸要求")
                target = _ref(edit.field, edit.case, edit.scope)
                if (self._clarification and target in self._clarification.targets and edit.field in _CHOICES
                        and (edit.authority == Authority.AGENT_DECIDED or edit.operation == "remove")
                        and not choice_withdrawal):
                    raise ValueError("请明确撤回本字段尚未生效的用户选择，再委托设计")
                if withdrawal and external_target and edit.field == external_target.field:
                    raise ValueError("同一软边界不能同时申请修改和撤回")
                question = next((q for q in self._questions if q.target and edit.context_quote
                                 and edit.context_quote in q.text
                                 and _ref(q.target.field, q.target.case, q.target.scope) == target), None)
                if edit.field in _CHOICES and edit.context_quote and question is None:
                    raise ValueError("简短确认需要对应真实的同字段待答问题")
                if question and edit.field in _CHOICES and edit.authority == Authority.AGENT_DECIDED and edit.text:
                    raise ValueError("请区分接受具体选项与继续委托选型")
                scoped = next((q for q in self._questions if q.permission_range is not None and q.target
                               and q.target.field == edit.field), None)
                if scoped and edit.scope != scoped.target.scope:
                    raise ValueError("当前澄清只处理生效软边界")
                if scoped and question is None:
                    if not _numbers(edit.quote):
                        raise ValueError("本轮没有明确的软边界数值")
                    question = scoped
                if edit.authorization == "explicit" and (
                    (edit.context_quote and question is None)
                    or (clarification and (not clarification.targets or target in clarification.targets))
                ):
                    edit = edit.model_copy(update={"authorization": None})
                source = UserSource(turn=self._turn, message=message, quote=edit.quote,
                                    context_quote=edit.context_quote)
            except ValueError as exc:
                reject(proposed, exc)
                continue
            try:
                withdrawing_choice = bool(choice_withdrawal and self._clarification
                                          and target in self._clarification.targets)
                next_brief = _apply(updated, edit, source, question, withdrawal=withdrawing_choice)
                if next_brief != updated:
                    changed_fields.append(edit.field)
                if next_brief != updated or edit.operation == "replace":
                    accepted.append(target)
                updated = next_brief
            except ValueError as exc:
                if (isinstance(exc, _MaterialFormatError) and edit.operation == "set"
                        and edit.authority in (Authority.USER_FIXED, Authority.USER_BOUNDED)
                        and not edit.context_quote and not edit.authorization and not edit.has_number
                        and not external_question and not clarification):
                    repairable.append((edit, exc))
                    continue
                reject(proposed, exc)
                if name in _DIMS and edit.operation == "set":
                    # Diagnose a grounded contradiction without accepting an unauthorized change.
                    comparison = edit.model_copy(update={"operation": "replace", "authorization": "explicit"})
                    try:
                        trial = _apply(updated, comparison, source, question)
                    except ValueError:
                        continue
                    conflicting_assertions.update(_geometry_conflict(trial))
        if repairable:
            repaired = None if rejected else self._repair_materials(message, updated, repairable, usage)
            if repaired is None:
                for edit, exc in repairable:
                    reject(edit.model_dump(), exc, rings=_ring_only(edit))
            else:
                updated, fields = repaired
                changed_fields.extend(fields)
                accepted.extend(_ref(name) for name in fields)
                accepted.extend(_ref(edit.field) for edit, _ in repairable)
                draft = draft.model_copy(update={"reply": "", "questions": ()})
        geometry_conflict = _geometry_conflict(updated)
        conflict = tuple(dim for dim in _DIMS if dim in geometry_conflict or dim in conflicting_assertions)
        if conflict:
            envelope = updated.envelope.copy()
            for dim in conflict:
                envelope = _entry(envelope, dim, previous.envelope.get(dim))
                rejected.append(RejectedEdit(field=dim, reason="外形边界冲突，保留此前的要求"))
            updated = updated.model_copy(update={"envelope": envelope})
            self._conflict = conflict
        elif (any(target.field in self._conflict for target in accepted)
              or requested_resolutions.intersection(self._conflict)):
            self._conflict = ()
        changed = tuple(dict.fromkeys(field for field in changed_fields if field not in conflict))
        if updated != previous:
            self.brief = updated.model_copy(update={"revision": previous.revision + 1})
        else:
            changed = ()
        pending = self._clarification
        if pending and withdrawal and external_soft and not any(t == external_target for t in failed):
            remaining = tuple(t for t in pending.targets if t != external_target)
            if remaining != pending.targets:
                pending = _failed_change(remaining, pending.quote) if remaining else None
        elif pending and (not external_question or external_question.text == pending.question) \
                and resolution_supported and not rejected and (
            draft.clarification_withdrawn or (draft.clarification_resolved and not pending.targets)
        ):
            pending = None
        if pending and pending.targets:
            remaining = tuple(t for t in pending.targets if t not in accepted or t.field in conflict)
            if remaining != pending.targets:
                pending = _failed_change(remaining, pending.quote) if remaining else None
        failed = [t for t in failed if t.field not in conflict]
        if failed:
            targets = tuple(dict.fromkeys([*(pending.targets if pending else ()), *failed]))
            if clarification and (not clarification.targets or set(targets) <= set(clarification.targets)):
                pending = clarification.model_copy(update={"targets": targets})
            else:
                pending = _failed_change(targets, message)
        self._clarification = pending or (clarification if not conflict else None)
        blockers = self.status()
        topic_limit = 1 if self.mode == "autonomous" else 2
        if self._conflict:
            chosen = (RequirementQuestion(text=blockers[0] + "。"),)
        elif self._clarification:
            chosen = (next((q for q in draft.questions if q.text == self._clarification.question),
                           RequirementQuestion(text=self._clarification.question,
                                               target=(self._clarification.targets[0]
                                                       if len(self._clarification.targets) == 1 else None),
                                               unit=self._clarification.unit)),)
        elif not blockers:
            chosen = draft.questions[:topic_limit] if clarification_hint else ()
        else:
            chosen = draft.questions[:min(len(blockers), topic_limit)] or (
                RequirementQuestion(text="还需明确" + "、".join(blockers[:topic_limit]) + "。"),
            )
        self._questions = chosen
        questions = tuple(q.text for q in chosen)
        # A draft may describe a rejected change as accepted. Use only the verified feedback for that turn.
        reply = "；".join(
            f"{_LABELS[item.field]}尚未确认" if item.field in _MATERIAL_FIELDS
            else f"{_LABELS.get(item.field, item.field)}未写入：{item.reason}"
            for item in rejected
        ) if rejected else draft.reply.strip()
        if not blockers and (changed or not reply):
            reply = "\n".join(filter(None, (reply, "需求已具备交给方案设计 Agent 的条件。")))
        transcript_reply = "\n".join(text for text in (reply, *questions) if text)
        self._history = [*self._history[-6:], messages[-1], {"role": "assistant", "content": transcript_reply}]
        external_resolution = None
        if external_question:
            external_resolution = "PENDING"
            if external_soft:
                if external_target in accepted and external_target.field in changed and external_target not in failed:
                    external_resolution = "ACCEPTED"
                elif withdrawal and not any(t == external_target for t in failed):
                    external_resolution = "DECLINED"
            elif withdrawal and not rejected:
                external_resolution = "DECLINED"
            elif resolution_supported and draft.clarification_resolved and not rejected and not blockers:
                external_resolution = "ANSWERED"
        return RequirementTurn(brief=self.brief, ready_for_design=not blockers, blockers=blockers,
                               pending_design_bounds=self.brief.pending_design_bounds(), questions=questions,
                               reply=reply, changed=changed, rejected=tuple(rejected), usage=usage,
                               external_resolution=external_resolution)
