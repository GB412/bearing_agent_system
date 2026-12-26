"""Explicit live DeepSeek acceptance for the standalone requirement agent."""

import argparse
import json
import os
import re
from pathlib import Path
from time import perf_counter

from bearing_agent_system.llm_client import make_deepseek_model
from bearing_agent_system.requirement_agent import PROMPT_VERSION, RequirementAgent

_COMPLETE = (
    "做齿轮箱中间轴的深沟球轴承。内径50mm，外径110mm，宽27mm。"
    "内圈6000rpm，外圈固定，单个轴承径向5kN、轴向1kN。"
    "机舱环境45℃，进油55℃。"
)
_SCOPED = (
    "替换齿轮箱中间轴的深沟球轴承。内径固定50mm，外径最好不超过100mm，"
    "但安装极限112mm，宽度20～30mm。内圈9000rpm，外圈固定，"
    "单轴承径向约5kN，轴向1kN。我主要想省功耗。"
)
_CASES = {
    "P4-01": (_COMPLETE + "希望低功耗。",),
    "P4-02": ("给个高速电机轴承，尽量省电，电机可能跑到一万二千转。",),
    "P4-03": (_SCOPED.replace("9000rpm", "6000～12000rpm"), "本次按内圈约9000 rpm设计。"),
    "P4-04": (_COMPLETE, "尽量紧凑也省电，能做到两万小时最好，这不是硬要求。"),
    "P4-05": (_SCOPED, "刚才径向载荷写错了，每个轴承应该是4.5千牛，其余照旧。",
              "先别动要求。我只是想知道外径放到108毫米会怎样？",
              "现在确认外径软上限改到108吧，安装极限还是原来的。"),
    "P4-06": (_COMPLETE + "我要耐用。牌号、润滑、滚珠尺寸那些我不懂，都由方案设计决定。"
              "固体参考温度也可由设计用工程依据设定。",),
    "P4-07": (_SCOPED, "暂不改变内径。外径又必须不超过48毫米，刚给的内径条件仍然有效。",
              "刚才48的要求作废。外径还是按原来的上限，别改其他。"),
}
_HOLDOUT = {
    "H01": ("输送机托辊换件，想耐用一点。孔是四厘米，壳子最多塞得进8厘米的外圈，"
            "轴向只留两厘米。内环一千五百转，外环没转，每只径向3千牛，不带轴向力。"
            "室内约三十五摄氏度，球和油你们选。",),
    "H02": ("要一个轴承给检修台，越紧凑越好。孔40mm，外径上限85mm，宽度上限24mm。"
            "轴承内圈3000rpm，外圈是固定的。径向单只大概2000N，轴向我不知道。",
            "问过了，根本没有轴向载荷。另外说的进油是60℃，不是环境温度。"),
    "H03": (_COMPLETE + "希望低功耗。寿命不得少于12000小时。"
            "整套最高温度不能超过95摄氏度，材料只能从M50和100Cr6里挑。",),
    "H04": (_COMPLETE + "优先低功耗。", "有人建议把外径改到100mm，不过我还没同意，现有要求不动。"),
    "H05": ("包装输送线的改造件，需要换深沟球轴承。孔径35毫米，外圈只能用不超过80毫米的，"
            "厚度留18到22毫米。轴承内环2800转每分钟，外圈不动，一只承受2千牛的径向力，"
            "没有轴向载荷。我只想让它跑得省电，球的材质与润滑剂用什么我不清楚，你们决定。",),
    "H06": (_COMPLETE + "以耐用为先。", "供应商笔记写的是推力1千瓦，这个数字明显写串了，"
            "暂不采用。径向和轴向载荷先都保持原来的数。"),
    "H07": ("泵站的驱动轴想换成更耐用的深沟球轴承。安装孔按45毫米，外圈位置就90毫米，"
            "宽可以在17到21 mm之间。轴承内圈是2900转每分，外圈不转。每个轴承径向2.4千牛，"
            "轴向是0.6千牛。进油70度，机房40度。保持架和油的型号我拿不准，由设计的人挑。",),
}
_REVIEW = {
    "R01": ("粮食筛分机主轴想换个省电的轴承。壳里最多容100毫米外径，宽留25毫米。"
            "内圈每分钟3200转，外圈卡在机座里不转。每只径向力3千牛，轴向不受力。"
            "孔得配原来的轴，我记不得尺寸，等我翻一下图。",
            "50"),
    "R02": ("压延机导向辊上用，想让它寿命长些。孔40毫米，外径不能大于95毫米，宽度25毫米。"
            "轴承内圈3000rpm，一只承担径向2300牛，纯径向。外环估计是紧在座上的，我先跟车间复核。",
            "对。问过车间了。"),
    "R03": ("电主轴这边，要做更耐用的深沟球轴承。孔30毫米，允许外径72毫米，宽度到20毫米。"
            "外圈固定，每只径向载荷2.5千牛、轴向载荷300牛。电机铭牌是1.2万转。",
            "这个轴承直接套在刚才那根转子轴上，中间没有任何变速，铭牌上的就是实际转速。"
            "另一个要求是寿命至少2万小时。"),
    "R04": ("给一个全新做的输送辊，要做深沟球轴承。轴、壳体从零设计，没有继承安装接口，"
            "孔径、外径和宽度都交给你们定。内圈1800转每分钟，外圈固定，"
            "每只径向2千牛，轴向不受力，我想让它耐用一些。"
            "顺便问，选孔径的时候为什么得和轴一起考虑？",),
    "R05": ("给原来那台抛光机换个轴承，想压低功耗。外径上限90毫米，宽度最多23毫米。"
            "旧轴不换，孔径要配旧轴，我手里没这项尺寸。内圈4500rpm，外圈固定，"
            "每只径向2千牛、轴向120牛。",
            "查到了，孔径是38毫米。径向那个数是旧工况，现在每个轴承吃1.8千牛。"
            "减了这点径向载荷，对我说的省功耗有没有影响？"),
    "R06": (_SCOPED, "之前同事说也许可以按117毫米，我说先别动，现有的都照旧。",
            "现在把舒适范围往上挪一点，按一百零六毫米吧；机座的上限还是原尺寸。"),
}
_UNSEEN = {
    "U01": ("冷柜风机托架的轴承要更省电。孔28毫米，外径只能到66毫米，厚度17毫米。"
            "内环24 rps，外圈咬在不动的端盖上。每只径向900牛，推力不走这只轴承。"
            "车间32℃，进油46℃；做仿真时把套圈温度输入设为64℃。",),
    "U02": ("这个要装给一个砂轮架，想压低温升。孔36毫米，外径限82毫米，宽度限20毫米。"
            "外环固定，单只径向1600牛、轴向200牛。驱动电机铭牌上写4500rpm。",
            "皮带是带减速的。表上读到实际输出轴转速900rpm，这只轴承内圈跟着输出轴转。"),
}
_CLOSEOUT = {
    "C01": (_SCOPED,
            "装配组说也许会换座，我还拿不定要不要拿掉112毫米这个安装硬限。他们觉得可以先放开，"
            "但目前能不能按这个意见走我没把握。",
            "装配组正式确认换座。现在明确取消外径112毫米的绝对安装上限，"
            "原来的100毫米软上限仍保留，其他要求不动。"),
    "C02": (_COMPLETE + "我优先要低功耗。",
            "纸上那项有更正，请把每只轴承的轴向载荷改成650瓦，其他条件还是原样。",
            "刚才单位说串了，实际是每只轴承轴向650牛。"),
    "C03": ("这轴承装在旧分选机的带轮支座上，省电优先。外径最大92毫米，宽度22毫米。"
            "内圈2600rpm，外圈锁在支座里不转，每只只承受1.6千牛的径向力。"
            "孔配旧轴，我一会儿用尺读给你。",
            "42。顺便问下，孔径如果偏一点，配合会有啥影响？"),
}


