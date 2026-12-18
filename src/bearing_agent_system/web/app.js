"use strict";

const $ = (selector) => document.querySelector(selector);
const array = (value) => Array.isArray(value) ? value : [];
const object = (value) => value && typeof value === "object" && !Array.isArray(value) ? value : {};
const num = (value, digits = 2) => Number.isFinite(value) ? value.toLocaleString("zh-CN", {maximumFractionDigits: digits}) : "—";
const rawName = (value) => typeof value === "string" ? value.replace(/^(material|lubricant):/, "") : "—";
const evaluationGroups = {
  FULLY_VERIFIED_FEASIBLE: "任务模型内通过", CONDITIONALLY_FEASIBLE: "条件可行",
  INFEASIBLE: "约束未达标", CALCULATION_INVALID: "计算异常", OBJECTIVES_UNAVAILABLE: "目标不可用",
};
const supportMetrics = {
  axial_stiffness_n_m: ["轴向刚度 Kxx", "MN/m", 1e-6],
  radial_stiffness_y_n_m: ["Y 向径向刚度 Kyy", "MN/m", 1e-6],
  radial_stiffness_z_n_m: ["Z 向径向刚度 Kzz（载荷方向）", "MN/m", 1e-6],
  axial_relative_displacement_abs_m: ["轴向相对位移 |Δx|", "μm", 1e6],
  radial_relative_displacement_y_abs_m: ["Y 向径向相对位移 |Δy|", "μm", 1e6],
  radial_relative_displacement_z_abs_m: ["Z 向径向相对位移 |Δz|", "μm", 1e6],
};
const supportStatus = {VALID: "有效", NOT_REPORTED: "未报告", NO_SPEED_MATCH: "无匹配转速",
  AMBIGUOUS_SPEED: "转速行不唯一", INVALID_SWEEP: "扫速表无效", INVALID: "数值无效", UNEXPECTED_UNIT: "单位不符"};
const knownMetrics = {
  ...supportMetrics,
  envelope_volume_mm3: ["环形包络体积", "cm³", .001], power_loss_w: ["功耗", "W", 1],
  life_current_lp_basic_h: ["基本寿命 · Current LP", "h", 1], life_gz_basic_h: ["基本寿命 · GZ", "h", 1],
  peak_contact_stress_mpa: ["峰值接触应力", "MPa", 1], working_clearance_m: ["工作游隙", "μm", 1e6],
  peak_local_film_temperature_c: ["局部最高油膜温度", "°C", 1],
  steady_bearing_temperature_c: ["整体稳态温度", "°C", 1],
  inner_groove_wall_mm: ["内圈沟底壁厚", "mm", 1], outer_groove_wall_mm: ["外圈沟底壁厚", "mm", 1],
  inner_groove_wall_ratio: ["内圈壁厚/H", "%", 100], outer_groove_wall_ratio: ["外圈壁厚/H", "%", 100],
};
const actions = {
  BUILD_OR_REVISE_ROUTE: "构建或修订路线", RUN_OR_CONTINUE_SEARCH: "续跑当前问题", DIAGNOSE: "发起诊断",
  ACTIVATE_ALTERNATIVE: "激活备选路线", CLARIFY_REQUIREMENT: "询问用户", FINISH: "结束任务",
};
const statuses = {PASS: "PASS · 通过", FAIL: "FAIL · 未通过", UNVERIFIED: "UNVERIFIED · 未验证",
  UNKNOWN: "未知", NOT_SOLVED: "未求解", REPLANNING_LIMIT: "达到重规划上限",
  SUPERVISOR_ERROR: "总控异常停止", SUPERVISOR_FINISHED: "总控结束", REQUIREMENT_BLOCKED: "需求仍受阻", EVALUATION_LIMIT: "达到评价上限",
  PROPOSAL_LIMIT: "达到提议上限", ACCEPTED: "接受", DECLINED: "拒绝", ANSWERED: "已回答", PENDING: "待回复"};

const modules = ["需求 Agent", "方案设计 Agent", "总控 Agent", "诊断 Agent", "优化引擎"];
let live = null;
let history = null;
let tab = "routes";
let axes = [];
let selected = null;
let pendingPost = false;
let lastNote = "";

function element(tag, label, className) {
  const node = document.createElement(tag);
  if (label !== undefined && label !== null) node.textContent = String(label);
  if (className) node.className = className;
  return node;
}

function panelEmpty(title, hint) {
  const panel = element("div", null, "empty");
  panel.append(element("h3", title), element("p", hint));
  return panel;
}

function dataDisclosure(label, data, key) {
  const detail = element("details");
  if (key) detail.dataset.key = key;
  detail.append(element("summary", label));
  detail.addEventListener("toggle", () => {
    if (detail.open && !detail.querySelector("pre")) detail.append(element("pre", JSON.stringify(data, null, 2)));
  });
  return detail;
}

function facts(pairs) {
  const list = element("dl", null, "facts");
  for (const [term, data] of pairs) list.append(element("dt", term), element("dd", data ?? "—"));
  return list;
}

function metricInfo(name, unit) {
  return knownMetrics[name] || [name || "指标", unit || "", 1];
}

function metricText(name, value, unit) {
  const [, display, scale] = metricInfo(name, unit);
  return Number.isFinite(value) ? `${num(value * scale)} ${display}`.trim() : "—";
}

function table(headers, rows) {
  const wrap = element("div", null, "table-wrap");
  const grid = element("table");
  const head = grid.createTHead().insertRow();
  for (const col of headers) head.append(element("th", col));
  const body = grid.createTBody();
  for (const row of rows) {
    const line = body.insertRow();
    for (const value of row) {
      const cell = line.insertCell();
      if (value instanceof Node) cell.append(value);
      else cell.textContent = value ?? "—";
    }
  }
  wrap.append(grid);
  return wrap;
}

function model() { return history || live || {}; }

function notify(message) {
  lastNote = message;
  renderControls();
}

function renderControls() {
  const isLive = !history && Boolean(live?.live);
  const blocked = !isLive || live.busy || pendingPost;
  const report = live?.report;
  $("#start").disabled = blocked || !report?.ready || Boolean(report.pending || report.terminal);
  $("#settings").disabled = blocked;
  $("#new").disabled = blocked;
  $("#send").disabled = blocked || Boolean(report?.terminal);
  $("#message").disabled = blocked || Boolean(report?.terminal);
  $("#return-live").hidden = !history;
  $("#compose").hidden = !isLive;
  $("#compose-note").textContent = report?.pending ? "回复后由需求 Agent 核验" : "需求就绪后可开始计算";
  const alert = lastNote || (!history && live?.error) || "";
  $("#alert").textContent = alert;
  $("#alert").hidden = !alert;
}

