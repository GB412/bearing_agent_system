"""Standalone model-assisted demand capture, with a deterministic write boundary."""

import json
import math
import re
import unicodedata
from typing import Literal, get_args

from .design_task import Authority
from .parameter_catalog import UNIT_FACTORS, FieldSpec, _normalize_number
from .requirement_models import (
    ChoiceField,
    Dimension,
    InternalField,
    NumericFact,
    OperatingConditions,
    OperatingField,
    ProposedEdit,
    QuantitativeRequirement,
    RejectedEdit,
    RequirementBrief,
    RequirementMetric,
    RequirementTurn,
    RoutePreference,
    SizeRequirement,
    Statement,
    TurnDraft,
    UserSource,
)

_DIMS = get_args(Dimension)
_OPERATING = get_args(OperatingField)
_INTERNAL = get_args(InternalField)
_CHOICES = get_args(ChoiceField)
_METRICS = get_args(RequirementMetric)
_SPEEDS = ("inner_speed_rpm", "outer_speed_rpm")
_LOADS = ("radial_load_n", "axial_load_n")
_THERMAL = ("ambient_temperature_c", "oil_inlet_temperature_c",
            "bearing_temperature_c", "requested_reference_temperature_c")
_METRIC_UNITS = dict(zip(_METRICS, ("h", "W", "MPa", "degC", "mm", "mm", "N"), strict=True))
_ALIASES = {
    unit: unicodedata.normalize("NFKC", unit) for group in UNIT_FACTORS.values() for unit in group
}
_ALIASES.update({
    "K": "K", "摄氏度": "degC", "度": "degC", "°C": "°C", "转/分钟": "rpm", "转每分钟": "rpm",
    "转/分": "rpm", "转": "rpm", "千牛": "kN", "牛顿": "N", "牛": "N", "瓦": "W",
    "毫米": "mm", "厘米": "cm", "米": "m", "微米": "um", "μm": "um", "小时": "h", "兆帕": "MPa",
})
_TERM = re.compile(
    r"(?<![\d.])(?P<number>[+-]?(?:\d+(?:\.\d+)?|\.\d+)(?:[eE][+-]?\d+)?)"
    r"\s*(?:(?P<unit>" + "|".join(re.escape(u) for u in sorted(_ALIASES, key=len, reverse=True))
    + r")(?![A-Za-z]))?"
)
_ZERO_EVIDENCE = {
    "outer_speed_rpm": re.compile(r"外[圈环]\s*(?:是|为)?\s*(?:固定|不动|不转|没转|静止)"),
    "axial_load_n": re.compile(r"(?:无|没有|不承受|不带)\s*轴向(?:力|载荷)|轴向(?:力|载荷)\s*(?:为零|没有)"),
}
_CN_DIGITS = "零一二三四五六七八九"
_CN_NUMBER = re.compile(r"[零〇一二两三四五六七八九十百千万点]{2,}|"
                        r"[零〇一二两三四五六七八九](?=\s*(?:毫米|厘米|米|微米|度|千牛|牛|转|小时))")