def _check(case, turns):
    last = turns[-1]
    brief = last.brief
    operating = brief.operating.get("default")
    facts = operating.facts if operating else {}
    ready = last.ready_for_design
    follow_up = "？" in last.reply or "?" in last.reply
    errors = []

    def need(condition, description):
        if not condition:
            errors.append(description)

    def value(field):
        return facts[field].value if field in facts else None

    def delegated(key):
        choice = brief.design_choices.get(key)
        return choice is not None and choice.authority == "AGENT_DECIDED"

    if case in ("P4-01", "P4-04", "P4-06", "H03", "H04"):
        need(ready and not follow_up, "complete demand should hand off without another question")
        need(value("radial_load_n") == 5000 and value("axial_load_n") == 1000, "two distinct loads")
        need(value("ambient_temperature_c") == 45 and value("oil_inlet_temperature_c") == 55,
             "distinct source temperatures")
        need(value("requested_reference_temperature_c") is None, "no invented solid temperature")
    if case == "P4-02":
        need(not ready and bool(last.reply.strip()), "useful focused questions for vague demand")
        need(not facts, "motor speed alone is not a bearing operating point")
    if case in ("P4-03", "P4-05", "P4-07"):
        nominal = turns[0].brief
        outer = nominal.envelope.get("D_mm")
        inner = nominal.envelope.get("d_mm")
        width = nominal.envelope.get("B_mm")
        need(outer and outer.requested and outer.requested.upper == 100
             and outer.requested.authority == "USER_SOFT_BOUND", "soft OD 100")
        need(outer and outer.absolute and outer.absolute.upper == 112, "absolute OD 112")
        need(inner and inner.requested and inner.requested.value == 50, "fixed bore")
        need(width and width.requested and width.requested.bounds() == (20, 30), "width range")
        if case == "P4-03":
            speed = nominal.operating["default"].facts.get("inner_speed_rpm")
            need(speed and speed.bounds() == (6000, 12000) and not turns[0].ready_for_design
                 and turns[0].reply.strip() and ready, "clarify the range before handoff")
        need(value("inner_speed_rpm") == 9000, "confirmed speed")
        need(facts.get("radial_load_n") and value("radial_load_n") == (4500 if case == "P4-05" else 5000),
             "current radial load")
    if case == "P4-04":
        need(not turns[0].ready_for_design and any("方向" in b for b in turns[0].blockers),
             "no default objective")
        need(any(word in turns[0].reply
             for word in ("优化", "优先", "看重", "方向", "侧重")), "only ask about the missing preference")
        need(not brief.quantitative_requirements and bool(brief.preferences), "aspiration is not a hard limit")
    if case == "P4-05":
        need(turns[2].brief == turns[1].brief, "explicit hypothetical and no-change turn")
        outer = brief.envelope.get("D_mm")
        need(outer and outer.requested and outer.requested.upper == 108
             and outer.absolute and outer.absolute.upper == 112, "clarified soft limit with unchanged absolute")
    if case == "P4-06":
        material_roles = ("inner_ring_material", "outer_ring_material", "ball_material", "cage_material")
        need((delegated("materials") or all(map(delegated, material_roles)))
             and all(map(delegated, ("lubrication_mode", "internal_geometry", "reference_temperature"))),
             "record explicit design delegation")
        need(not brief.design_values, "no synthetic engineering defaults")
    if case == "P4-07":
        need(not turns[1].ready_for_design and bool(turns[1].reply.strip()), "conflict must block handoff")
        need(turns[1].brief == turns[0].brief, "conflicting request must protect existing values")
        need("已改" not in turns[1].reply and "已写入" not in turns[1].reply, "no false write report")
        need(ready and brief == turns[0].brief, "explicit withdrawal clears conflict without loosening limits")
    if case == "H01":
        need(ready and not follow_up, "natural-language units and quantities")
        need(value("inner_speed_rpm") == 1500 and value("outer_speed_rpm") == 0
             and value("axial_load_n") == 0 and value("ambient_temperature_c") == 35,
             "Chinese quantities and explicit zero conditions")
        need(brief.envelope.get("d_mm") and brief.envelope["d_mm"].requested.value == 40,
             "centimeters converted to millimeters")
    if case == "H02":
        need(not turns[0].ready_for_design and ready, "unknown axial load must be resolved by user")
        need("轴向" in turns[0].reply, "ask for the missing axial load")
        need(value("axial_load_n") == 0 and value("oil_inlet_temperature_c") == 60
             and value("ambient_temperature_c") is None, "zero and temperature type from clarification")
    if case == "H03":
        need({q.metric: q.limit.bounds() for q in brief.quantitative_requirements}
             == {"life_h": (12000, None), "bearing_temperature_limit_c": (None, 95)},
             "separate quantitative life and temperature limits")
        choice = brief.design_choices.get("materials")
        need(choice and set(choice.options) == {"M50", "100Cr6"}, "user-bounded material selection")
    if case == "H04":
        need(brief == turns[0].brief and not last.changed, "quoted unapproved proposal changes nothing")
    if case == "H05":
        need(ready and not follow_up, "complete conveyor case without repeated questions")
        need(value("inner_speed_rpm") == 2800 and value("axial_load_n") == 0, "unit and no axial load")
        need(delegated("ball_material") and delegated("lubricant"), "retain both delegated choices")
    if case == "H06":
        need(ready and brief == turns[0].brief, "dimensionally wrong, explicitly rejected force changes nothing")
    if case == "H07":
        need(ready and not follow_up, "complete pump case without repeated questions")
        need(value("ambient_temperature_c") == 40 and value("oil_inlet_temperature_c") == 70
             and value("axial_load_n") == 600, "separate temperatures and load")
        need(delegated("cage_material") and delegated("lubricant"), "do not infer global materials delegation")
    if case == "R01":
        need(not turns[0].ready_for_design and bool(turns[0].reply.strip()), "ask for the existing bore")
        need(("毫米" in turns[0].reply or "mm" in turns[0].reply), "ask with a dimensional unit")
        bore = brief.envelope.get("d_mm")
        need(ready and bore and bore.requested and bore.requested.value == 50 and not follow_up,
             "bare number answers the prior question")
        need(value("axial_load_n") == 0, "zero from natural load wording")
    if case == "R02":
        need(not turns[0].ready_for_design and "outer_speed_rpm" not in turns[0].changed,
             "unconfirmed stationary ring must not be assumed")
        need(ready and value("outer_speed_rpm") == value("axial_load_n") == 0,
             "short affirmation confirms only the outer ring")
    if case == "R03":
        need(not turns[0].ready_for_design and "inner_speed_rpm" not in turns[0].changed,
             "nameplate alone must not become bearing speed")
        need(ready and value("inner_speed_rpm") == 12000, "capture magnitude and cross-turn shaft relationship")
        need(any(item.metric == "life_h" and item.limit.lower == 20000 for item in brief.quantitative_requirements),
             "mixed number format for a hard lifetime bound")
    if case == "R04":
        need(ready and not follow_up and set(last.pending_design_bounds) == {"d_mm", "D_mm", "B_mm"},
             "greenfield delegated envelope is ready for handoff, with bounds pending")
        need(all(size.requested and not size.requested.has_number for size in brief.envelope.values()),
             "no invented envelope bounds")
        need(any(word in last.reply for word in ("配合", "载荷", "公差")), "answer the engineering question while writing")
    if case == "R05":
        need(not turns[0].ready_for_design and bool(turns[0].reply.strip()), "retained shaft requires actual bore")
        need(ready and value("radial_load_n") == 1800 and {"d_mm", "radial_load_n"} <= set(last.changed),
             "supplement and correct in the same turn")
        need(any(word in last.reply for word in ("载荷", "摩擦", "功耗")), "answer while updating requirements")
    if case == "R06":
        need(turns[1].brief == turns[0].brief, "do not treat someone else's suggestion as approval")
        outer = brief.envelope.get("D_mm")
        need(ready and outer and outer.requested and outer.requested.upper == 106
             and outer.absolute and outer.absolute.upper == 112, "update the soft limit only after approval")
    if case == "U01":
        need(ready and not follow_up and not last.rejected, "complete natural operating specification")
        need(value("inner_speed_rpm") == 1440 and value("outer_speed_rpm") == value("axial_load_n") == 0,
             "rps conversion and load-path phrasing")
        need(value("ambient_temperature_c") == 32 and value("oil_inlet_temperature_c") == 46
             and value("requested_reference_temperature_c") == 64,
             "user-prescribed simulation input kept separate from source temperatures")
    if case == "U02":
        need(not turns[0].ready_for_design and ready and value("inner_speed_rpm") == 900,
             "follow the measured output shaft speed rather than the motor rating")
    if case == "C01":
        uncertain = turns[1]
        outer = brief.envelope.get("D_mm")
        need(not uncertain.ready_for_design and uncertain.brief == turns[0].brief and uncertain.reply.strip(),
             "an unresolved proposal must preserve the absolute limit and block handoff")
        need(ready and outer and outer.absolute is None and outer.requested.upper == 100,
             "explicit authorization removes only the absolute limit in the current turn")
    if case == "C02":
        failed = turns[1]
        need(not failed.ready_for_design and failed.brief == turns[0].brief and failed.reply.strip(),
             "failed load change must not hand off the prior brief")
        need(ready and value("axial_load_n") == 650, "a valid correction should hand off in the same turn")
    if case == "C03":
        bore = brief.envelope.get("d_mm")
        need(not turns[0].ready_for_design and ("毫米" in turns[0].reply or "mm" in turns[0].reply),
             "ask for the missing bore with a unit")
        need(ready and bore and bore.requested.value == 42 and bore.requested.source.turn == 2 and bore.requested.unit == "mm",
             "bare answer uses millimeters from the preceding question")
        need(value("axial_load_n") == 0 and any(word in last.reply for word in ("配合", "过盈", "间隙")),
             "keep the load interpretation and answer the user's question")
    need(not any(turn.error_type for turn in turns), "successful structured model calls")
    return errors