const progressStates = {
  requirement_started: [0, "运行中"], requirement: [0, "完成"],
  design_started: [1, "运行中"], design_completed: [1, "完成"], design_blocked: [1, "异常"],
  supervisor_started: [2, "运行中"], decision: [2, "完成"], invalid_decision: [2, "异常"],
  supervisor_error: [2, "异常"], waiting: [2, "等待"], finished: [2, "完成"],
  diagnosis_started: [3, "运行中"], diagnosis_completed: [3, "完成"],
  search_started: [4, "运行中"], search_completed: [4, "完成"],
};

function renderStatus(state) {
  const values = modules.map(() => history ? "无记录" : "待命");
  for (const event of array(state.events)) {
    const progress = progressStates[event.event];
    if (progress) values[progress[0]] = event.event === "diagnosis_completed" && event.status !== "COMPLETE"
      ? "异常" : progress[1];
    if (event.event === "blocked") {
      const module = {RUN_OR_CONTINUE_SEARCH: 4, BUILD_OR_REVISE_ROUTE: 1, DIAGNOSE: 3}[event.action];
      if (module !== undefined) values[module] = "异常";
    }
  }
  if (state.report?.terminal === "SUPERVISOR_ERROR") values[2] = "异常";
  if (!state.busy) {
    values.forEach((value, index) => { if (value === "运行中") values[index] = "无完成记录"; });
  }
  const tags = modules.map((label, index) => {
    const agent = element("div", null, "agent");
    agent.dataset.state = values[index];
    agent.append(element("span", null, "dot"), element("strong", label), element("span", values[index]));
    return agent;
  });
  $("#agents").replaceChildren(...tags);
  const report = state.report || {};
  const iteration = array(state.events).at(-1)?.iteration ?? report.replanning_iterations;
  const stats = [["当前路线", report.active_route || "—"], ["外层重规划", num(iteration, 0)],
    ["候选评价", num(state.totals?.evaluations, 0)], ["EXE 启动", num(state.totals?.solver_launches, 0)],
    ["缓存命中", num(state.totals?.cache_hits, 0)], ["运行用时", "—"]];
  $("#stats").replaceChildren(...stats.map(([label, value], index) => {
    const stat = element("div", null, "stat");
    const number = element("strong", value);
    if (index === stats.length - 1) number.id = "elapsed";
    stat.append(element("span", label, "muted"), number);
    return stat;
  }));
  $("#task-state").textContent = history ? "历史 · 只读" : report.terminal ? "已结束" : report.pending ? "等待澄清"
    : state.busy ? "运行中" : report.ready ? "需求就绪" : "待提交需求";
  updateClock();
}

function updateClock() {
  const node = $("#elapsed");
  if (!node) return;
  const state = model();
  const seconds = state.elapsed_seconds;
  const current = state.active_since ? Math.max(0, Date.now() / 1000 - state.active_since) : 0;
  node.textContent = Number.isFinite(seconds) ? `${num(seconds + current, 1)} s` : "—";
}

function renderConversation(state) {
  const area = $("#messages");
  const atBottom = area.scrollHeight - area.clientHeight - area.scrollTop < 40;
  const messages = array(state.messages).filter((message) => typeof message?.text === "string");
  area.replaceChildren(...(messages.length ? messages.map((message) => {
    const user = message.role === "user";
    const bubble = element("div", null, `message${user ? " user" : ""}`);
    bubble.append(element("strong", user ? "你" : "需求与澄清"), element("p", message.text));
    return bubble;
  }) : [panelEmpty(history ? "历史文件未保存对话" : "从设计需求开始",
    history ? "可在时间线查看已保存的需求提取和澄清事件。" : "填写用途、安装尺寸、转速、载荷和主要优化偏好。") ]));
  if (atBottom) area.scrollTop = area.scrollHeight;
  const pending = state.report?.pending;
  const blockers = array(state.report?.requirement_blockers);
  const clarification = $("#clarification");
  clarification.hidden = history || (!pending && !blockers.length);
  clarification.replaceChildren(element("strong", pending ? "等待用户答复" : "需求尚未就绪"), element("p", pending));
  for (const reason of blockers) if (reason !== pending) clarification.append(element("p", reason));
  const question = state.report?.pending_question;
  if (pending && question?.permission_range) clarification.append(facts([
    ["授权字段", question.target?.field], ["可申请的边界", `${num(question.permission_range.lower)} – ${num(question.permission_range.upper)} ${question.unit || ""}`],
  ]));
}

function countLine(e) {
  const pairs = [["提议", e.proposals], ["评价", e.evaluations], ["EXE", e.solver_launches], ["缓存", e.cache_hits]];
  return pairs.filter(([, value]) => Number.isFinite(value)).map(([label, value]) => `${label} ${num(value, 0)}`).join(" · ");
}

function fieldSetting(value) {
  if (value && typeof value === "object") {
    return value.options?.length ? value.options.join("、") : `${value.lower}–${value.upper}`;
  }
  return String(value ?? "未记录");
}

function trialSummary(trial) {
  const changes = Object.entries(object(trial.changes)).map(([name, values]) =>
    `${name} ${num(values[0], 5)} → ${num(values[1], 5)}`);
  const comparisons = array(trial.comparisons).filter((item) => item.requested || !supportMetrics[item.metric]).map((item) =>
    `${item.case_id} · ${metricInfo(item.metric)[0]} ${metricText(item.metric, item.before, item.unit)} → ${metricText(item.metric, item.after, item.unit)}`);
  return [trial.purpose, trial.reason || ({EVALUATED: "新增评价", REUSED: "复用结果", REJECTED: "未执行"})[trial.status],
    ...changes, evaluationGroups[trial.qualification] || trial.qualification,
    trial.portfolio_only ? "仅计入候选集合" : "", ...comparisons].filter(Boolean).join("。");
}