_LABELS = {
    "d_mm": "安装内径", "D_mm": "允许外径", "B_mm": "允许宽度",
    "inner_speed_rpm": "轴承内圈转速", "outer_speed_rpm": "外圈转速或是否固定",
    "radial_load_n": "单轴承径向载荷", "axial_load_n": "单轴承轴向载荷",
}
PROMPT_VERSION = "requirement-v6"
_SYSTEM = """你是深沟球轴承需求分析 Agent。用自然中文理解本轮和上下文，输出一个 JSON 对象。
例如用户「齿轮箱中间轴要固定内径50毫米的轴承，外径最好不超过100毫米，想省电」，输出：
{"edits":[{"field":"application","operation":"set","text":"齿轮箱中间轴"},
{"field":"d_mm","operation":"set","value":50,"unit":"mm","authority":"USER_FIXED"},
{"field":"D_mm","operation":"set","upper":100,"unit":"mm","authority":"USER_SOFT_BOUND"},
{"field":"preference","operation":"set","text":"降低功耗"}],"questions":["内圈转速是多少 rpm？"],"reply":""}
每条编辑务必填写 operation。若下一轮「外径软限现在放到108吧」，已知旧软限 100 mm，
则 edits 为 [{"field":"D_mm","operation":"replace","upper":108,"unit":"mm","authority":"USER_SOFT_BOUND"}]。
同样「之前径向载荷写错，其实是4.5千牛」是 replace，即使原来记的是近似值。
仅提议本轮用户表达的真实需求增量。用 set 新增，replace 对明确更正、重新限定或明确授权，
remove 仅用于明确撤回。咨询、假设、否定、转述、尚未决定不改旧值。「别改」「只问问」时 edits 为空。
用户明确撤回尚未写入的冲突提议时，用 resolve_conflicts 列出该尺寸字段，维持已经保存的范围，
不要 remove 已保存的范围。例如「刚才48的说法作废，还是之前外径」输出
{"edits":[],"resolve_conflicts":["D_mm"],"questions":[],"reply":""}。
已有值以受信需求书为准，历史消息仅用于理解指代。更正可省略字段名，核对最近的问题和受信需求书。
授权精确到用户委托的范围。同一句列举多项后说「都由设计决定」，逐项记录授权。
根据上下文区分材料牌号与油品牌号，温度条件与参考温度建模。用户说专业参数不懂时不追问这些专业参数，
也不替用户写数值。
保持原始数字和单位，例「5千牛」填 value=5,unit="kN"。value 只能是数字，应用等文本用 text。
用 value 表示定值/近似名义值，lower/upper 表示闭区间或单侧限。
严格小于/大于涉及边界是否可取时，不能默改成包含边界的硬约束。确实阻碍下游设计的语义矛盾或
未定硬限，用 clarification={"question":"需要用户定夺的一项","quote":"本轮原话片段"} 暂缓交接。
明确解决已有澄清时用 clarification_resolved=true。普通缺项放 questions；绝不为再次确认摘要而设置 clarification。
定值 USER_FIXED，范围及硬限 USER_BOUNDED，「最好」等允许协商的尺寸边界 USER_SOFT_BOUND，
近似 USER_APPROXIMATE，明确委托 AGENT_DECIDED，无数值且用户不确定可省略 authority。
当「外径最好≤100、安装极限112」，分别写 D_mm 的 active 和 scope=absolute；absolute 只记录
用户直接明确的绝对限。明确放宽软限用 replace，保留 USER_SOFT_BOUND，不连带更新 absolute。
工况 case 省略表示默认工况。用户指明多个工况时用短的场景标签，续写用已有标签。
多个工况中用户明确共有的条件才放在默认组，其余分别记录。
「电机可能一万二千转」没有说明轴承关联时，仅保留在 case_note，追问内圈转速关系，
绝不写 inner_speed_rpm。整轴载荷不等于单轴承载荷，轴径不自动等于内径。
只有用户明确说外圈固定或无轴向力时，可写对应 0，并用 zero_evidence 引用这句用户原话。
环境、进油、轴承工作、用户要求的固体参考条件和位置不明分别记录。若委托后续设参考温度，
使用 reference_temperature 的 AGENT_DECIDED；严禁将环境/进油转成固体温度。
明确表达的硬指标填实际要求的 lower/upper，不加寿命模型、数值目标、聚合规则、材料推荐或人造工况。
希望值、取舍、低功耗、耐高温等自然语言目标写 preference；其中的期望数值保留在 text，
例如「希望两万小时，不是硬限」写 text="期望寿命20000小时（非硬限）"，不要提交 life_h。
用户没有目标就澄清，不默认。
用户指定牌号用原词 text，有明确备选用 USER_BOUNDED 和原词 options。
偏好替换或撤回用 target 指向受信需求书里的旧偏好原文。
材料、油品、内部参数可以委托，委托不带推荐值。「润滑都由你决定」表示润滑方式和油品都委托，
可同时给 lubrication_mode 和 lubricant 的 AGENT_DECIDED。正常安装和外部工况须有依据。
字段见程序提供的清单。先在心里把本轮增量合并到需求书，再针对仍会影响交接的未知项提问。
questions 是字符串数组，最多两个问题，最重要的放在最前。不要重复询问本轮已给出的偏好、范围、近似值
或明确委托。用户问解释时可用 reply 简洁回答。程序负责回执和就绪，不在 reply 声称保存、确认或计算。
两种模式的就绪条件相同。autonomous 模式优先只处理阻塞事项，collaborative 模式也可解释有影响的取舍。
如没有修改，只输出空 edits 与合适的 questions/reply。程序澄清提示只供理解上下文，不作用户证据。"""