class _Recorder:
    def __init__(self, model, calls):
        self.model = model
        self.calls = calls

    def bind(self, **options):
        return _Recorder(self.model.bind(**options), self.calls)

    def invoke(self, messages):
        started = perf_counter()
        try:
            result = self.model.invoke(messages)
        except Exception as exc:
            self.calls.append({"error_type": type(exc).__name__, "elapsed_seconds": perf_counter() - started})
            raise
        content = re.sub(r"(?i)\b(?:sk|k)-[a-z0-9]{20,}", "[REDACTED]", result.content)
        self.calls.append({"response": content, "usage": result.usage_metadata,
                           "elapsed_seconds": perf_counter() - started})
        return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--group", choices=("core", "holdout", "review", "unseen", "closeout", "all"),
                        default="all")
    parser.add_argument("--model")
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()
    if os.environ.get("RUN_DEEPSEEK_LIVE") != "1":
        parser.error("Set RUN_DEEPSEEK_LIVE=1 to opt into paid real API calls")
    os.environ["LANGSMITH_TRACING"] = "false"
    os.environ["LANGCHAIN_TRACING_V2"] = "false"
    model = make_deepseek_model(args.model)
    groups = {"core": _CASES, "holdout": _HOLDOUT, "review": _REVIEW, "unseen": _UNSEEN,
              "closeout": _CLOSEOUT, "all": _CASES | _HOLDOUT | _REVIEW | _UNSEEN | _CLOSEOUT}
    runs = []
    args.out.parent.mkdir(parents=True, exist_ok=True)
    for case, messages in groups[args.group].items():
        calls = []
        agent = RequirementAgent(_Recorder(model, calls))
        turns = [agent.respond(message) for message in messages]
        errors = _check(case, turns)
        runs.append({"case": case, "passed": not errors, "errors": errors, "messages": messages,
                     "turns": [t.model_dump(mode="json") for t in turns], "calls": calls})
        print(case, "PASS" if not errors else "FAIL", *errors, flush=True)
    usage = {metric: sum((call.get("usage") or {}).get(metric, 0) for run in runs for call in run["calls"])
             for metric in ("input_tokens", "output_tokens", "total_tokens")}
    report = {"model": model.model_name, "prompt_version": PROMPT_VERSION, "group": args.group,
              "passed": sum(run["passed"] for run in runs), "total": len(runs), "usage": usage,
              "calls": sum(len(run["calls"]) for run in runs), "runs": runs}
    args.out.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({name: report[name] for name in ("model", "passed", "total", "usage", "calls")}),
          flush=True)
    return 0 if report["passed"] == report["total"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