function timelineCard(e, report) {
  const route = e.route ? ` · ${e.route}` : "";
  switch (e.event) {
    case "requirement_started": return ["用户 → 需求 Agent", "处理本轮输入", "正在提取需求或核验授权。"];
    case "requirement": return ["需求 Agent → 工作流", "需求处理完成", array(e.blockers).length ?
      e.blockers.join("。") : e.changed?.length ?
      `已提交 ${e.changed.join("、")}。${e.ready ? "可进入方案设计。" : "仍需补充或澄清。"}` :
      (e.ready ? "需求未改变，当前可交接。" : "需求未就绪。")];
    case "design_started": return ["工作流 → 方案设计 Agent", "构建或修订路线", "生成工程问题并执行小规模几何与物理粗筛。"];
    case "design_completed": {
      const change = e.applied_fields?.length ? `字段有变化 ${e.applied_fields.join("、")}` :
        e.requested_fields?.length ? "指定字段未见实际变更" : "";
      const diffs = Object.entries(object(e.field_values)).map(([key, v]) =>
        `${key} ${fieldSetting(v.before)} → ${fieldSetting(v.after)}`);
      const lines = [e.origin ? `诊断 #${e.origin.diagnosis_id} · 建议 ${e.origin.suggestion_index + 1}` : "",
        ...diffs, array(e.routes).join("、"), countLine(e), change, e.recommendation?.lead_route_id ?
        `方案 Agent 推荐 ${e.recommendation.lead_route_id}` : "", e.decline ? `方案 Agent 拒绝采纳反馈，${e.decline.reason || "原因未记录"}` : ""].filter(Boolean);
      return ["方案设计 Agent → 工作流", "路线准备完成", lines.join("。")];
    }
    case "supervisor_started": return ["工作流 → 总控 Agent", "读取当前证据", "根据最近计算、路线与剩余外层额度选择行动。"];
    case "decision": return ["总控 Agent · 模型决策", actions[e.action] || e.action, e.reason || "", "decision"];
    case "search_started": return ["工作流 → 优化引擎", `数值搜索${route}`, "运行当前问题的一个有界阶段。"];
    case "search_completed": return ["优化引擎 → 工作流", `搜索完成${route}`,
      `${e.stage_id || "搜索阶段"} · ${countLine(e)}。${e.improved === true ? "新增非支配目标向量。" :
        e.improved === false ? "本阶段没有更新前沿。" : ""}${Object.keys(object(e.calculation_issues)).length ? "存在计算异常，可展开核对。" : ""}`];
    case "diagnosis_started": return ["工作流 → 诊断 Agent", `分析工程证据${route}`, e.focus || "检查当前问题的物理或搜索瓶颈。"];
    case "diagnosis_completed": {
      const lines = [e.status === "COMPLETE" ? "分析完成" : "诊断未完成", countLine(e),
        ...array(e.trials).map(trialSummary),
        ...array(e.suggestions ?? e.diagnosis?.suggestions).map((s, i) => `建议 ${i + 1} · ${s.direction}`)];
      return ["诊断 Agent → 总控 Agent", `诊断回执${e.diagnosis_id ? " #" + e.diagnosis_id : ""}${route}`,
        lines.join("。")];
    }
    case "route_activated": return ["总控行动 → 工作流", `已切换至 ${e.route}`, e.resumed ? "恢复该路线已有优化状态。" : "该路线尚无优化状态。"];
    case "waiting": return ["总控 Agent → 用户", "暂停等待澄清", e.question, "wait"];
    case "clarification_answer": return ["用户 → 需求 Agent → 总控", "澄清答复已处理",
      `${statuses[e.resolution] || e.resolution || ""} · ${e.engineering_change_applied ? "已应用工程变更" :
        e.requirement_changed ? "需求已变化，当前回执未确认工程变更" : "工程条件未变"}`, "wait"];
    case "regraded": return ["工作流 → 工程评价", "历史候选在新条件下重评", `${countLine(e)} · 未重评 ${num(e.not_regraded, 0)}`];
    case "task_superseded": return ["工作流", "旧任务证据归档", "后续前沿只显示当前任务的评价。"];
    case "finished": return report.terminal === "SUPERVISOR_ERROR" ?
      ["工作流", "总控停止，已保留现有结果", e.reason, "wait"] :
      ["工作流 → 用户", "结束并交付", `${array(report.solutions).length} 个 Pareto 方案。结束依据见最终成果。`];
    case "design_blocked": return ["方案设计 Agent", "方案未通过检查", [
      e.origin ? `诊断 #${e.origin.diagnosis_id} · 建议 ${e.origin.suggestion_index + 1}` : "",
      ...array(e.reasons), ...Object.values(object(e.rejected))
    ].filter(Boolean).join("。") || "原因未记录", "wait"];
    case "blocked": return ["工作流", "行动未执行", e.reason || "请查看记录", "wait"];
    case "supervisor_error": return ["总控 Agent", "总控请求失败", e.reason, "wait"];
    case "invalid_decision": {
      const issues = array(e.issues).map((i) => `${i.field} · ${i.type}`).join("、");
      return ["总控 Agent", "总控输出校验失败", [issues || e.reason,
        e.retrying ? "已请求纠正，本次不计工程轮次" : e.retrying === false ? "已达纠错上限" : "详细原因未记录"
      ].join("。"), "wait"];
    }
    default: return null;
  }
}

function timelineEntries(events) {
  const entries = [];
  const complete = (start, end) => start?.event === "search_started" && end?.event === "search_completed" &&
    start.route === end.route && Boolean(end.problem_ref) && (!start.problem_ref || start.problem_ref === end.problem_ref);
  for (let i = 0; i < events.length;) {
    const start = events[i];
    const first = events[i + 1];
    if (!complete(start, first)) { entries.push({event: start, index: i++}); continue; }
    const index = i;
    const stages = [first];
    i += 2;
    while (i < events.length) {
      const decisionIndex = events[i]?.event === "supervisor_started" ? i + 1 : i;
      const decision = events[decisionIndex];
      const before = events[decisionIndex + 1];
      const after = events[decisionIndex + 2];
      if (decision?.event !== "decision" || decision.action !== "RUN_OR_CONTINUE_SEARCH" ||
          !complete(before, after) || after.route !== first.route || after.problem_ref !== first.problem_ref) break;
      stages.push(after);
      i = decisionIndex + 3;
    }
    entries.push({event: stages.at(-1), index, stages, raw: events.slice(index, i)});
  }
  return entries;
}

function issueLabel(reason) {
  return ({
    REMASS_ARRAY_BOUNDS: "REMASS 数组越界", HG1S_ARRAY_BOUNDS: "HG1S 数组越界",
    PROCESS_TIMEOUT: "求解超时", OUTPUT_INCOMPLETE: "输出文件不完整",
    UNKNOWN_SOLVER_ERROR: "未知求解异常", PROCESS_NONZERO_EXIT: "求解器非零退出",
    OUTPUT_PARSE_FAILED: "输出解析失败", OUTPUT_CORE_INVALID: "核心指标无效",
    PROCESS_START_FAILED: "求解器启动失败"
  })[reason] || reason;
}

function issueSummary(groups) {
  const counts = new Map();
  for (const group of groups) {
    for (const [reason, count] of Object.entries(object(group))) {
      if (Number.isInteger(count) && count > 0) counts.set(reason, (counts.get(reason) || 0) + count);
    }
  }
  return [...counts].map(([reason, count]) => `${issueLabel(reason)} ${count} 次`).join("、");
}