def _cn_number(match: re.Match) -> str:
    text = match[0].replace("〇", "零").replace("两", "二")
    integer, _, decimals = text.partition("点")
    if not integer or any(char not in _CN_DIGITS for char in decimals):
        return match[0]
    if all(char in _CN_DIGITS for char in integer):
        result = "".join(str(_CN_DIGITS.index(char)) for char in integer)
    else:
        total = section = digit = 0
        for char in integer:
            if char in _CN_DIGITS:
                digit = _CN_DIGITS.index(char)
            elif char == "万":
                total += (section + digit) * 10_000
                section = digit = 0
            else:
                section += (digit or 1) * {"十": 10, "百": 100, "千": 1000}[char]
                digit = 0
        result = str(total + section + digit)
    return result + ("." + "".join(str(_CN_DIGITS.index(char)) for char in decimals) if decimals else "")


def _terms(message: str) -> list[tuple[float, str | None]]:
    text = _CN_NUMBER.sub(_cn_number, unicodedata.normalize("NFKC", message))
    text = re.sub(r"(?<=\d),(?=\d{3}(?!\d))", "", text)
    return [(float(m["number"]), _ALIASES.get(m["unit"])) for m in _TERM.finditer(text)]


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


def _numeric(edit: ProposedEdit, source: UserSource, previous: NumericFact | None,
             last_questions: tuple[str, ...]) -> NumericFact:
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

    reported = _unit(edit.unit, expected)
    terms = _terms(source.message)
    explicit_units = {unit for _, unit in terms if unit is not None}
    prior_unit = previous.reported_unit if previous else None
    zero_pattern = _ZERO_EVIDENCE.get(edit.field)
    zero_source = edit.zero_evidence or source.message
    authorized_zero = (edit.value == 0 and zero_pattern and zero_source in source.message
                       and zero_pattern.search(zero_source))
    if expected and reported is None:
        raise ValueError("需要明确单位")
    if edit.field == "requested_reference_temperature_c" and not (
        "参考" in source.message and any(word in source.message for word in ("固体", "套圈"))
    ):
        raise ValueError("仅保存用户明确指定的固体参考条件")
    if edit.field == "inner_speed_rpm" and "电机" in source.message and not any(
        word in source.message for word in ("内圈", "内环", "轴承转速", "同轴", "直连")
    ):
        raise ValueError("电机转速缺少内圈对应关系")
    new = {}
    for key in ("value", "lower", "upper"):
        value = getattr(edit, key)
        if value is None:
            continue
        matching = [unit for number, unit in terms if math.isclose(value, number, rel_tol=0, abs_tol=1e-9)]
        spec = FieldSpec("number", expected)
        number = _normalize_number(value, reported, spec)
        equivalent = any(
            unit is not None and (unit in UNIT_FACTORS.get(expected, {}) or expected == "degC" and unit == "K")
            and math.isclose(_normalize_number(raw, unit, spec), number, rel_tol=0, abs_tol=1e-9)
            for raw, unit in terms
        )
        if not matching and not equivalent and not authorized_zero:
            raise ValueError("本轮原文中找不到对应数字")
        if expected and not authorized_zero and not equivalent:
            units = {unit for unit in matching if unit is not None}
            if units:
                supported = any(_ALIASES.get(unit, unit) == reported for unit in units)
            else:
                supported = (reported in explicit_units or reported == prior_unit
                             or any(reported in question for question in last_questions))
            if not supported:
                raise ValueError("本轮或明确的会话上下文未支持该单位")
        if expected is None and any(unit for unit in matching):
            raise ValueError("无量纲参数不使用物理单位")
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


