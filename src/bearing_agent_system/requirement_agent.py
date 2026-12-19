"""Standalone model-assisted demand capture, with a deterministic write boundary."""

import json
import math
import re
import unicodedata
from typing import Literal, get_args

from openai import OpenAIError
from pydantic import ValidationError

from .design_task import Authority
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
PROMPT_VERSION = "requirement-v20"
_SYSTEM = """每项载荷单独引用方向与数值，硬约束保留比较词，材料只引用对应部件的完整选项，避免引用其他部件和油品。
你是深沟球轴承需求分析 Agent。理解自然中文、多轮省略和指代，只输出一个 JSON 对象。
JSON 使用 edits 数组、questions 数组（最多两个，按重要性排序）及 reply 字符串。
对于明确提出优化方向且有对应指标的 preference，在保留用户原话的同时必须加
objective={"metric":"power_loss_w","direction":"MIN"}。仅在用户明确要求优化时填写。
用户明确限定正式优化目标的数量或范围时，其他背景期望保留为定性偏好，不填 objective。
例如背景希望紧凑但明确只优化功耗，则只给功耗设置 objective。明确要求同时优化体积和功耗时分别填写。
支持 power_loss_w、envelope_volume_mm3、bore_diameter_mm、outside_diameter_mm、width_mm、life_h、
peak_contact_stress_mpa、peak_local_film_temperature_c、working_clearance_m。
另外支持刚度目标 axial_stiffness_n_m、radial_stiffness_y_n_m、radial_stiffness_z_n_m，以及位移绝对值目标
axial_relative_displacement_abs_m、radial_relative_displacement_y_abs_m、radial_relative_displacement_z_abs_m。
刚度下限使用同名字段和刚度单位。位移上限使用上述位移字段的 _mm 结尾，引用实际长度单位。当前 X 为轴向，
Y、Z 为两个独立径向方向，Z 为载荷方向。用户明确指沿径向载荷时用 Z；涉及硬要求且径向方向或口径有歧义时澄清。
位移指标只支持套圈相对位移分量的绝对值；有符号或合位移要求、整机转子位移、轴向窜动间隙等需澄清，不能代入。
未给定时不设门槛或目标。
门槛、否定偏好、定性偏好不可标为优化目标。不要选寿命模型、权重或工况聚合。
先检查用户是否给出了设备用途，若有必须写 application，text 为使用场景，quote 为对应原话。
离散选项的原话只放 quote。油浴、喷油或其他供油描述归为 oil 时，
保留含实际供油要求的 quote。材料保留用户指定的牌号或类别；不得把类别缩成一种牌号，或把通用牌号写成用户指定供应商。
区分硬性选项、偏好、咨询、排除和委托。咨询不产生锁定，选型偏好用 preference，明确允许多个选项用
USER_BOUNDED。单部件排除材料用 operation="exclude"、authority="USER_BOUNDED"，在 text 或 options
列出排除项，系统从目录计算剩余集合。不能可靠表达的排除写 clarification 并标实际受限字段，不编造备选。
每一条离散选项（包括 lubrication_mode）都必须填写 authority。明确采用油润滑时必须写
{"field":"lubrication_mode","authority":"USER_FIXED","text":"oil","quote":"油润滑"}。固定 USER_FIXED 只写 text，限定 USER_BOUNDED 只写 options 数组（不写 text），
完全委托 AGENT_DECIDED 两者都不写。排除按上面的 exclude 规则。不要用 text 重述备选列表。
备选示例：{"field":"ball_material","authority":"USER_BOUNDED","options":["轴承钢","氮化硅"],"quote":"球用轴承钢或者氮化硅"}。
材料类别保留原有精度，不得将常规轴承钢扩展为轴承钢。按部件理解材料描述。套圈限制分别写 inner_ring_material、outer_ring_material，不限制 ball_material。
整组委托不覆盖部件限制。materials 仅用于内外圈与球共同的要求。按用户语义拆解材质组合到部件，
比如钢圈配陶瓷球，圈的 options 为 ["轴承钢"]，球的 options 为 ["陶瓷球"]。一个部件多种允许项合为一条。
牌号加描述的复合名称只保留在 quote，选项用牌号短名，去掉后面的钢种描述。例如 M50轴承钢 写 M50。
材料选项使用目录类别或牌号标准短名，保留全部允许项，用户未指定供应商时不写目录后缀。
未知牌号不得替换，保留原话并用 clarification 询问。每项证据只引用该部件的完整要求。
对已知字段使用问题对象，例如 {"text":"安装内径是多少毫米？","target":{"field":"d_mm"},"unit":"mm"}。
工况和绝对边界另在 target 写 case 或 scope；只问外圈是否静止也标 field="outer_speed_rpm", unit="rpm"。
无明确字段的开放问题仍可用字符串。
示例：用户「内径固定50毫米，外径最多90毫米，外圈固定，想省电」，输出
{"edits":[{"field":"d_mm","operation":"set","value":50,"unit":"mm","authority":"USER_FIXED","quote":"内径固定50毫米"},
{"field":"D_mm","operation":"set","upper":90,"unit":"mm","authority":"USER_BOUNDED","quote":"外径最多90毫米"},
{"field":"outer_speed_rpm","operation":"set","value":0,"implicit_zero":true,"authority":"USER_FIXED","quote":"外圈固定"},
{"field":"preference","operation":"set","text":"降低功耗","objective":{"metric":"power_loss_w","direction":"MIN"},"quote":"想省电"}],"questions":[],"reply":""}。
每条 edit 要有 quote，逐字引用本轮用户表达该事实、变更或授权的最小完整片段，保留否定、假设和限定词。
若本轮是简答、单位沿用、根据前文绑定工况，或确认曾提过的选项，另加 context_quote，逐字引用
近期对话中支持对应关系的片段。如短答缺数值或单位，用上一轮相应参数问题中的原话，
同一字段、工况和上下限层才可承接，不能从无关历史补数值或单位。询问用户确认先前数值时，把该值和单位
写在问题中。上下文只帮助解释本轮用户表态，不能代替其授权。
例：上一轮问「安装内径是多少毫米？」，本轮「50」，则写 quote="50"、context_quote="安装内径是多少毫米？"，
value=50、unit="mm"。本轮明确接受上一轮的数值时，引用那句含数值的对话。
若用户短答接受已展示的具体选项，从同字段待答问题逐字引用完整提议作为 context_quote，quote 只引用用户本轮答复。
接受一个具体提议产生 USER_FIXED；AGENT_DECIDED 仅用于用户保留选型自由且不附任何已选值。
开放式询问和未实际展示的备选方案都不能视为已确认的提议。
新项用 set。明确更正或改授权用 replace，明确撤回已存要求用 remove。假设、比较、否定建议、
尚未决定和暂不修改都不写入，回答咨询放 reply。不要因用户引用了一个数就视为接受。
改变固定安装尺寸或锁定配置、解除既有锁定、撤销或扩大安装硬限、放宽已有区间/软限或可选范围时，
只有用户当轮明确同意具体改动，
才附 authorization="explicit" 和支持该授权的当前原话。数值更正和普通补充照常直接提交。
若听到的是提议、条件性许可或授权对象含糊，保留旧值，用 clarification 提问。只要能确定待澄清参数，
就在 targets 中标出具体字段、工况或边界，例如 [{"field":"D_mm","scope":"absolute"}]；需要补数的
问题同时填写 unit。不要把可追溯引用当作授权。用户本轮解决上一条澄清时，同时提交实际修改和
clarification_resolved=true、resolution_quote=本轮答复原话。若用户明确撤回尚未生效的关键修改，
使用 clarification_withdrawn=true 和 resolution_quote，不能用一般的 clarification_resolved 代替撤回。
明确撤回未写入的冲突要求时，例如「48的说法作废，还是之前外径」，输出
{"edits":[],"resolve_conflicts":["D_mm"],"clarification_resolved":true,"resolution_quote":"48的说法作废","questions":[],"reply":""}。
之前的外径仍在需求书中，无需删除、恢复或重写。解除语义澄清也需要本轮 resolution_quote。
确实影响交接的歧义用 clarification={"question":"需要定夺的一项","quote":"本轮原话片段"}。不可把严格不等式
直接改成可取等号的边界。不要为了再次确认摘要而设置澄清。
应用与偏好用 text。下限必须填 lower、上限必须填 upper，闭区间同时填两项。value 只用于定值或近似名义值。
例如「寿命至少2万小时」填 lower=20000, unit="h", authority="USER_BOUNDED"，禁止填 value；若是希望或
假设寿命，把数字保留在 preference 的 text，不能提交 life_h。普通补充可以填补此前标为未知的空项。
在原话片段保留数值和量纲，数字按常识展开，如「1.2万转」填 12000 rpm，「两万小时」填 20000 h。未知不可猜。
确定值 USER_FIXED、硬范围 USER_BOUNDED、可协商的尺寸 USER_SOFT_BOUND、估计值 USER_APPROXIMATE。
当前尺寸写 active，明确的绝对安装边界另写 scope="absolute"。修改软限不等于授权撤销安装极限。
例如用户明确把外径软限从100放到108，写 operation="replace", upper=108, authority="USER_SOFT_BOUND",
authorization="explicit"。
「绝对上限还是原来」表示沿用已保存条目，不产生编辑。
明确委托的尺寸、材料、润滑或内部参数可写 AGENT_DECIDED，不附推荐数值或方案。
如果用户明确委托包络尺寸且应用允许从头设计，给出委托即可；如果有现成的轴、座或空间约束，
向用户追问实际必需的安装界面，不能凭空补出界限。既有安装边界继续保留。
工况默认组省略 case；多工况以已有标签续写，只有明确共享的条件才放默认组。
铭牌、驱动设备额定或最高转速只说明设备信息。用户说明它与本轴承内圈的实际转速相同或已给出对应关系，
才可写内圈转速；否则保留工况备注并询问关系。整机载荷也不自动当成单只轴承载荷。
明确只有径向载荷时，轴向载荷为零；仅列出了径向载荷值但没有排除轴向力时，轴向载荷仍未知。
当用户明确表达载荷或转速为零但没有直接报数值，必须加 implicit_zero=true 和 value=0。
有一个待确认命题时，问单一是非题，例如「车间确认外圈是固定的吗？」。简答「对」要引用此前的明确
命题。如果两个相反选项都可能而无法确定「对」指哪个，针对该项追问。
环境、进油、轴承工作、用户指定的固体参考条件和位置未明的温度要分开。用户直接给定固体或套圈参考温度时，
只写 requested_reference_temperature_c 和数值单位。reference_temperature 仅用于 AGENT_DECIDED 委托，不能同时写。
环境与油温不可转成固体温度。
用户明确给出轴/内圈配合、座/外圈配合或装配基准温度时，分别用 inner_fit、outer_fit、
assembly_temperature 保存为 text。可用等效标准单位；原话引用必须包含原数值及单位。保留规范代号、正负号和条件。
同一句列出多个独立优化偏好时，分别写 preference 提议，保留原有顺序与取舍。用户在明确备选范围内
让设计自行决定，仍按 USER_BOUNDED 保存全部允许的 options；只有未限定选项的委托才用 AGENT_DECIDED。
寿命、功耗等明确硬要求写实际指标和比较边界，愿望和取舍作为偏好文本。不生成数学目标和代表工况。
替换或撤回旧偏好用 target 指明现有偏好文本。
把本轮增量合到旧需求后，只对阻塞交接的未知项提问。问题只写 questions，不能在 reply 另追加追问。
已具备安装与外部工况、只缺自然语言优化偏好时，直接问用户最看重的改进方向；固体参考温度、材料、油品等
建模或专业细节交给设计。对几何矛盾只说明冲突，不声称新的边界已经生效。
reply 只用于回答用户的问题或解释重要取舍，即使同一轮有 edits 也可回答。没有说明时留空。
写一般工程关系时标明是定性解释，把条件下的结果留给设计校核。把「已记录」「先不写入」「已确认」
等状态回执交给程序，不能声称已得到计算结果。
程序的澄清提示是上下文，没有用户授权效力。"""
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
    """Check explicit contradictions locally, including a bare number quoted without its label."""
    quote = edit.quote
    if quote[0].isdigit() and not re.search(r"(?<![\d.])" + re.escape(quote), source.message):
        raise ValueError("请引用完整数值，不能截取其中部分数字")
    if edit.field not in (*_LOADS, *_METRICS, *_SPEEDS):
        return quote
    clauses = re.split(r"[，、。；;\n]|,(?!\d{3}\b)", source.message)
    matches = [part for part in clauses if quote in part]
    clause = matches[0] if len(matches) == 1 else quote
    if edit.field in _METRICS:
        # A broad quotation can contain several independent limits with opposite signs.
        units = UNIT_FACTORS.get(_expected_unit(edit.field), {})
        applicable = [part for part in re.split(r"[，、。；;\n]|,(?!\d{3}\b)", clause)
                      if any(unit in units for _, unit in _numbers(part))]
        if len(applicable) == 1:
            clause = applicable[0]
        lower = re.search(r"至少|不(?:得|能|应|可)?(?:低于|小于|少于)|下限|>=|≥", clause)
        upper = re.search(r"至多|最多|不(?:得|能|应|可)?(?:高于|大于|超过)|上限|<=|≤", clause)
        if (lower and edit.lower is None) or (upper and edit.upper is None):
            raise ValueError("约束方向与原话不符，请确认该指标的上限或下限")
    if edit.field in _LOADS and not edit.implicit_zero:
        own, other = ("径向", "轴向") if edit.field == "radial_load_n" else ("轴向", "径向")
        if own in quote and other not in quote:
            clause = quote
        parts = re.split(r"[，,、。；;\n]|(?<=\d)(?=径向|轴向)", clause)
        relevant = [p for p in parts if own in p and "纯" + other not in p]
        if other in clause:
            if len(relevant) != 1 or other in relevant[0]:
                raise ValueError("请分别引用径向和轴向载荷及其数值")
            if len(parts) > 1:
                quote = relevant[0]
    if edit.implicit_zero:
        basis = edit.context_quote or quote
        if edit.field in _SPEEDS:
            ring = "内圈" if edit.field == "inner_speed_rpm" else "外圈"
            opposite = "外圈" if ring == "内圈" else "内圈"
            if opposite in basis:
                basis = next((p for p in re.split(r"[，,、。；;\n]", basis) if ring in p and opposite not in p), "")
            valid = re.search(r"固定|静止|不动|不转|不旋转|stationary|fixed", basis, re.I)
            if re.search(r"不(?:是)?固定|未固定|非固定", basis):
                valid = False
        else:
            own, other = ("径向", "轴向") if edit.field == "radial_load_n" else ("轴向", "径向")
            valid = ("纯" + other in basis or "只有" + other in basis
                     or re.search(rf"(?:无|没有|不受|不承受).{{0,5}}{own}|{own}.{{0,6}}(?:为零|没有|为0)", basis))
        if not valid:
            raise ValueError("请确认该工况下的零载荷或固定转速")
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
    if edit.scope == "absolute" and authority != Authority.USER_BOUNDED:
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
        if not edit.implicit_zero and not any(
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

    if edit.scope == "absolute" and (name not in _DIMS or not removing and not edit.has_number):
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
    common = brief.operating.get("default", OperatingConditions()).facts
    cases = {name: cond for name, cond in brief.operating.items() if name != "default" and cond.facts}
    for case, conditions in (cases or {"default": OperatingConditions()}).items():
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
                     + "\n外部软边界问题带 permission_range。只有用户当轮明确给出新边界数值并授权才修改，"
                       "沿用问题的字段和单位，只提议要改的端点，保留 USER_SOFT_BOUND。单独回答新端点数值可用问题上下文确定含义。"
                     + "\n回答 external_question 时，用户明确拒绝、保留现有效条件或撤回这项申请，用 "
                       "clarification_withdrawn=true 并引用本轮 resolution_quote。明确答完一般问题或给出继续、换路线或结束的"
                       "执行指示，用 clarification_resolved=true 及原话。含糊、尚未决定或单纯应答保持两个标志为 false。"
                       "软边界问题的同意必须另有有效数值编辑；不因没有 edits 就视为拒绝。"
                     + "\n程序状态：" + json.dumps(
            context, ensure_ascii=False,
        )}, *self._history[-8:], {"role": "user", "content": message}]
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