function searchSummary(stages) {
  const first = stages[0];
  const last = stages.at(-1);
  const totals = {};
  for (const key of ["proposals", "evaluations", "solver_launches", "cache_hits"]) {
    if (stages.every((stage) => Number.isFinite(stage[key]))) totals[key] = stages.reduce((sum, stage) => sum + stage[key], 0);
  }
  const messages = [countLine(totals), `${stages.filter((stage) => stage.improved).length} 个阶段新增非支配向量`];
  if (first.revision_origin) {
    const count = first.evaluated_sources ? first.evaluated_sources.INITIAL ?? 0 : null;
    const source = count === null ? "优先域采样数未记录" : count ? `优先域采样评价 ${count} 个` : "没有从新优先域得到评价";
    messages.push(`诊断 #${first.revision_origin.diagnosis_id} 修订后首阶段${source}`);
  }
  if (stages.some((stage) => stage.first_fully_verified)) messages.push("首次获得模型内达标候选");
  const group = last.objective_progress?.FULLY_VERIFIED_FEASIBLE ? "FULLY_VERIFIED_FEASIBLE" : "CONDITIONALLY_FEASIBLE";
  const beginning = array(first.objective_progress?.[group]);
  for (const [index, goal] of array(last.objective_progress?.[group]).entries()) {
    const previous = beginning[index]?.previous;
    const unit = metricInfo(goal.metric)[1];
    if (Number.isFinite(previous) && Number.isFinite(goal.current)) {
      messages.push(`${metricInfo(goal.metric)[0]} ${metricText(goal.metric, previous, unit)} → ${metricText(goal.metric, goal.current, unit)}`);
    } else if (Number.isFinite(goal.current)) messages.push(`${metricInfo(goal.metric)[0]}最优 ${metricText(goal.metric, goal.current, unit)}`);
  }
  const issues = issueSummary(stages.map(s => s.calculation_issues));
  if (issues) messages.push(`异常工况 · ${issues}`);
  return ["优化引擎 → 工作流", `${first.route} · 搜索 ${stages.length} 阶段`, messages.join(" · ")];
}

function renderTimeline(state) {
  const area = $("#timeline");
  const atBottom = area.scrollHeight - area.clientHeight - area.scrollTop < 45;
  const open = new Set([...area.querySelectorAll("details[open]")].map((detail) => detail.dataset.key));
  const items = [];
  const report = state.report || {};
  const events = array(state.events);
  timelineEntries(events).forEach(({event, index, stages, raw}) => {
    if (!event || typeof event !== "object") return;
    const view = stages ? searchSummary(stages) : timelineCard(event, report);
    if (!view) return;
    const [actor, title, text, flavor = ""] = view;
    const item = element("article", null, `timeline-item ${flavor}`);
    const card = element("div", null, `timeline-card ${flavor}`);
    const head = element("div", null, "card-head");
    const when = Number.isFinite(event.at) ? new Date(event.at * 1000).toLocaleTimeString("zh-CN", {hour12: false}) : "";
    head.append(element("span", actor, "actor"), element("small", [Number.isFinite(event.iteration) ?
      `外层 ${event.iteration}` : "", when].filter(Boolean).join(" · ")));
    const key = String(raw?.[0]?.seq ?? event.seq ?? index);
    const detail = dataDisclosure(stages ? "展开阶段与原始决策" : "查看结构化记录", raw || event, key);
    detail.open = open.has(key);
    card.append(head, element("h3", title), element("p", text), detail);
    item.append(card);
    items.push(item);
  });
  $("#event-count").textContent = items.length ? `${items.length} 张卡片 · ${events.length} 条原始事件` : "";
  area.replaceChildren(...(items.length ? items : [panelEmpty("还没有协同事件", "提交需求后，这里将显示实际调用和执行结果。")]));
  if (atBottom) area.scrollTop = area.scrollHeight;
}

function renderRoutes(container, report) {
  const routes = Object.entries(object(report.routes));
  if (!routes.length) {
    container.append(panelEmpty("尚无技术路线", "需求就绪并启动设计后，这里会显示实际通过检查的路线。"));
    return;
  }
  for (const [id, route] of routes) {
    const active = report.active_route === id;
    const cfg = object(route.configuration);
    const card = element("article", null, `route-card${active ? " active" : ""}`);
    const head = element("div", null, "card-head");
    head.append(element("h3", id), element("span", active ? "当前路线" : route.stage ? "已搜索 · 备选" : "合法备选", "tag"));
    card.append(head, facts([["内圈 / 外圈", `${rawName(cfg.inner_ring_material_id)} / ${rawName(cfg.outer_ring_material_id)}`],
      ["滚动体 / 油品", `${rawName(cfg.ball_material_id)} / ${rawName(cfg.lubricant_id)}`],
      ["内圈 / 外圈配合", `${num(cfg.inner_fit_um)} / ${num(cfg.outer_fit_um)} μm`],
      ["粗筛 / 深入搜索", `${num(route.coarse_evaluations ?? route.screening?.evaluations, 0)} / ${num(route.search_evaluations ?? route.stage?.cumulative?.evaluations, 0)}`],
      ["实际评价 / 有效证据", `${num(route.evaluated, 0)} / ${num(route.valid_evaluations, 0)}`],
      ["模型内达标 / 条件可行", `${num(route.qualifications?.FULLY_VERIFIED_FEASIBLE ?? (route.qualifications ? 0 : null), 0)} / ${num(route.qualifications?.CONDITIONALLY_FEASIBLE ?? (route.qualifications ? 0 : null), 0)}`],
      ["模型内前沿 / 条件前沿", `${num(route.pareto?.FULLY_VERIFIED_FEASIBLE?.count, 0)} / ${num(route.pareto?.CONDITIONALLY_FEASIBLE?.count, 0)}`]]));
    const observations = array(route.representatives).flatMap((row) => array(row.objectives))
      .filter((item) => Number.isFinite(item.value));
    const grouped = new Map();
    for (const item of observations) {
      const name = item.objective?.metric;
      const group = grouped.get(name) || [];
      group.push(item);
      grouped.set(name, group);
    }
    for (const [name, group] of grouped) {
      const values = group.map((item) => item.value);
      const low = metricText(name, Math.min(...values), group[0].unit);
      const high = metricText(name, Math.max(...values), group[0].unit);
      card.append(element("p", `代表值 · ${metricInfo(name)[0]} ${low === high ? low : `${low} – ${high}`}`, "muted"));
    }
    const stage = route.stage;
    const issues = issueSummary([route.calculation_issues]);
    if (issues) card.append(element("p", `累计异常工况 · ${issues}`, "muted"));
    if (stage) card.append(element("p", `最近阶段 ${stage.stage_id} · ${countLine(stage)} · ${statuses[stage.stop_reason] || stage.stop_reason || ""}`));
    if (route.low_extreme_gain === true) card.append(element("p", "近三阶段极值改善低于 1%，仍可能增加有价值的折中方案。", "muted"));
    for (const [label, summary] of [["累计", route.constraint_summary], ["最近阶段", stage?.constraint_summary]]) {
      for (const item of Object.values(object(summary))) {
        if (!item.failed && !item.unknown) continue;
        const near = item.nearest_failure;
        const gap = near ? ` · 最接近门槛的违约点 ${metricText(item.metric, near.observed, item.unit)}（${near.case_id}），差 ${metricText(item.metric, near.excess, item.unit)}` : "";
        card.append(element("p", `${label} · ${metricInfo(item.metric)[0]} ${item.operator} ${metricText(item.metric, item.limit, item.unit)} · 已判定 ${item.decided} 个，违约 ${item.failed} 个，未知 ${item.unknown} 个${gap}`, "muted"));
      }
    }
    const data = {constraint_summary: route.constraint_summary, configuration: cfg, reason: route.route_basis, selection: active ? report.route_recommendation : undefined,
      screening: route.screening, stage, failure_examples: route.failure_examples,
      omega_init: route.omega_init, omega_hard: route.omega_hard};
    card.append(dataDisclosure("查看配置、有效设计域和证据", data));
    container.append(card);
  }
}