def _replace(previous, candidate, edit: ProposedEdit):
    if previous is not None and candidate is not None:
        if previous.model_dump(exclude={"source"}) == candidate.model_dump(exclude={"source"}):
            return previous
        if edit.operation == "set":
            raise ValueError("已有用户要求，修改需要明确更正或授权")
    if edit.operation == "remove" and previous is None:
        raise ValueError("没有对应的现有要求可撤回")
    return candidate


def _entry(mapping, name, value):
    edited = mapping.copy()
    if value is None:
        edited.pop(name, None)
    else:
        edited[name] = value
    return edited


def _apply(brief: RequirementBrief, edit: ProposedEdit, source: UserSource, last_questions):
    name = edit.field
    case = edit.case or "default"
    removing = edit.operation == "remove"

    def number(previous):
        return _replace(previous, None if removing else _numeric(edit, source, previous, last_questions), edit)

    if edit.scope == "absolute" and name not in _DIMS:
        raise ValueError("绝对装配边界只适用于外形尺寸")
    if name in _DIMS:
        old = brief.envelope.get(name, SizeRequirement())
        key = "absolute" if edit.scope == "absolute" else "requested"
        value = old.model_copy(update={key: number(getattr(old, key))})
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
        value = None
        if not removing:
            if (edit.authority == Authority.USER_FIXED and edit.text
                    and edit.text.casefold() in source.message.casefold()):
                value = RoutePreference(authority=edit.authority, selection=edit.text, source=source)
            elif (edit.authority == Authority.USER_BOUNDED and len(set(edit.options)) > 1
                  and all(option.casefold() in source.message.casefold() for option in edit.options)):
                value = RoutePreference(authority=edit.authority, options=edit.options, source=source)
            elif edit.authority == Authority.AGENT_DECIDED and not edit.options and not edit.has_number:
                value = RoutePreference(authority=edit.authority, source=source)
            else:
                raise ValueError("请保留用户指定的原始选项或只记录明确委托")
        value = _replace(brief.design_choices.get(name), value, edit)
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
                      (fact and (fact.authority == Authority.AGENT_DECIDED and key != "d_mm"
                                 or fact.has_number and fact.authority != Authority.USER_APPROXIMATE)))
        ):
            needed.append(_LABELS[key])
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


class RequirementAgent:
    """One in-process conversation. Model proposals never mutate the brief directly."""

    def __init__(self, model, *, mode: Literal["collaborative", "autonomous"] = "collaborative"):
        if mode not in ("collaborative", "autonomous"):
            raise ValueError("Unknown requirement interaction mode")
        self.model = model.bind(response_format={"type": "json_object"}, max_tokens=3000)
        self.mode = mode
        self.brief = RequirementBrief()
        self._history = []
        self._questions = ()
        self._conflict = ()
        self._clarification = None
        self._turn = 0

    def status(self) -> tuple[str, ...]:
        blockers = _blockers(self.brief, self._conflict)
        return (*blockers, self._clarification.question) if self._clarification else blockers

    def respond(self, message: str, *, clarification_hint: str | None = None) -> RequirementTurn:
        if not message.strip():
            raise ValueError("需要非空的用户输入")
        self._turn += 1
        source = UserSource(turn=self._turn, message=message)
        context = {"mode": self.mode, "brief": self.brief.model_dump(mode="json"),
                   "blockers": self.status(), "clarification_hint": clarification_hint,
                   "pending_clarification": self._clarification.model_dump() if self._clarification else None,
                   "fields": (*_DIMS, *_OPERATING, *_INTERNAL, *_CHOICES, *_METRICS,
                              "application", "case_note", "preference")}
        messages = [{"role": "system", "content": _SYSTEM + "\n程序状态：" + json.dumps(
            context, ensure_ascii=False,
        )}, *self._history[-8:], {"role": "user", "content": message}]
        usage = {}
        try:
            response = self.model.invoke(messages)
            usage = {key: int((response.usage_metadata or {}).get(key, 0))
                     for key in ("input_tokens", "output_tokens", "total_tokens")}
            draft = TurnDraft.model_validate_json(response.content)
        except Exception as exc:
            return RequirementTurn(brief=self.brief, ready_for_design=False, blockers=self.status(),
                                   reply="本轮未能整理出有效的需求更新，请重试。",
                                   usage=usage, error_type=type(exc).__name__)

        previous = updated = self.brief
        accepted = []
        changed_fields = []
        rejected = []
        conflicting_assertions = set()
        requested_resolutions = set(draft.resolve_conflicts)
        for proposed in draft.edits:
            name = proposed.get("field")
            if name in _DIMS and proposed.get("operation") == "resolve_conflicts":
                requested_resolutions.add(name)
                continue
            if (name in ("application", "case_note", "preference", *_CHOICES)
                    and isinstance(proposed.get("value"), str) and "text" not in proposed):
                proposed = proposed | {"text": proposed["value"], "value": None}
            try:
                edit = ProposedEdit.model_validate(proposed)
            except ValueError as exc:
                rejected.append(RejectedEdit(field=str(name or "unknown"), reason=str(exc).splitlines()[0]))
                continue
            try:
                next_brief = _apply(updated, edit, source, self._questions)
                if next_brief != updated:
                    changed_fields.append(edit.field)
                updated = next_brief
                accepted.append(edit)
            except ValueError as exc:
                rejected.append(RejectedEdit(field=str(name or "unknown"), reason=str(exc).splitlines()[0]))
                if name in _DIMS and edit.operation == "set":
                    # Diagnose a grounded contradiction without accepting an unauthorized change.
                    comparison = edit.model_copy(update={"operation": "replace"})
                    try:
                        trial = _apply(updated, comparison, source, self._questions)
                    except ValueError:
                        continue
                    conflicting_assertions.update(_geometry_conflict(trial))
        geometry_conflict = _geometry_conflict(updated)
        conflict = tuple(dim for dim in _DIMS if dim in geometry_conflict or dim in conflicting_assertions)
        if conflict:
            envelope = updated.envelope.copy()
            for dim in conflict:
                envelope = _entry(envelope, dim, previous.envelope.get(dim))
                rejected.append(RejectedEdit(field=dim, reason="外形边界冲突，保留此前的要求"))
            updated = updated.model_copy(update={"envelope": envelope})
            self._conflict = conflict
        elif (any(edit.field in self._conflict for edit in accepted)
              or requested_resolutions.intersection(self._conflict)):
            self._conflict = ()
        changed = tuple(dict.fromkeys(field for field in changed_fields if field not in conflict))
        if updated != previous:
            self.brief = updated.model_copy(update={"revision": previous.revision + 1})
        else:
            changed = ()
        if draft.clarification_resolved and not rejected:
            self._clarification = None
        if not conflict and draft.clarification and draft.clarification.quote in message:
            self._clarification = draft.clarification
        blockers = self.status()
        if self._conflict:
            questions = (blockers[0] + "。",)
        elif self._clarification:
            questions = (self._clarification.question,)
        elif not blockers:
            questions = draft.questions if clarification_hint else ()
        else:
            questions = draft.questions[:len(blockers)] or ("还需明确" + "、".join(blockers[:2]) + "。",)
        self._questions = questions
        reply = draft.reply.strip() if not rejected and not changed else ""
        if not blockers and not reply:
            reply = "需求已具备交给方案设计 Agent 的条件。"
        transcript_reply = "\n".join(text for text in (reply, *questions) if text)
        self._history = [*self._history[-6:], messages[-1], {"role": "assistant", "content": transcript_reply}]
        return RequirementTurn(brief=self.brief, ready_for_design=not blockers, blockers=blockers,
                               questions=questions, reply=reply, changed=changed,
                               rejected=tuple(rejected), usage=usage)