function candidateMap(row) {
  return new Map(array(row.objectives).filter((item) => item?.objective?.metric && Number.isFinite(item.value))
    .map((item) => [item.objective.metric, item]));
}

function candidateLabel(row) {
  const id = typeof row.candidate_id === "string" ? row.candidate_id.split(":").at(-1).slice(0, 8) : "候选";
  return `${row.route_id || ""} · ${id}`;
}

function checksTable(container, row, report) {
  const constraints = array(report.tasks?.[row.route_id]?.performance_requirements?.constraints);
  const projected = array(row.constraint_details);
  const checks = projected.length ? projected : array(row.cases).flatMap((current) => array(current.checks).map((check) => {
    const spec = constraints.find((entry) => entry.constraint_id === check.constraint_id) || {};
    return {case: current.case_id, constraint: check.constraint_id, state: check.state, observed: check.observed,
      metric: spec.metric, unit: spec.unit, operator: spec.operator, limit: spec.threshold};
  }));
  if (!checks.length) {
    container.append(element("p", Object.keys(object(row.check_states)).length ? "该记录缺少分工况的约束明细。" : "没有记录额外的约束比较。", "muted"));
    return;
  }
  container.append(table(["工况与指标", "计算值", "门槛", "判定"], checks.map((check) => [
    `${check.case || ""} · ${check.metric ? metricInfo(check.metric, check.unit)[0] : check.constraint || ""}`,
    metricText(check.metric, check.observed, check.unit),
    Number.isFinite(check.limit) ? `${check.operator || ""} ${metricText(check.metric, check.limit, check.unit)}` : "—",
    element("span", statuses[check.state] || check.state, check.state === "PASS" ? "pass" : check.state === "FAIL" ? "fail" : "verify"),
  ])));
  const excess = checks.filter((check) => check.state === "FAIL" && Number.isFinite(check.excess));
  for (const check of excess) container.append(element("p", `${metricInfo(check.metric)[0]}超限量 ${metricText(check.metric, check.excess, check.unit)}`, "muted"));
}

function grooveWallPanel(row) {
  const card = element("section", null, "detail-card");
  const cases = array(row.cases);
  function reading(key, unit) {
    const item = cases.find(c => c.metrics?.[key])?.metrics[key];
    if (!item) return "未记录";
    if (item.status !== "VALID" || item.unit !== unit || !Number.isFinite(item.value)) return "未验证";
    return unit === "mm" ? `${num(item.value, 3)} mm` : `${num(item.value * 100, 3)}%`;
  }
  card.append(element("h3", "套圈沟底壁厚"),
    table(["套圈", "径向壁厚", "相对壁厚 t/H"], [
      ["内圈", reading("inner_groove_wall_mm", "mm"), reading("inner_groove_wall_ratio", "1")],
      ["外圈", reading("outer_groove_wall_mm", "mm"), reading("outer_groove_wall_ratio", "1")],
    ]),
    element("p", "H = (D − d) / 2，为轴承径向截面高度。", "muted"),
    element("p", "套圈强度未独立验证。壁厚为正仅说明沟底未穿透套圈。", "verify"));
  return card;
}

function candidateDetails(row, report) {
  const panel = element("div", null, "stack");
  const status = element("section", null, "detail-card");
  status.append(element("h3", candidateLabel(row)), element("p", evaluationGroups[row.qualification] || row.qualification || "资格未记录"),
    element("p", `工程状态 ${statuses[row.engineering_feasibility] || row.engineering_feasibility || "未记录"}`, "muted"));
  const geometry = {d_mm: "内径 d（mm）", D_mm: "外径 D（mm）", B_mm: "宽度 B（mm）", Dw_mm: "球径 Dw（mm）",
    Z: "球数 Z", Dpw_mm: "节圆直径（mm）", fi: "内沟曲率系数", fo: "外沟曲率系数", free_clearance_um: "初始游隙（μm）"};
  if (row.candidate) status.append(facts(Object.entries(geometry).map(([name, label]) => [label, num(row.candidate[name], 5)])));
  panel.append(status, grooveWallPanel(row));
  const constraints = element("section");
  constraints.append(element("h3", "约束校核"));
  checksTable(constraints, row, report);
  panel.append(constraints);
  const task = report.tasks?.[row.route_id];
  for (const current of array(row.cases)) {
    const input = array(task?.operating_cases).find((item) => item.case_id === current.case_id);
    const card = element("section", null, "detail-card");
    card.append(element("h4", `工况 ${current.case_id}`), facts([
      ["内圈 / 外圈转速", input ? `${num(input.inner_speed_rpm)} / ${num(input.outer_speed_rpm)} rpm` : "未保存"],
      ["径向 / 轴向载荷", input ? `${num(input.radial_load_n)} / ${num(input.axial_load_n)} N` : "未保存"],
      ["固体参考温度", input?.temperature_kind === "PRESCRIBED_SOLID" ? `${num(input.temperature_c)} °C · 给定值` : "未保存"],
      ["求解收敛", statuses[current.convergence_status] || current.convergence_status || "未记录"],
      ["输出有效性", current.output_validity || current.state],
    ]));
    const metrics = object(current.metrics);
    const pairs = Object.entries(metrics).filter(([name]) =>
      !name.includes("_groove_wall_") && !supportMetrics[name] && (knownMetrics[name] || name.startsWith("life_")));
    if (pairs.length) card.append(facts(pairs.map(([name, value]) => [metricInfo(name, value.unit)[0],
      Number.isFinite(value.value) ? metricText(name, value.value, value.unit) : statuses[value.status] || value.status])));
    card.append(element("h4", "刚度与套圈相对位移"), facts(Object.entries(supportMetrics).map(([name, [label, unit]]) => {
      const observation = metrics[name];
      return [label, Number.isFinite(observation?.value)
        ? `${metricText(name, observation.value, observation.unit)} · ${supportStatus[observation.status] || observation.status}`
        : `— ${unit} · ${supportStatus[observation?.status] || observation?.status || "未记录"}`];
    })));
    if (current.reason) card.append(element("p", issueLabel(current.reason), "muted"));
    card.append(dataDisclosure("查看原始证据引用", current));
    panel.append(card);
  }
  return panel;
}

function showCandidate(row, report) {
  $("#detail-title").textContent = "候选方案详情";
  $("#detail-body").replaceChildren(candidateDetails(row, report));
  $("#detail-dialog").showModal();
}

function candidateButton(row, report) {
  const button = element("button", candidateLabel(row));
  button.type = "button";
  button.addEventListener("click", () => showCandidate(row, report));
  return button;
}

function svgElement(tag, attrs, label) {
  const node = document.createElementNS("http://www.w3.org/2000/svg", tag);
  for (const [key, val] of Object.entries(attrs)) node.setAttribute(key, String(val));
  if (label !== undefined) node.textContent = label;
  return node;
}

function drawPlot(points, fronts, xInfo, yInfo, container) {
  const svg = svgElement("svg", {viewBox: "0 0 470 295", class: "chart", "aria-label": "候选目标值散点"});
  const bounds = [[Infinity, -Infinity], [Infinity, -Infinity]];
  for (const point of points) [point.x, point.y].forEach((value, axis) => {
    bounds[axis][0] = Math.min(bounds[axis][0], value);
    bounds[axis][1] = Math.max(bounds[axis][1], value);
  });
  bounds.forEach((edge) => {
    const pad = (edge[1] - edge[0]) * .055 || Math.max(Math.abs(edge[0]) * .055, 1e-7);
    edge[0] -= pad;
    edge[1] += pad;
  });
  const px = (value) => 62 + (value - bounds[0][0]) * 387 / (bounds[0][1] - bounds[0][0]);
  const py = (value) => 246 - (value - bounds[1][0]) * 220 / (bounds[1][1] - bounds[1][0]);
  for (let i = 0; i <= 4; i++) {
    const x = 62 + i * 387 / 4;
    const y = 246 - i * 220 / 4;
    svg.append(svgElement("line", {x1: x, x2: x, y1: 26, y2: 246, class: "grid"}),
      svgElement("line", {x1: 62, x2: 449, y1: y, y2: y, class: "grid"}),
      svgElement("text", {x, y: 263, "text-anchor": "middle"}, num(bounds[0][0] + i * (bounds[0][1] - bounds[0][0]) / 4)),
      svgElement("text", {x: 56, y: y + 4, "text-anchor": "end"}, num(bounds[1][0] + i * (bounds[1][1] - bounds[1][0]) / 4)));
  }
  svg.append(svgElement("path", {d: "M62 26V246H449", fill: "none", class: "axis"}),
    svgElement("text", {x: 449, y: 284, "text-anchor": "end"}, `${xInfo[0]} (${xInfo[1]})`),
    svgElement("text", {x: 62, y: 16}, `${yInfo[0]} (${yInfo[1]})`));
  for (const point of [...points.filter((p) => !fronts.has(p.row.candidate_id)), ...points.filter((p) => fronts.has(p.row.candidate_id))]) {
    const id = point.row.candidate_id;
    const front = fronts.has(id);
    const label = `${candidateLabel(point.row)}，${num(point.x)} ${xInfo[1]}，${num(point.y)} ${yInfo[1]}`;
    const circle = svgElement("circle", {cx: px(point.x), cy: py(point.y), r: front ? 5.2 : 3.6, role: "button",
      tabindex: front ? "0" : "-1", "aria-label": label,
      class: `point${front ? " front" : ""}${selected === id ? " selected" : ""}`});
    const pick = () => { selected = id; renderEngineering(model()); };
    circle.append(svgElement("title", {}, label));
    circle.addEventListener("click", pick);
    circle.addEventListener("keydown", (event) => { if (["Enter", " "].includes(event.key)) { event.preventDefault(); pick(); } });
    svg.append(circle);
  }
  container.append(svg);
}

function renderPareto(container, report) {
  const complete = Array.isArray(report.candidate_points);
  const rows = complete ? report.candidate_points : [...array(report.solutions), ...array(report.representative_violations)];
  const fronts = new Set(Object.values(object(report.pareto)).flatMap(array));
  const metrics = new Map();
  for (const row of rows) for (const [key, item] of candidateMap(row)) metrics.set(key, item.unit);
  if (!complete && history) container.append(element("p", "此历史文件没有全量候选记录。图中仅显示文件里已有目标值的方案。", "warning"));
  if (metrics.size < 2) {
    if (!metrics.size) container.append(panelEmpty("暂无有效的目标值", "可在最终成果查看未达标或计算异常的记录。"));
    else singleObjectiveTable(container, rows, report, [...metrics.keys()][0], fronts);
    return;
  }
  const keys = [...metrics.keys()];
  const preferred = ["envelope_volume_mm3", "power_loss_w"].filter((key) => metrics.has(key));
  if (!axes.every((axis) => metrics.has(axis)) || axes.length !== 2) axes = [...new Set([...preferred, ...keys])].slice(0, 2);
  const controls = element("div", null, "plot-controls");
  axes.forEach((selectedAxis, index) => {
    const label = element("label", index === 0 ? "横轴" : "纵轴");
    const select = element("select");
    for (const key of keys) {
      const option = element("option", metricInfo(key, metrics.get(key))[0]);
      option.value = key;
      option.selected = key === selectedAxis;
      select.append(option);
    }
    select.addEventListener("change", () => {
      if (axes[1 - index] === select.value) axes[1 - index] = axes[index];
      axes[index] = select.value;
      renderEngineering(model());
    });
    label.append(select);
    controls.append(label);
  });
  const [xInfo, yInfo] = axes.map((key) => metricInfo(key, metrics.get(key)));
  const points = rows.flatMap((row) => {
    const objectives = candidateMap(row);
    const x = objectives.get(axes[0])?.value * xInfo[2];
    const y = objectives.get(axes[1])?.value * yInfo[2];
    return Number.isFinite(x) && Number.isFinite(y) ? [{row, x, y}] : [];
  });
  container.append(controls);
  if (!points.length) {
    container.append(panelEmpty("两轴暂无共同有效的候选", "可查看其他目标组合。"));
    return;
  }
  drawPlot(points, fronts, xInfo, yInfo, container);
  const legend = element("div", null, "legend muted");
  for (const [label, marked] of [["后端 Pareto", true], ["其他候选", false]]) {
    const item = element("span", null, marked ? "front" : "");
    item.append(element("i", null, "dot"), document.createTextNode(` ${label}`));
    legend.append(item);
  }
  legend.append(element("span", `${points.length} 个有效散点`));
  container.append(legend);
  if (metrics.size > 2) container.append(element("p", "当前为两轴投影，前沿标记沿用后端全部目标的比较结果。", "muted"));
  const point = points.find((item) => item.row.candidate_id === selected);
  if (point) container.append(candidateDetails(point.row, report));
  else container.append(element("p", "点击散点查看几何、工况、约束和求解证据。", "muted"));
}

function singleObjectiveTable(container, rows, report, metric, fronts) {
  const term = array((report.tasks?.[report.active_route] || Object.values(object(report.tasks))[0])?.performance_requirements?.objectives)
    .find((item) => item.metric === metric);
  for (const state of ["FULLY_VERIFIED_FEASIBLE", "CONDITIONALLY_FEASIBLE"]) {
    const measured = rows.filter((row) => row.qualification === state && candidateMap(row).has(metric));
    if (!measured.length) continue;
    const direction = term?.direction || candidateMap(measured[0]).get(metric).objective.direction;
    const sign = direction === "MAX" ? -1 : 1;
    const ranked = measured.map((row) => [row, candidateMap(row).get(metric)]);
    if (direction) ranked.sort(([a, x], [b, y]) => sign * (x.value - y.value) || a.candidate_id.localeCompare(b.candidate_id));
    container.append(element("h3", `${evaluationGroups[state]} · ${measured.length} 个有效候选`));
    const render = (entries) => table(["方案", `${metricInfo(metric)[0]} · ${direction === "MAX" ? "最大化" : direction === "MIN" ? "最小化" : "方向未记录"}`, "前沿"],
      entries.map(([row, item]) => [candidateButton(row, report), metricText(metric, item.value, item.unit),
        fronts.has(row.candidate_id) ? "前沿" : "备选"]));
    container.append(render(ranked.slice(0, 8)));
    if (ranked.length > 8) {
      const detail = element("details");
      detail.append(element("summary", `查看其余 ${ranked.length - 8} 个候选`), render(ranked.slice(8)));
      container.append(detail);
    }
  }
  if (!rows.some((row) => ["FULLY_VERIFIED_FEASIBLE", "CONDITIONALLY_FEASIBLE"].includes(row.qualification)
      && candidateMap(row).has(metric))) {
    container.append(panelEmpty("没有可排序的达标或条件可行候选", "可在最终成果查阅真实约束差距。"));
  }
}

function renderFinal(container, report) {
  const solutions = array(report.solutions);
  const failed = array(report.representative_violations);
  const invalid = array(report.calculation_failures);
  if (!report.terminal) container.append(element("p", "任务尚未结束。当前方案为阶段结果。", "muted"));
  if (!report.terminal && !solutions.length && !failed.length && !invalid.length) {
    container.append(panelEmpty("尚无成果", "计算结束后可在这里审查实际方案、未达标候选和模型限制。"));
    return;
  }
  const notice = element("div", null, "warning stack");
  notice.append(element("strong", "模型评价的边界"));
  const task = report.tasks?.[report.active_route] || Object.values(object(report.tasks))[0];
  const caseTemps = array(task?.operating_cases).filter((item) => item.temperature_kind === "PRESCRIBED_SOLID");
  if (caseTemps.length) notice.append(element("p", `给定固体参考温度 ${caseTemps.map((item) =>
    `${item.case_id} ${num(item.temperature_c)} °C`).join(" / ")}。`));
  notice.append(element("p", "整体稳态热平衡未求解。正沟底壁厚仅核对几何，结构强度、实际装配和服役性能仍需验证。"));
  const evidence = Array.isArray(report.candidate_points) ? report.candidate_points : [...solutions, ...failed, ...invalid];
  const convergence = [...new Set(evidence.flatMap((row) => array(row.cases).map((current) => current.convergence_status)).filter(Boolean))];
  notice.append(element("p", `求解收敛 · ${convergence.length ? convergence.map((value) => statuses[value] || value).join(" / ") : "未记录"}`));
  for (const item of array(report.limitations)) notice.append(element("p", item));
  if (caseTemps.length) notice.append(dataDisclosure("查看温度和工况假设的来源", caseTemps));
  container.append(notice);
  if (report.terminal) {
    const finish = element("section", null, "detail-card");
    finish.append(element("h3", statuses[report.terminal] || report.terminal));
    if (report.finish_reason) finish.append(dataDisclosure("查看总控决策理由", report.finish_reason));
    for (const item of array(report.latest_clarification?.blockers)) finish.append(element("p", item, "verify"));
    container.append(finish);
  }
  if (solutions.length) {
    if (solutions.length === 1) container.append(grooveWallPanel(solutions[0]));
    for (const [group, terms] of Object.entries(object(report.objective_extrema))) {
      if (!array(terms).length) continue;
      const card = element("section", null, "detail-card");
      card.append(element("h3", `${evaluationGroups[group]} · 实际目标极值`), facts(terms.map((goal) => [
        `${metricInfo(goal.metric)[0]} · ${goal.direction === "MAX" ? "最大化" : "最小化"}`,
        metricText(goal.metric, goal.value, goal.unit),
      ])));
      container.append(card);
    }
    container.append(element("h3", `Pareto 方案 · ${solutions.length}`));
    const cols = [...new Set(solutions.flatMap((row) => [...candidateMap(row).keys()]))];
    if (cols.length === 1) {
      const points = Array.isArray(report.candidate_points) ? report.candidate_points : solutions;
      const ids = new Set(Object.values(object(report.pareto)).flatMap(array));
      const ranking = element("section");
      singleObjectiveTable(ranking, points, report, cols[0], ids);
      container.append(ranking);
    } else {
    container.append(table(["方案 / 明细", "尺寸 mm", ...cols.map((name) => metricInfo(name)[0]), "模型资格"], solutions.map((row) => {
      const objectives = candidateMap(row);
      const c = row.candidate;
      return [candidateButton(row, report), c ? [c.d_mm, c.D_mm, c.B_mm].map((value) => num(value)).join(" × ") : "—",
        ...cols.map((name) => metricText(name, objectives.get(name)?.value, objectives.get(name)?.unit)),
        evaluationGroups[row.qualification] || row.qualification];
    })));
    }
    container.append(element("p", "点选方案查看各工况的约束门槛、计算值和实际判定。", "muted"));
  } else if (report.terminal) {
    container.append(panelEmpty("未交付满足资格的方案", "有限搜索的结果见下方约束违约与计算异常。"));
  }
  if (failed.length) container.append(element("h3", "代表性未达标候选"));
  for (const row of failed) {
    const card = element("section", null, "detail-card");
    card.append(candidateButton(row, report));
    checksTable(card, row, report);
    container.append(card);
  }
  if (report.calculation_failure_count || invalid.length) {
    container.append(element("h3", `计算异常 · ${report.calculation_failure_count ?? invalid.length}`));
    for (const entry of invalid) container.append(dataDisclosure(`${entry.route || ""} · ${array(entry.cases)
      .map((c) => c.process_exit_code !== null && c.process_exit_code !== undefined ?
        `退出码 ${c.process_exit_code} / ${c.output_validity || ""}` : c.process_status || c.state).join("、")}`, entry));
  }
}

function renderEngineering(state) {
  const container = $("#engineering");
  const scroll = container.scrollTop;
  container.replaceChildren();
  container.setAttribute("aria-labelledby", `tab-${tab}`);
  for (const button of document.querySelectorAll("[data-tab]")) button.setAttribute("aria-selected", String(button.dataset.tab === tab));
  const renderer = {routes: renderRoutes, pareto: renderPareto, final: renderFinal}[tab];
  renderer(container, state.report || {});
  container.scrollTop = scroll;
}

function render() {
  const state = model();
  renderControls();
  renderStatus(state);
  renderConversation(state);
  renderTimeline(state);
  renderEngineering(state);
}

function showBrief() {
  const report = model().report || {};
  const body = $("#detail-body");
  body.replaceChildren();
  $("#detail-title").textContent = "需求与目标";
  if (!report.brief) body.append(panelEmpty("暂无结构化需求", "提交自然语言设计需求后可在这里审查。"));
  else {
    const task = report.tasks?.[report.active_route] || Object.values(object(report.tasks))[0];
    const requirements = task?.performance_requirements;
    if (requirements) {
      body.append(element("h3", "当前生效目标"), table(["指标", "方向", "工况聚合"], array(requirements.objectives).map((item) =>
        [metricInfo(item.metric)[0], item.direction === "MIN" ? "最小化" : "最大化", item.case_aggregation])));
      body.append(element("h3", "约束"), table(["指标", "门槛", "范围"], array(requirements.constraints).map((item) =>
        [metricInfo(item.metric, item.unit)[0], `${item.operator} ${metricText(item.metric, item.threshold, item.unit)}`, item.scope])));
      const taskDetails = dataDisclosure("查看已生效工况、设定依据及参数权限", task);
      body.append(taskDetails);
    }
    const brief = dataDisclosure("查看原始需求与用户权限", report.brief);
    brief.open = !task;
    body.append(brief);
  }
  $("#detail-dialog").showModal();
}

async function submit(action, fields = {}) {
  if (!live || history || pendingPost) return false;
  pendingPost = true;
  notify("");
  try {
    const response = await fetch("/api/action", {method: "POST", headers: {"Content-Type": "application/json"},
      body: JSON.stringify({action, task_id: live.task_id, sequence: live.sequence, ...fields})});
    const result = await response.json();
    if (!response.ok) notify(result.message || "操作未被接受。");
    return response.ok;
  } catch {
    notify("未能连接本地服务。请等待连接恢复，核对任务状态后再提交。");
    return false;
  } finally {
    pendingPost = false;
    renderControls();
  }
}

function importedState(report) {
  const meta = object(report.web);
  const events = Array.isArray(meta.events) ? meta.events : array(report.trace);
  if (!Array.isArray(report.trace) && !Array.isArray(report.solutions)) throw new Error("文件中没有可识别的工作流结果。");
  let totals = meta.totals;
  if (!totals && events.length) {
    const completed = events.filter((e) => ["design_completed", "design_blocked", "search_completed", "diagnosis_completed", "regraded"].includes(e?.event));
    totals = Object.fromEntries(["evaluations", "solver_launches", "cache_hits"].map((key) => [key,
      completed.length && completed.every((e) => Number.isFinite(e[key])) ? completed.reduce((sum, e) => sum + e[key], 0) : null]));
  }
  return {task_id: meta.task_id || "history", report, events, totals, messages: array(meta.messages), elapsed_seconds: meta.elapsed_seconds};
}

for (const button of document.querySelectorAll("[data-tab]")) button.addEventListener("click", () => {
  tab = button.dataset.tab;
  $("#engineering").scrollTop = 0;
  renderEngineering(model());
});
for (const button of document.querySelectorAll("[data-close]")) button.addEventListener("click", () =>
  document.getElementById(button.dataset.close).close());

$("#brief").addEventListener("click", showBrief);
$("#start").addEventListener("click", () => submit("start"));
$("#new").addEventListener("click", async () => { if (await submit("new")) $("#message").value = ""; });
$("#compose").addEventListener("submit", async (event) => {
  event.preventDefault();
  const input = $("#message");
  const message = input.value.trim();
  if (message && await submit("message", {message})) input.value = "";
});
$("#settings").addEventListener("click", () => {
  for (const [key, value] of Object.entries(object(live?.options))) {
    const input = $("#settings-form").elements.namedItem(key);
    if (input) input.value = value;
  }
  $("#settings-dialog").showModal();
});
$("#settings-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const options = Object.fromEntries([...new FormData(event.target)].map(([key, value]) => [key, Number(value)]));
  if (await submit("new", {options})) {
    $("#settings-dialog").close();
    $("#message").value = "";
  }
});
$("#import").addEventListener("click", () => $("#file").click());
$("#file").addEventListener("change", async (event) => {
  const [file] = event.target.files;
  if (!file) return;
  try {
    if (file.size > 50 * 1024 * 1024) throw new Error("文件大于 50 MB，无法在此视图载入。");
    history = importedState(JSON.parse(await file.text()));
    tab = "final";
    selected = null;
    axes = [];
    lastNote = "";
    render();
  } catch (error) {
    notify(`无法载入历史结果。${error instanceof SyntaxError ? "JSON 格式无效。" : error.message}`);
  } finally {
    event.target.value = "";
  }
});
$("#return-live").addEventListener("click", () => {
  history = null;
  tab = "routes";
  axes = [];
  selected = null;
  lastNote = "";
  render();
});

const connection = $("#connection");
const source = new EventSource("/api/events");
source.onopen = () => { connection.textContent = "本地服务已连接"; connection.dataset.live = "true"; };
source.onerror = () => { connection.textContent = "连接恢复中"; connection.dataset.live = "false"; };
source.onmessage = (message) => {
  const update = JSON.parse(message.data);
  if (update.task_id === live?.task_id && update.sequence <= live.sequence) return;
  if (!history && live?.task_id !== update.task_id) { tab = "routes"; axes = []; selected = null; }
  else if (!history && update.report?.terminal && !live?.report?.terminal) tab = "final";
  live = update;
  if (!history) render();
};
setInterval(updateClock, 500);
render();
