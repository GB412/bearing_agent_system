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
  BUILD_OR_REVISE_ROUTE: "构建或修订路线", RUN_OR_CONTINUE_SEARCH: "继续优化当前路线", DIAGNOSE: "发起诊断",
  ACTIVATE_ALTERNATIVE: "选择备选路线", CLARIFY_REQUIREMENT: "询问用户", FINISH: "结束任务",
};
const statuses = {PASS: "PASS · 通过", FAIL: "FAIL · 未通过", UNVERIFIED: "UNVERIFIED · 未验证",
  UNKNOWN: "未知", NOT_SOLVED: "未求解", REPLANNING_LIMIT: "达到重规划上限",
  SUPERVISOR_ERROR: "总控异常停止", SUPERVISOR_FINISHED: "总控结束", REQUIREMENT_BLOCKED: "需求仍受阻", EVALUATION_LIMIT: "达到评价上限",
  PROPOSAL_LIMIT: "达到提议上限", ACCEPTED: "接受", DECLINED: "拒绝", ANSWERED: "已回答", PENDING: "待回复"};

const modules = ["需求 Agent", "方案设计 Agent", "总控 Agent", "诊断 Agent", "数值优化模块"];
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
  const waiting = !state.busy && !state.report?.terminal && array(state.report?.requirement_blockers).length > 0;
  if (waiting) values[0] = "待补充";
  const tags = modules.map((label, index) => {
    const agent = element("div", null, "agent");
    agent.dataset.state = values[index];
    agent.append(element("span", null, "dot"), element("strong", label), element("span", values[index]));
    return agent;
  });
  $("#agents").replaceChildren(...tags);
  const report = state.report || {};
  const iteration = array(state.events).at(-1)?.iteration ?? report.replanning_iterations;
  const stats = [["当前路线", report.active_route || "—"], ["总控行动轮次", num(iteration, 0)],
    ["候选评价", num(state.totals?.evaluations, 0)], ["EXE 启动", num(state.totals?.solver_launches, 0)],
    ["缓存命中", num(state.totals?.cache_hits, 0)], ["运行用时", "—"]];
  $("#stats").replaceChildren(...stats.map(([label, value], index) => {
    const stat = element("div", null, "stat");
    const number = element("strong", value);
    if (index === stats.length - 1) number.id = "elapsed";
    stat.append(element("span", label, "muted"), number);
    return stat;
  }));
  $("#task-state").textContent = history ? "历史 · 只读" : report.terminal ? "已结束" : report.pending || waiting ? "等待澄清"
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
  const messages = array(state.messages).filter((message) => typeof message?.text === "string");
  const follow = messages.length !== area.querySelectorAll(".message").length ||
    area.lastElementChild?.querySelector("p")?.textContent !== messages.at(-1)?.text;
  const scroll = area.scrollTop;
  area.replaceChildren(...(messages.length ? messages.map((message) => {
    const user = message.role === "user";
    const bubble = element("div", null, `message${user ? " user" : ""}`);
    bubble.append(element("strong", user ? "你" : "需求与澄清"), element("p", message.text));
    return bubble;
  }) : [panelEmpty(history ? "历史文件未保存对话" : "从设计需求开始",
    history ? "可在时间线查看已保存的需求提取和澄清事件。" : "填写用途、安装尺寸、转速、载荷和主要优化偏好。") ]));
  const pending = state.report?.pending;
  const clarification = $("#clarification");
  clarification.hidden = Boolean(history) || !pending;
  if (pending) clarification.replaceChildren(element("strong", "等待用户答复"), element("p", pending));
  const question = state.report?.pending_question;
  if (pending && question?.permission_range) clarification.append(facts([
    ["授权字段", question.target?.field], ["可申请的边界", `${num(question.permission_range.lower)} – ${num(question.permission_range.upper)} ${question.unit || ""}`],
  ]));
  area.scrollTop = follow ? area.scrollHeight : scroll;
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
    case "requirement_started": return ["需求 Agent", "正在理解需求", "提取设计参数，核对本轮输入。"];
    case "requirement": return ["需求 Agent", e.ready ? "设计需求已就绪" : "需求澄清中",
      e.ready ? "已整理工况、设计权限与性能要求，可以进行方案设计。" : "请在需求对话中确认待补充的信息。",
      "", e.changed?.length ? [`更新 ${e.changed.length} 项`] : []];
    case "design_started": return ["方案设计 Agent", "正在准备路线", "构建设计方案并进行几何与物理粗筛。"];
    case "design_completed": {
      const change = e.applied_fields?.length ? `字段有变化 ${e.applied_fields.join("、")}` :
        e.requested_fields?.length ? "指定字段未见实际变更" : "";
      const diffs = Object.entries(object(e.field_values)).map(([key, v]) =>
        `${key} ${fieldSetting(v.before)} → ${fieldSetting(v.after)}`);
      const lines = [e.origin ? `诊断 #${e.origin.diagnosis_id} · 建议 ${e.origin.suggestion_index + 1}` : "",
        ...diffs, array(e.routes).join("、"), change, e.recommendation?.lead_route_id ?
        `方案 Agent 推荐 ${e.recommendation.lead_route_id}` : "", e.recommendation?.selection_reason,
        e.decline ? `方案 Agent 拒绝采纳反馈，${e.decline.reason || "原因未记录"}` : ""].filter(Boolean);
      const title = {APPLIED:"路线修订已生效", DECLINED:"方案设计未采纳建议", UNCHANGED:"路线未发生有效调整"}[e.status];
      return ["方案设计 Agent", title || (e.target_route ? "路线修订完成" : "技术路线已准备"), lines.join("。"), "", [
        e.routes?.length && `${e.routes.length} 条路线`, Number.isFinite(e.evaluations) && `粗筛评价 ${e.evaluations} 个`]];
    }
    case "supervisor_started": return ["总控 Agent", "正在选择下一步", "结合计算结果与剩余预算判断下一步行动。"];
    case "decision": {
      const retained = Object.values(object(e.retained_diagnoses)).map(id => `诊断 #${id}`).join("、");
      const reason = retained ? `${e.reason}。暂不采纳${retained} 的修订建议。${e.retain_reason}` : e.reason;
      return ["总控 Agent", actions[e.action] || e.action, reason || "决策理由未记录", "decision",
        [e.route_id, e.diagnosis_id && `引用诊断 #${e.diagnosis_id}`]];
    }
    case "search_started": return ["数值优化模块", `正在优化${route}`, "在当前设计范围内生成候选并评价性能。"];
    case "search_completed": return searchSummary([e]);
    case "diagnosis_started": return ["诊断 Agent", `开始诊断${route}`, e.focus || "检查当前问题的物理或搜索瓶颈。"];
    case "diagnosis_completed": {
      const lines = [e.status === "COMPLETE" ? "分析完成" : "诊断未完成",
        ...array(e.trials).map(trialSummary),
        ...array(e.suggestions ?? e.diagnosis?.suggestions).map((s, i) => {
          const action = {REVISE_ROUTE:"修订路线", CONTINUE_SEARCH:"沿用当前范围", NO_ACTION:"无需调整",
            CONSIDER_ALTERNATIVE:"考虑备选路线", REQUEST_INFORMATION:"补充信息"}[s.intent];
          return [`建议 ${i + 1}`, action, s.direction].filter(Boolean).join(" · ");
        })];
      return ["诊断 Agent → 总控 Agent", `诊断回执${e.diagnosis_id ? " #" + e.diagnosis_id : ""}${route}`,
        lines.join("。"), "", [Number.isFinite(e.evaluations) && `试算 ${e.evaluations} 个`]];
    }
    case "route_activated": return ["系统", `已切换至 ${e.route}`, e.resumed ? "从该路线已有的优化进度继续。" : "已切换路线，等待下一步安排。"];
    case "waiting": return ["总控 Agent → 用户", "暂停等待澄清", e.question, "wait"];
    case "clarification_answer": return ["需求 Agent", "用户答复已处理",
      `${statuses[e.resolution] || e.resolution || ""} · ${e.engineering_change_applied ? "已应用工程变更" :
        e.requirement_changed ? "需求已变化，当前回执未确认工程变更" : "工程条件未变"}`, "wait"];
    case "regraded": return ["工程评价模块", "历史候选在新条件下重评", `${countLine(e)} · 未重评 ${num(e.not_regraded, 0)}`];
    case "task_superseded": return ["系统", "旧任务证据已归档", "后续仅展示当前任务的评价结果。"];
    case "finished": return report.terminal === "SUPERVISOR_ERROR" ?
      ["系统", "总控停止，已保留现有结果", e.reason, "wait"] :
      ["系统", "本次设计已结束", "请在最终设计成果中核对候选资格与工程边界。", "", [
        Number.isFinite(report.qualifications?.FULLY_VERIFIED_FEASIBLE) &&
        `模型内通过 ${report.qualifications.FULLY_VERIFIED_FEASIBLE} 个`]];
    case "design_blocked": return ["方案设计 Agent", "方案未通过检查", [
      e.origin ? `诊断 #${e.origin.diagnosis_id} · 建议 ${e.origin.suggestion_index + 1}` : "",
      ...array(e.reasons), ...Object.values(object(e.rejected))
    ].filter(Boolean).join("。") || "原因未记录", "wait"];
    case "blocked": return ["系统", "行动未执行", e.reason || "请查看记录", "wait"];
    case "supervisor_error": return ["总控 Agent", "总控请求失败", e.reason, "wait"];
    case "invalid_decision": {
      const issues = array(e.issues).map((i) => `${i.field} · ${i.type}`).join("、");
      return ["总控 Agent", "总控输出校验失败", [issues || e.reason,
        e.retrying ? "已请求纠正，本次不计工程轮次" : e.retrying === false ? "已达纠错上限" : "详细原因未记录"
      ].join("。"), "wait"];
    }
    case "route_prepared": return ["系统", "路线已准备", e.route];
    case "route_retained": return ["系统", "沿用已有路线", e.route];
    default: return ["系统", "其他任务记录", "详细信息见原始记录。"];
  }
}

function timelineEntries(events) {
  const entries = [];
  const complete = (start, end) => start?.event === "search_started" && end?.event === "search_completed" &&
    start.route === end.route && Boolean(end.problem_ref) && (!start.problem_ref || start.problem_ref === end.problem_ref);
  for (let i = 0; i < events.length;) {
    const start = events[i];
    const pairs = {requirement_started:["requirement"], supervisor_started:["decision","invalid_decision","supervisor_error"],
      design_started:["design_completed","design_blocked"]};
    if (Object.hasOwn(pairs, start?.event)) {
      let end = i + 1;
      if (start.event === "design_started") {
        while (["route_prepared", "route_retained"].includes(events[end]?.event)) end++;
      }
      if (pairs[start.event].includes(events[end]?.event)) {
        entries.push({event: events[end], index:i, raw:events.slice(i, end + 1)});
        i = end + 1;
        continue;
      }
    }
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
  const stats = [Number.isFinite(totals.evaluations) && `评价 ${totals.evaluations} 个候选`];
  if (stages.every(s => s.stage?.qualifications)) {
    const passed = stages.reduce((sum, s) => sum + (s.stage.qualifications.FULLY_VERIFIED_FEASIBLE ?? 0), 0);
    stats.push(`新增模型内通过 ${passed} 个`);
  }
  const messages = [`已完成 ${stages.length} 个优化阶段`];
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
    const qualifier = group === "CONDITIONALLY_FEASIBLE" ? "路线条件可行" : "路线模型内通过";
    if (!Number.isFinite(goal.current)) continue;
    stats.push(`${qualifier} · ${objectiveLabel(goal)}最优 ${metricText(goal.metric, goal.current, unit)}`);
    if (Number.isFinite(previous) && previous !== goal.current) {
      messages.push(`${objectiveLabel(goal)} ${metricText(goal.metric, previous, unit)} → ${metricText(goal.metric, goal.current, unit)}`);
    }
  }
  const issues = issueSummary(stages.map(s => s.calculation_issues));
  if (issues) messages.push(`异常工况 · ${issues}`);
  return ["数值优化模块", `${first.route || "当前路线"} · 深入优化`, messages.join("。"), "search", stats];
}

function contactChart(contacts, field) {
  const stress = field === "stress";
  const unit = stress ? "MPa" : "N";
  const sides = [["inner", "内圈"], ["outer", "外圈"]];
  const balls = array(contacts).filter(c => Number.isInteger(c?.ball));
  const values = balls.flatMap(c => sides.map(([side]) => c[side + "_" + field])).filter(Number.isFinite);
  if (!values.length) return element("p", "逐球数据未记录", "muted");
  const peak = Math.max(...values);
  const scale = peak || 1;
  const step = 366 / balls.length;
  const svg = svgElement("svg", {viewBox:"0 0 426 148", class:"contact-plot", role:"img",
    "aria-label": `按球号比较内外圈${stress ? "接触应力" : "接触载荷"}，峰值 ${num(peak)} ${unit}`});
  for (const ratio of [0, .5, 1]) {
    const y = 117 - 94 * ratio;
    svg.append(svgElement("line", {x1:50, x2:416, y1:y, y2:y, stroke:"var(--line)"}),
      svgElement("text", {x:45, y:y+4, "text-anchor":"end"}, num(scale * ratio, 1)));
  }
  svg.append(svgElement("text", {x:8, y:12}, unit), svgElement("text", {x:8, y:135}, "球号"));
  balls.forEach((ball, i) => {
    const x = 50 + (i+.5) * step;
    if (i % Math.ceil(balls.length / 18) === 0) {
      svg.append(svgElement("text", {x, y:135, "text-anchor":"middle"}, ball.ball));
    }
    sides.forEach(([side, label], j) => {
      const value = ball[side + "_" + field];
      const width = Math.min(15, step * .38);
      const left = x + (j ? .5 : -width-.5);
      if (!Number.isFinite(value)) {
        svg.append(svgElement("text", {x:left + width/2, y:113, "text-anchor":"middle"}, "–"));
        return;
      }
      const h = value / scale * 94;
      const bar = svgElement("rect", {x:left, y:117-h, width, height:h, rx:1.3, class:side});
      bar.append(svgElement("title", {}, `球 ${ball.ball} · ${label} ${num(value)} ${unit}`));
      svg.append(bar);
    });
  });
  return svg;
}

function stagePanel(stages, report, previous) {
  const panel = element("section", null, "stage-view");
  const rows = stages.flatMap(step => {
    const cases = array(step.stage_view?.cases);
    return (cases.length ? cases : [null]).map(c => ({step, c}));
  });
  const controls = element("div", null, "stage-controls");
  const sample = element("select");
  sample.setAttribute("aria-label", "优化阶段与工况");
  rows.forEach(({step,c}, i) => sample.add(new Option(
    [step.stage_id, c && caseLabel(c.case_id)].filter(Boolean).join(" · "), String(i))));
  sample.selectedIndex = rows.findIndex(r => r.step === stages.at(-1));
  const field = element("select");
  field.setAttribute("aria-label", "逐球指标");
  field.add(new Option("接触应力", "stress"));
  field.add(new Option("接触载荷", "load"));
  if (previous) {
    sample.selectedIndex = previous.index;
    field.value = previous.field;
  }
  const body = element("div");
  controls.append(element("strong", "阶段代表点"), sample, field);
  panel.append(controls, body);
  function draw() {
    const {step,c} = rows[sample.selectedIndex];
    const view = step.stage_view;
    body.replaceChildren();
    field.disabled = !array(c?.contacts).length;
    if (!c || c.state !== "EVALUATED") {
      body.append(element("p", c ? "该工况未完成有效计算" : "本阶段没有可展示的有效计算结果", "muted"));
      return;
    }
    const meta = element("div", null, "stage-controls");
    const candidate = array(report.candidate_points).find(p => p.candidate_id === view.candidate_id);
    meta.append(candidate ? candidateButton(candidate, report) : element("small", view.candidate_id),
      element("small", evaluationGroups[view.qualification] || "资格未记录"));
    const keys = ["peak_contact_stress_mpa", "power_loss_w", view.life_metric, "working_clearance_m"].filter(Boolean);
    body.append(meta, indicators(keys.map(k => {
      const metric = c.metrics?.[k];
      return [metricInfo(k)[0], metric?.status === "VALID" ? metricText(k,metric.value,metric.unit) : "未验证"];
    })));
    const legend = element("div", null, "stage-legend");
    legend.append(element("span", "内圈"), element("span", "外圈"), element("small", "RoBAS 逐球计算 · 悬停查看数值"));
    if (!field.disabled) body.append(legend);
    body.append(contactChart(c.contacts, field.value));
  }
  controls.addEventListener("change", () => { panel.dataset.pinned = "true"; draw(); });
  if (previous) panel.dataset.pinned = "true";
  draw();
  return panel;
}

function renderTimeline(state) {
  const area = $("#timeline");
  const atBottom = area.scrollHeight - area.clientHeight - area.scrollTop < 45;
  const open = new Set([...area.querySelectorAll("details[open]")].map((detail) => detail.dataset.key));
  const charts = new Map([...area.querySelectorAll(".stage-view[data-pinned]")].map(panel => {
    const [sample, field] = panel.querySelectorAll("select");
    return [panel.dataset.key, {index:sample.selectedIndex, field:field.value}];
  }));
  const items = [];
  const report = state.report || {};
  const events = array(state.events);
  timelineEntries(events).forEach(({event, index, stages, raw}) => {
    if (!event || typeof event !== "object") return;
    const view = stages ? searchSummary(stages) : timelineCard(event, report);
    if (!view) return;
    const [actor, title, text, flavor = "", stats = []] = view;
    const item = element("article", null, `timeline-item ${flavor}`);
    const card = element("div", null, `timeline-card ${flavor}`);
    const head = element("div", null, "card-head");
    const when = Number.isFinite(event.at) ? new Date(event.at * 1000).toLocaleTimeString("zh-CN", {hour12: false}) : "";
    head.append(element("span", actor, "actor"), element("small", [Number.isFinite(event.iteration) ?
      (event.iteration ? `第 ${event.iteration} 轮` : "初始阶段") : "", when].filter(Boolean).join(" · ")));
    const key = String(raw?.[0]?.seq ?? event.seq ?? index);
    card.append(head, element("h3", title));
    const isDecision = event.event === "decision";
    const summary = isDecision && typeof text === "string" ? text.split(/[；。]/)
      .filter(sentence => (objectiveTerms(report).length > 1 || !/pareto/i.test(sentence)) && sentence.trim())
      .slice(0, 2).join("。") : text;
    card.append(element("p", summary || "已记录判断依据，可展开查看。"));
    const data = element("div", null, "event-data");
    for (const label of stats.filter(Boolean)) data.append(element("span", label));
    if (data.childElementCount) card.append(data);
    const group = stages || (event.event === "search_completed" ? [event] : []);
    if (group.some(step => Object.hasOwn(step, "stage_view"))) {
      const chartKey = state.task_id + ":" + key;
      const panel = stagePanel(group, report, charts.get(chartKey));
      panel.dataset.key = chartKey;
      card.append(panel);
    }
    const technical = dataDisclosure("查看技术详情", raw || event, key + "-tech");
    technical.open = open.has(technical.dataset.key);
    if (stages || isDecision) {
      const detail = element("details");
      detail.dataset.key = key;
      detail.append(element("summary", stages ? "查看各阶段与总控决策" : "查看决策依据"));
      for (const step of raw || [event]) {
        if (step.event === "decision") detail.append(element("p", `总控 Agent · ${actions[step.action] || step.action} · ${step.reason || "未记录"}`));
        if (step.event === "search_completed") detail.append(element("p", `${step.stage_id || "优化阶段"} · ${countLine(step)}`, "stage-line"));
      }
      detail.append(technical);
      detail.open = open.has(key);
      card.append(detail);
    } else card.append(technical);
    item.append(card);
    items.push(item);
  });
  $("#event-count").textContent = items.length ? `${items.length} 张卡片 · ${events.length} 条原始事件` : "";
  area.replaceChildren(...(items.length ? items : [panelEmpty("还没有协同事件", "提交需求后，这里将显示实际调用和执行结果。")]));
  if (atBottom) area.scrollTop = area.scrollHeight;
}

function routeTitle(cfg) {
  const ball = rawName(cfg?.ball_material_id);
  const oil = rawName(cfg?.lubricant_id);
  return [ball !== "—" && `${ball} 滚动体`, oil !== "—" && `${oil} 润滑`].filter(Boolean).join(" · ") || "技术路线";
}

function indicators(pairs) {
  const strip = element("div", null, "indicators");
  for (const [key, value] of pairs) {
    const item = element("div");
    item.append(element("span", key, "muted"), element("strong", value));
    strip.append(item);
  }
  return strip;
}

function renderRoutes(container, report) {
  const routes = Object.entries(object(report.routes));
  const rejected = object(report.latest_revision?.rejected);
  if (Object.keys(rejected).length) {
    container.append(dataDisclosure(`本次未采用的提案 · ${Object.keys(rejected).length} 条及原因`, rejected));
  }
  if (!routes.length) {
    container.append(panelEmpty("尚无技术路线", "需求就绪并启动设计后，这里会显示实际通过检查的路线。"));
    return;
  }
  const batches = routes.map(([, route]) => route.screening?.space_used === "REAPPRAISAL" ? null : route.screening);
  const target = batches[0]?.sample_target;
  const plan = Number.isInteger(target) && batches.every(b => b?.sample_target === target)
    ? ` · 粗筛目标 ${routes.length} × ${target} = ${routes.length * target} 个候选` : "";
  const actual = batches.every(b => Number.isInteger(b?.evaluations))
    ? ` · 实际评价 ${batches.reduce((n, b) => n + b.evaluations, 0)} 个` : "";
  container.append(element("p", `${routes.length} 条技术路线${plan}${actual}`, "muted"));
  routes.sort(([a],[b]) => Number(b === report.active_route) - Number(a === report.active_route));
  for (const [id, route] of routes) {
    const active = report.active_route === id;
    const cfg = object(route.configuration);
    const card = element("article", null, `route-card${active ? " active" : ""}`);
    const head = element("div", null, "card-head");
    head.append(element("h3", routeTitle(cfg)), element("span", active ? "当前路线" : "备选路线", active ? "tag" : "tag dim"));
    const selection = report.route_recommendation?.lead_route_id === id ? report.route_recommendation : null;
    const reason = typeof selection?.selection_reason === "string" ? selection.selection_reason.trim() : "";
    const basis = typeof route.route_basis === "string" ? route.route_basis.replace(/^Model screening hypothesis: /, "").trim() : "";
    const points = array(report.candidate_points).filter(row => row.route_id === id);
    const count = state => route.qualifications ? route.qualifications[state] ?? 0 :
      points.length && points.length === route.evaluated ? points.filter(r => r.qualification === state).length : "未记录";
    card.append(head, element("small", id, "muted"), indicators([
      ["粗筛评价", route.coarse_evaluations ?? route.screening?.evaluations ?? "未记录"],
      ["优化评价", route.search_evaluations ?? route.stage?.cumulative?.evaluations ?? "未记录"],
      ["模型内通过", count("FULLY_VERIFIED_FEASIBLE")], ["条件可行", count("CONDITIONALLY_FEASIBLE")],
    ]), facts([["提出理由（设计假设）", basis || "未记录"],
      ...(reason ? [["粗筛优先理由（方案设计 Agent）", reason]] : []),
      ["内圈 / 外圈", `${rawName(cfg.inner_ring_material_id)} / ${rawName(cfg.outer_ring_material_id)}`],
      ["内圈 / 外圈配合", [cfg.inner_fit_um, cfg.outer_fit_um].map(x => quantity(x, "μm")).join(" / ")],
      ["累计评价 / 有效评价", `${num(route.evaluated, 0)} / ${num(route.valid_evaluations, 0)}`]]));
    const screen = route.screening?.space_used === "REAPPRAISAL" ? null : route.screening;
    const passed = array(screen?.feasible_objectives);
    const stats = passed.length ? passed : array(screen?.conditional_objectives);
    if (screen?.evaluations > 0 && screen.qualifications?.CALCULATION_INVALID === screen.evaluations) {
      card.append(element("p", "粗筛全部计算异常，无法比较性能。", "muted"));
    } else if (stats.length) {
      const tier = passed.length ? "FULLY_VERIFIED_FEASIBLE" : "CONDITIONALLY_FEASIBLE";
      card.append(element("p", `粗筛${passed.length ? "模型内通过" : "条件可行"} ${screen.qualifications?.[tier] ?? "—"} / ${screen.evaluations ?? "—"}`, "muted"),
        table(["粗筛目标", "最优值", "中位数"], stats.map(term => [
          `${objectiveLabel(term)} ${directions[term.direction] || ""}`,
          metricText(term.metric, term.best, term.unit), metricText(term.metric, term.median, term.unit),
        ])));
    }
    if (route.screening?.space_used === "OMEGA_HARD") {
      card.append(element("p", "推荐范围内样本不足，粗筛已在授权范围内补充采样。", "muted"));
    }
    const reps = array(route.representatives);
    const fully = reps.some(row => row.qualification === "FULLY_VERIFIED_FEASIBLE");
    const observations = reps.filter(row => !fully || row.qualification === "FULLY_VERIFIED_FEASIBLE")
      .flatMap((row) => array(row.objectives))
      .filter((item) => Number.isFinite(item.value));
    const grouped = new Map();
    for (const item of observations) {
      const name = objectiveLabel(item.objective);
      const group = grouped.get(name) || [];
      group.push(item);
      grouped.set(name, group);
    }
    for (const [label, group] of grouped) {
      const name = group[0].objective?.metric;
      const values = group.map((item) => item.value);
      const low = metricText(name, Math.min(...values), group[0].unit);
      const high = metricText(name, Math.max(...values), group[0].unit);
      card.append(element("p", `${fully ? "模型内通过" : "已记录"}代表值 · ${label} ${low === high ? low : `${low} – ${high}`}`, "muted"));
    }
    const stage = route.stage;
    const issues = issueSummary([route.calculation_issues]);
    if (issues) card.append(element("p", `累计异常工况 · ${issues}`, "muted"));
    const evidence = element("details");
    evidence.append(element("summary", "查看优化过程与约束差距"));
    if (stage) evidence.append(element("p", `最近阶段 ${stage.stage_id} · ${countLine(stage)} · ${statuses[stage.stop_reason] || stage.stop_reason || ""}`));
    if (route.low_extreme_gain === true) card.append(element("p", "近三阶段目标极值改善低于 1%。", "muted"));
    for (const [label, summary] of [["累计", route.constraint_summary], ["最近阶段", stage?.constraint_summary]]) {
      for (const item of Object.values(object(summary))) {
        if (!item.failed && !item.unknown) continue;
        const near = item.nearest_failure;
        const gap = near ? ` · 最接近门槛的违约点 ${metricText(item.metric, near.observed, item.unit)}（${near.case_id}），差 ${metricText(item.metric, near.excess, item.unit)}` : "";
        evidence.append(element("p", `${label} · ${metricInfo(item.metric)[0]} ${item.operator} ${metricText(item.metric, item.limit, item.unit)} · 已判定 ${item.decided} 个，违约 ${item.failed} 个，未知 ${item.unknown} 个${gap}`, "muted"));
      }
    }
    const data = {constraint_summary: route.constraint_summary, configuration: cfg, reason: route.route_basis, selection: selection || undefined,
      screening: route.screening, stage, failure_examples: route.failure_examples,
      omega_init: route.omega_init, omega_hard: route.omega_hard};
    if (!observations.length) card.append(element("p", "未记录可行代表值", "muted"));
    evidence.append(dataDisclosure("查看技术详情", data));
    card.append(evidence);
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
    `${caseLabel(check.case)} · ${check.metric ? metricInfo(check.metric, check.unit)[0] : check.constraint || ""}`,
    Number.isFinite(check.observed) ? metricText(check.metric, check.observed, check.unit) : "未计算",
    Number.isFinite(check.limit) ? `${check.operator || ""} ${metricText(check.metric, check.limit, check.unit)}` : "—",
    element("span", statuses[check.state] || check.state, check.state === "PASS" ? "pass" : check.state === "FAIL" ? "fail" : "verify"),
  ])));
  const excess = checks.filter((check) => check.state === "FAIL" && Number.isFinite(check.excess));
  for (const check of excess) container.append(element("p", `${metricInfo(check.metric)[0]}超限量 ${metricText(check.metric, check.excess, check.unit)}`, "muted"));
}

function engineeringLabel(row) {
  return {TASK_CONSTRAINTS_VERIFIED:"任务工程约束已验证", FAILED:"工程约束未通过", UNVERIFIED:"工程验证未完成"}[row.engineering_feasibility] || "工程验证状态未记录";
}

function caseLabel(id) {
  return id === "default" ? "默认工况" : id || "工况未记录";
}

function engineeringStatus(row, report) {
  const note = element("div", null, "validation-note");
  note.append(element("strong", engineeringLabel(row)));
  for (const c of array(row.cases)) {
    const play = c.metrics?.working_clearance_m;
    if (c.state === "EVALUATED" && play?.status === "VALID" && play.unit === "m" && Number.isFinite(play.value) && play.value < 0) {
      note.append(element("p", `${caseLabel(c.case_id)} · 工作游隙为负，请结合预紧要求、配合和温差复核。仅凭符号无法判定失效。`, "verify"));
    }
    const heat = c.metrics?.steady_bearing_temperature_c;
    note.append(element("p", `${caseLabel(c.case_id)} · 求解收敛 ${statuses[c.convergence_status] || c.convergence_status || "未记录"} · 整体稳态温度 ${heat?.status === "VALID" && Number.isFinite(heat.value) ? metricText("steady_bearing_temperature_c", heat.value, heat.unit) : "未验证"}`));
  }
  const unknown = Object.entries(object(row.check_states)).filter(([,state]) => state === "UNVERIFIED");
  if (unknown.length) note.append(element("p", "未验证的约束 · " + unknown.map(([id]) => id).join("、")));
  for (const limit of array(report.limitations)) note.append(element("p", limit, "muted"));
  return note;
}

function grooveWallPanel(row) {
  const card = element("section", null, "detail-card");
  const cases = array(row.cases);
  function reading(key, unit, percent = false) {
    const item = cases.find(c => c.metrics?.[key])?.metrics[key];
    if (!item) return "未记录";
    if (item.status !== "VALID" || item.unit !== unit || !Number.isFinite(item.value)) return "未验证";
    if (percent) return `${num(item.value * 100, 3)}%`;
    return unit === "1" ? num(item.value, 4) : `${num(item.value, 3)} ${unit}`;
  }
  if (cases.some(c => c.metrics?.filling_angle_deg)) {
    card.append(element("h3", "装球与保持架几何"),
      table(["球径比 Dw/(D−d)", "装球角 φ", "内径处兜孔间梁厚", "保持架径向厚度"], [[
        reading("ball_diameter_ratio", "1"), reading("filling_angle_deg", "°"),
        reading("cage_inner_bridge_mm", "mm"), reading("cage_radial_thickness_mm", "mm"),
      ]]),
      element("p", "φ 为滚动体紧靠时首尾球心的跨角。装配可行性和保持架强度尚未验证。", "verify"));
  }
  card.append(element("h3", "套圈沟底壁厚"),
    table(["套圈", "径向壁厚", "相对壁厚 t/H"], [
      ["内圈", reading("inner_groove_wall_mm", "mm"), reading("inner_groove_wall_ratio", "1", true)],
      ["外圈", reading("outer_groove_wall_mm", "mm"), reading("outer_groove_wall_ratio", "1", true)],
    ]),
    element("p", "H = (D − d) / 2，为轴承径向截面高度。", "muted"),
    element("p", "t/H 仅用于比较截面厚度。套圈强度仍需独立验证。", "verify"));
  return card;
}

function candidateDetails(row, report) {
  const panel = element("div", null, "stack");
  const cfg = report.routes?.[row.route_id]?.configuration || {};
  const title = element("div", null, "brief-summary");
  title.append(element("strong", candidateLabel(row)), element("span", evaluationGroups[row.qualification] || row.qualification || "资格未记录"));
  panel.append(title, section("基本几何参数", indicators(Object.entries({...dimensions,...internals})
    .map(([key, label]) => [label, Number.isFinite(row.candidate?.[key]) ? `${num(row.candidate[key], 6)} ${unitOf(key)}`.trim() : "未记录"]))),
    section("材料与润滑配置", facts(Object.entries({...materials,...fittings})
      .map(([key, label]) => [label, configText(key, cfg[key])]))));
  const calculation = section("工况与计算结果");
  panel.append(grooveWallPanel(row), calculation);
  const task = report.tasks?.[row.route_id];
  for (const current of array(row.cases)) {
    const input = array(task?.operating_cases).find((item) => item.case_id === current.case_id);
    const card = element("section", null, "detail-card");
    card.append(element("h4", caseLabel(current.case_id)), facts([
      ["内圈 / 外圈转速", input ? `${num(input.inner_speed_rpm)} / ${num(input.outer_speed_rpm)} rpm` : "未保存"],
      ["径向 / 轴向载荷", input ? `${num(input.radial_load_n)} / ${num(input.axial_load_n)} N` : "未保存"],
      [temperatureKinds[input?.temperature_kind] || "温度类型未记录", quantity(input?.temperature_c, "°C")],
      ["求解收敛", statuses[current.convergence_status] || current.convergence_status || "未记录"],
      ["输出有效性", current.output_validity || current.state],
    ]));
    const metrics = {...object(current.metrics)};
    for (const check of array(row.constraint_details)) {
      if (check.case === current.case_id && check.metric && !metrics[check.metric] && Number.isFinite(check.observed)) {
        metrics[check.metric] = {value:check.observed, unit:check.unit};
      }
    }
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
    card.append(dataDisclosure("查看技术详情", current));
    calculation.append(card);
  }
  if (!array(row.cases).length) calculation.append(element("p", "未记录分工况结果", "muted"));
  const constraints = section("约束校核");
  checksTable(constraints, row, report);
  panel.append(constraints, section("工程状态与未验证项目", engineeringStatus(row, report)));
  return panel;
}

function showCandidate(row, report) {
  $("#detail-title").textContent = "候选方案详情";
  $("#detail-body").replaceChildren(candidateDetails(row, report));
  $("#detail-body").scrollTop = 0;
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
    edge[0] = edge[0] >= 0 ? Math.max(0, edge[0] - pad) : edge[0] - pad;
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
  // Join only supplied front members within the same qualification.
  for (const group of ["FULLY_VERIFIED_FEASIBLE", "CONDITIONALLY_FEASIBLE"]) {
    const line = points.filter(p => fronts.has(p.row.candidate_id) && p.row.qualification === group).sort((a,b) => a.x - b.x);
    if (line.length > 1) svg.append(svgElement("polyline", {points: line.map(p => `${px(p.x)},${py(p.y)}`).join(" "),
      class: group === "CONDITIONALLY_FEASIBLE" ? "front-line conditional" : "front-line"}));
  }
  for (const point of [...points.filter((p) => !fronts.has(p.row.candidate_id)), ...points.filter((p) => fronts.has(p.row.candidate_id))]) {
    const id = point.row.candidate_id;
    const front = fronts.has(id);
    const label = `${candidateLabel(point.row)}，${num(point.x)} ${xInfo[1]}，${num(point.y)} ${yInfo[1]}`;
    const circle = svgElement("circle", {cx: px(point.x), cy: py(point.y), r: front ? 5.2 : 3.6, role: "button",
      tabindex: front ? "0" : "-1", "aria-label": label,
      class: `point${front ? " front" : ""}${point.row.qualification === "CONDITIONALLY_FEASIBLE" ? " conditional" : ""}${selected === id ? " selected" : ""}`});
    const pick = () => { selected = id; showCandidate(point.row, model().report); };
    circle.append(svgElement("title", {}, label));
    circle.addEventListener("click", pick);
    circle.addEventListener("keydown", (event) => { if (["Enter", " "].includes(event.key)) { event.preventDefault(); pick(); } });
    svg.append(circle);
  }
  container.append(svg);
}

function objectiveTerms(report) {
  const terms = array(taskFor(report)?.performance_requirements?.objectives);
  if (terms.length) return terms;
  const record = [...array(report.solutions), ...array(report.candidate_points)].find(r => array(r.objectives).length);
  return array(record?.objectives).map(o => o.objective).filter(o => o?.metric);
}

function objectiveLabel(term) {
  const name = metricInfo(term?.metric)[0];
  if (term?.target_case_id) return `${name} · ${term.target_case_id}`;
  // Preserve the meaning of imported results from earlier versions.
  return term?.case_aggregation === "TIME_WEIGHTED" ? `${name} · 按时间加权` : name;
}

function objectiveTable(rows, report, terms, fronts) {
  return table(["方案 / 明细", ...terms.map((g,i) => `${i+1} · ${objectiveLabel(g)} ${directions[g.direction] || ""}`), "模型资格"],
    rows.map(row => [candidateButton(row, report), ...terms.map((g,i) => {
      const measured = row.objectives?.[i];
      return measured?.objective?.metric === g.metric ? metricText(g.metric, measured.value, measured.unit) : "未计算";
    }), (evaluationGroups[row.qualification] || row.qualification || "未记录") + (fronts?.has(row.candidate_id) ? " · 前沿" : "")]));
}

function renderPareto(container, report) {
  const complete = Array.isArray(report.candidate_points);
  const rows = complete ? report.candidate_points : [...array(report.solutions), ...array(report.representative_violations)];
  const fronts = new Set(Object.values(object(report.pareto)).flatMap(array));
  const metrics = new Map();
  for (const row of rows) for (const [key, item] of candidateMap(row)) metrics.set(key, item.unit);
  if (!complete && history) container.append(element("p", "这份历史文件仅保留部分方案，以下仅展示已记录的数据。", "warning"));
  const terms = objectiveTerms(report);
  if (!terms.length || !rows.length) {
    container.append(panelEmpty("暂无候选数据", "生成设计任务并完成计算后可查看结果。"));
    return;
  }
  if (terms.length === 1) {
    singleObjectiveTable(container, rows, report, terms[0].metric);
    return;
  }
  container.append(element("h3", `${terms.length} 个目标 · Pareto 前沿与候选`));
  if (terms.length !== 2 || metrics.size !== 2 || !terms.every(t => metrics.has(t.metric)) || terms[0].metric === terms[1].metric) {
    const ranked = [...rows].sort((a,b) => Number(fronts.has(b.candidate_id)) - Number(fronts.has(a.candidate_id)));
    container.append(objectiveTable(ranked, report, terms, fronts));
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
    container.append(panelEmpty("两轴暂无共同有效的候选", "请核对目标数据。"), objectiveTable(rows, report, terms, fronts));
    return;
  }
  const plot = element("div");
  container.append(plot);
  drawPlot(points, fronts, xInfo, yInfo, plot);
  const legend = element("div", null, "legend muted");
  for (const [label, cls] of [["模型内通过前沿","front"],["条件可行前沿","conditional"],["其他候选",""]]) {
    const item = element("span", null, cls);
    item.append(element("i", null, "dot"), document.createTextNode(` ${label}`));
    legend.append(item);
  }
  const total = element("span", `${points.length} 个有效散点`);
  legend.append(total);
  const feasible = points.filter(p => p.row.qualification === "FULLY_VERIFIED_FEASIBLE");
  if (feasible.length && feasible.length < points.length) {
    const filter = element("label");
    const check = element("input");
    check.type = "checkbox";
    check.addEventListener("change", () => {
      const visible = check.checked ? feasible : points;
      plot.replaceChildren();
      drawPlot(visible, fronts, xInfo, yInfo, plot);
      total.textContent = `${visible.length} 个有效散点`;
    });
    filter.append(check, "图中仅看模型内通过");
    legend.append(filter);
  }
  container.append(legend, element("p", "点击散点查看方案详情。不同资格的前沿分别标注。", "muted"));
  const picked = rows.filter(r => fronts.has(r.candidate_id));
  if (picked.length) container.append(objectiveTable(picked, report, terms, fronts));
  const others = rows.filter(r => !fronts.has(r.candidate_id));
  if (others.length) {
    const detail = element("details");
    detail.append(element("summary", `查看其他 ${others.length} 个候选`), objectiveTable(others, report, terms, fronts));
    container.append(detail);
  }
}

function singleObjectiveTable(container, rows, report, metric) {
  const term = objectiveTerms(report)[0];
  let shown = 0;
  for (const state of ["FULLY_VERIFIED_FEASIBLE", "CONDITIONALLY_FEASIBLE"]) {
    const measured = rows.filter(row => row.qualification === state && candidateMap(row).has(metric));
    if (!measured.length) continue;
    shown += measured.length;
    const direction = term?.direction || candidateMap(measured[0]).get(metric).objective.direction;
    const sign = direction === "MAX" ? -1 : 1;
    const ranked = measured.map(row => [row, candidateMap(row).get(metric)]);
    if (directions[direction]) ranked.sort(([,x],[,y]) => sign * (x.value - y.value));
    const heading = state === "FULLY_VERIFIED_FEASIBLE" ? "筛查通过候选方案" : "条件可行候选 · 尚有未验证项";
    container.append(element("h3", `${heading} · ${ranked.length} 个`));
    const best = ranked[0][1].value;
    const max = Math.max(...ranked.slice(0,8).map(([,v]) => v.value));
    const render = (entries, offset) => table(["排名", "方案 / 明细", `${metricInfo(metric)[0]} · ${directions[direction] || "方向未记录"}`],
      entries.map(([row, item], index) => {
        const cell = element("div", metricText(metric, item.value, item.unit), "rank-value");
        if (!offset && max > 0 && ranked.slice(0,8).every(([,v]) => v.value >= 0)) {
          const bar = element("progress");
          bar.max = max;
          bar.value = item.value;
          bar.setAttribute("aria-label", cell.textContent);
          cell.append(bar);
        }
        return [!directions[direction] ? "—" : item.value === best ? element("span", "组内最优", "tag") : offset + index + 1,
          candidateButton(row, report), cell];
      }));
    container.append(render(ranked.slice(0,8),0));
    if (ranked.length > 8) {
      const detail = element("details");
      detail.append(element("summary", `查看其余 ${ranked.length - 8} 个候选`), render(ranked.slice(8),8));
      container.append(detail);
    }
  }
  if (!shown) container.append(panelEmpty("暂无可排序的通过方案", "请查看下方记录中的未达标或未验证项。"));
  const others = rows.filter(r => !["FULLY_VERIFIED_FEASIBLE","CONDITIONALLY_FEASIBLE"].includes(r.qualification) || !candidateMap(r).has(metric));
  if (others.length) {
    const details = element("details");
    details.append(element("summary", `其他候选与计算记录 · ${others.length} 个`), objectiveTable(others,report,[term]));
    container.append(details);
  }
}

function readings(row, task) {
  const req = task?.performance_requirements;
  const life = [...array(req?.constraints), ...array(req?.objectives)].find(t => t.metric?.startsWith("life_"))?.metric;
  const group = element("div", null, "readings");
  for (const current of array(row.cases)) {
    const input = array(task?.operating_cases).find(c => c.case_id === current.case_id);
    const label = caseLabel(current.case_id);
    const refs = input ? [quantity(input.inner_speed_rpm, "rpm"), quantity(input.radial_load_n, "N")] : [];
    const name = refs.length ? `${label} · 内圈 ${refs[0]} · 径向 ${refs[1]}` : label;
    const metrics = object(current.metrics);
    const fields = ["power_loss_w", life, "peak_contact_stress_mpa", "working_clearance_m"];
    const items = fields.map(key => {
      const item = metrics[key];
      const label = key ? metricInfo(key)[0] : "基本寿命 · 模型未指定";
      const valid = item?.status === "VALID" && Number.isFinite(item.value) && current.state === "EVALUATED";
      return [label, valid ? metricText(key, item.value, item.unit) : item ? "未验证" : "未计算"];
    });
    group.append(element("h4", name), indicators(items));
  }
  if (!array(row.cases).length) group.append(element("p", "各工况性能未计算", "muted"));
  return group;
}

function resultCard(report, row, terms, peers) {
  const panel = element("article", null, "result-card");
  const full = row.qualification === "FULLY_VERIFIED_FEASIBLE";
  const task = taskFor(report, row.route_id);
  const config = report.routes?.[row.route_id]?.configuration;
  const title = element("div", null, "card-head");
  const single = terms.length === 1;
  const measured = candidateMap(row).get(terms[0]?.metric);
  const recommend = report.terminal === "SUPERVISOR_FINISHED" && full && peers === 1 &&
    single && measured && directions[terms[0].direction];
  title.append(element("h3", recommend ? "最终推荐方案" : full ? "模型内通过方案" : "条件可行参考方案"),
    element("span", evaluationGroups[row.qualification] || "资格未记录", full ? "tag" : "tag dim"));
  const hero = element("div", null, "result-hero");
  title.append(element("span", engineeringLabel(row), "muted"));
  hero.append(title, element("strong", routeTitle(config)), candidateButton(row,report));
  const geometry = row.candidate || {};
  const sizes = Object.keys(dimensions).map(k => Number.isFinite(geometry[k]) ? geometry[k] : "未计算");
  hero.append(facts([["内径 × 外径 × 宽度", `${sizes.join(" × ")} mm`],
    ["球径 / 球数", `${quantity(geometry.Dw_mm,"mm")} / ${geometry.Z ?? "未计算"}`],
    ["节圆直径 / 初始游隙", `${quantity(geometry.Dpw_mm,"mm")} / ${Number.isFinite(geometry.free_clearance_um) ? num(geometry.free_clearance_um,5) + " μm" : "未计算"}`]]));
  const summary = element("p", null, "result-reason");
  if (!full) summary.textContent = "该方案仍有未验证条件，不能作为完全通过的设计交付。";
  else if (single && measured && directions[terms[0].direction]) {
    const term = terms[0];
    const target = metricText(term.metric, measured.value, measured.unit);
    const criterion = term.direction === "MIN" ? "最低" : "最高";
    summary.textContent = `${recommend ? "推荐依据" : "筛选依据"} · 在模型内通过的方案中，${objectiveLabel(term)}的${criterion}值为 ${target}。`;
  } else if (terms.length > 1) summary.textContent = "该方案属于模型内通过的 Pareto 前沿。请结合各目标的取舍比较前沿方案。";
  else summary.textContent = "该方案已通过任务模型筛查，未记录完整的目标排序依据。";
  hero.append(summary);
  panel.append(hero, section("核心性能指标", readings(row,task)), grooveWallPanel(row));
  const checks = section("约束校核");
  checksTable(checks,row,report);
  panel.append(checks);
  const basis = section("工程验证与假设", engineeringStatus(row,report));
  for (const input of array(task?.operating_cases)) {
    const name = temperatureKinds[input.temperature_kind] || "温度类型未记录";
    const line = element("p", `${caseLabel(input.case_id)} · ${name} ${quantity(input.temperature_c,"°C")}`);
    line.append(" · ", sourceNote(input.field_basis?.temperature_c || input.basis));
    basis.append(line);
  }
  basis.append(element("p","给定参考温度不能证明整体稳态温升达标。结构强度、装配与实际服役性能仍需独立验证。","muted"));
  panel.append(basis);
  return panel;
}

function renderFinal(container, report) {
  const solutions = array(report.solutions);
  const failed = array(report.representative_violations);
  const invalid = array(report.calculation_failures);
  const terms = objectiveTerms(report);
  if (!report.terminal && !solutions.length && !failed.length && !invalid.length) {
    container.append(panelEmpty("尚无成果", "计算后可在这里查看方案、约束校核和模型限制。"));
    return;
  }
  if (report.terminal !== "SUPERVISOR_FINISHED") container.append(element("p",
    `${statuses[report.terminal] || "任务尚未结束"}，当前仅展示已保存的阶段结果。`, "warning"));
  const full = solutions.filter(s => s.qualification === "FULLY_VERIFIED_FEASIBLE");
  const partial = solutions.filter(s => s.qualification === "CONDITIONALLY_FEASIBLE");
  const options = [...full,...partial];
  if (options.length) {
    const preview = element("div");
    if (options.length > 1) {
      const picker = element("label", terms.length > 1 ? "比较 Pareto 方案" : "切换入选方案", "result-picker");
      const select = element("select");
      options.forEach((row,i) => {
        const values = array(row.objectives).map((o,i) => {
          const value = metricText(o.objective?.metric,o.value,o.unit);
          return terms[i]?.target_case_id ? `${terms[i].target_case_id} ${value}` : value;
        });
        select.add(new Option(`${i+1} · ${row.route_id} · ${values.join(" / ")}`, String(i)));
      });
      select.addEventListener("change", () => preview.replaceChildren(resultCard(report,options[select.selectedIndex],terms,full.length)));
      picker.append(select);
      container.append(picker);
      if (terms.length > 1) container.append(element("p", "按交付记录顺序展示，每次查看一项，顺序不代表优先级。", "muted"));
    }
    preview.append(resultCard(report,options[0],terms,full.length));
    container.append(preview);
    if (terms.length > 1) container.append(element("h3", `Pareto 方案 · ${options.length} 个`), objectiveTable(options,report,terms));
    else if (terms.length === 1) {
      const ranked = element("details");
      ranked.append(element("summary", "查看单目标候选排名"));
      singleObjectiveTable(ranked, Array.isArray(report.candidate_points) ? report.candidate_points : solutions,report,terms[0].metric);
      container.append(ranked);
    }
  } else {
    container.append(panelEmpty("暂无可推荐的模型内通过方案", "下方仅列出已记录的证据。有限搜索无法证明设计空间无解。"));
    for (const limit of array(report.limitations)) container.append(element("p",limit,"muted"));
  }
  if (report.terminal) {
    const finish = element("section", null, "detail-card");
    finish.append(element("h3", statuses[report.terminal] || report.terminal));
    if (report.finish_reason) finish.append(dataDisclosure("查看总控决策理由", report.finish_reason));
    for (const item of array(report.latest_clarification?.blockers)) finish.append(element("p", item, "verify"));
    container.append(finish);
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
  $("#tab-pareto").textContent = objectiveTerms(state.report || {}).length > 1 ? "Pareto 与候选" : "候选方案";
  const renderer = {routes: renderRoutes, pareto: renderPareto, final: renderFinal}[tab];
  renderer(container, state.report || {});
  container.scrollTop = scroll;
}

function render(refreshReport = true) {
  const state = model();
  renderControls();
  renderStatus(state);
  renderConversation(state);
  renderTimeline(state);
  if (refreshReport) renderEngineering(state);
}

const dimensions = {d_mm:"内径 d", D_mm:"外径 D", B_mm:"宽度 B"};
const internals = {Dw_mm:"球径 Dw", Z:"球数 Z", Dpw_mm:"节圆直径 Dpw", fi:"内沟曲率系数 fi",
  fo:"外沟曲率系数 fo", free_clearance_um:"初始游隙"};
const materials = {inner_ring_material_id:"内圈", outer_ring_material_id:"外圈", ball_material_id:"滚动体",
  cage_material_id:"保持架", shaft_material_id:"轴", housing_material_id:"轴承座", lubricant_id:"润滑油"};
const fittings = {inner_fit_um:"内圈配合", outer_fit_um:"外圈配合", room_temperature_c:"装配温度"};
const authorities = {USER_FIXED:"用户固定", USER_BOUNDED:"用户限定", USER_SOFT_BOUND:"用户软边界", AGENT_DECIDED:"系统自主选择"};
const directions = {MIN:"最小化", MAX:"最大化"};
const scopes = {RESEARCH:"研究模型", ENGINEERING:"工程约束"};
const temperatureKinds = {PRESCRIBED_SOLID:"套圈参考固体温度", AMBIENT:"环境温度", OIL_INLET:"进油温度"};
const operatingLabels = {inner_speed_rpm:"内圈转速", outer_speed_rpm:"外圈转速", radial_load_n:"径向载荷", axial_load_n:"轴向载荷",
  ambient_temperature_c:"环境温度", oil_inlet_temperature_c:"进油温度", requested_reference_temperature_c:"套圈参考固体温度",
  bearing_temperature_c:"轴承温度", unspecified_temperature_c:"未分类温度"};

function taskFor(report, id = report.active_route) {
  return report.tasks?.[id] || (!id ? Object.values(object(report.tasks))[0] : undefined);
}

function unitOf(key) {
  if (key.endsWith("_c")) return "°C";
  return {mm:"mm", um:"μm", rpm:"rpm", n:"N"}[key.split("_").at(-1)] || "";
}

function quantity(value, unit = "") {
  return Number.isFinite(value) ? `${value} ${unit === "degC" ? "°C" : unit}`.trim() : "未记录";
}

function domain(spec, unit, missing = "未记录", discrete = spec?.discrete_values) {
  const {value, lower, upper} = spec || {};
  const hasMin = Number.isFinite(lower), hasMax = Number.isFinite(upper);
  if (array(discrete).length) return `${discrete.join("、")} ${unit}`.trim();
  if (Number.isFinite(value)) return quantity(value, unit);
  if (!hasMin && !hasMax) return missing;
  if (lower === upper) return quantity(lower, unit);
  const edge = n => {
    if (n === Number.MIN_VALUE) return "> 0";
    const rounded = Number(n.toPrecision(10));
    return rounded === n ? n : `≈${rounded}`;
  };
  const bounds = hasMin && hasMax ? `${edge(lower)} ～ ${edge(upper)}` : hasMin ? `≥ ${lower}` : `≤ ${upper}`;
  return `${bounds} ${unit === "degC" ? "°C" : unit}`.trim();
}

function permission(spec) {
  const name = Object.hasOwn(authorities, spec?.authority) && authorities[spec.authority];
  return element("span", name || "权限信息不可用", name ? "tag" : "muted");
}

function sourceNote(spec) {
  const ref = spec?.source;
  const source = typeof ref === "string" ? ref : [ref?.context_quote, ref?.quote || ref?.message].filter(Boolean).join(" → ");
  const kind = {ASSUMED_EXTERNAL:"系统计算假设", USER_APPROXIMATE:"用户近似值"}[spec?.authority];
  const label = source?.replace(/^User turn (\d+): /, "用户第 $1 轮 · ") || "来源未记录";
  if (label.length < 44) return [kind, label].filter(Boolean).join(" · ");
  const details = element("details");
  details.append(element("summary", kind || "查看来源依据"), element("p", label));
  return details;
}

function section(title, ...content) {
  const group = element("section", null, "data-section");
  group.append(element("h3", title), ...content);
  return group;
}

function geometryTable(fields, task, brief, route, envelope) {
  const rows = Object.entries(fields).map(([key, label]) => {
    const requested = envelope ? brief.envelope?.[key]?.requested :
      brief.design_values?.[key === "free_clearance_um" ? "free_clearance_mm" : key];
    const compiled = (envelope ? task?.envelope_specs : task?.internal_specs)?.[key];
    const spec = envelope ? requested || compiled : compiled || requested;
    const unit = unitOf(key);
    const absolute = envelope && brief.envelope?.[key]?.absolute;
    const hard = route?.omega_hard, init = route?.omega_init;
    const range = (space, missing) => domain(space?.bounds?.[key], unit, missing, space?.discrete_values?.[key]);
    const value = element("div");
    const fixedDomain = hard?.bounds?.[key];
    const fixed = fixedDomain?.lower === fixedDomain?.upper ? fixedDomain?.lower : undefined;
    const single = spec?.value ?? (spec?.lower === spec?.upper ? spec?.lower : undefined) ?? fixed;
    if (!envelope && Number.isFinite(fixed)) {
      value.append(quantity(fixed, unit));
    } else if (envelope || Number.isFinite(single)) {
      value.append((spec?.authority === "USER_SOFT_BOUND" ? "用户优先范围 " : "") +
        domain(spec, compiled ? unit : requested?.unit || unit, "未确定"));
    } else {
      value.append("未确定");
      if (spec) value.append(element("small", domain(spec, compiled ? unit : requested.unit || unit), "muted"));
    }
    if (absolute) value.append(element("small", "用户绝对边界 " + domain(absolute, absolute.unit || unit)));
    else if (envelope && !brief.envelope?.[key] && compiled?.absolute_bounds)
      value.append(element("small", "计算域边界 " + domain(compiled.absolute_bounds, unit)));
    const catalog = key === "free_clearance_um" && hard?.catalog_clearance === "CN-C3";
    const origin = catalog ? "NSK 表 8.10，按有效内径取 CN～C3" +
      (init?.catalog_clearance === "CN" ? "，优先 CN" : "") : sourceNote(spec);
    return [label, value, range(hard, "未记录"), range(init, "未设置推荐范围"), permission(spec), origin];
  });
  return table(["参数", envelope ? "任务设定" : "当前值", "Ωhard · 允许范围", "Ωinit · 优先范围", "参数权限", "来源或依据"], rows);
}

function configText(key, value) {
  return typeof value === "string" ? rawName(value) : quantity(value, unitOf(key));
}

function choicesTable(fields, task, brief, route) {
  const rows = Object.entries(fields).map(([key, label]) => {
    const raw = brief.design_choices?.[key === "room_temperature_c" ? "assembly_temperature" : key.replace(/_(id|um)$/, "")];
    const spec = task?.route_choices?.[key] || raw;
    const options = array(spec?.allowed_values || spec?.options);
    const chosen = route?.configuration?.[key];
    return [label, chosen != null ? configText(key, chosen) : raw?.selection || "未确定",
      options.length ? options.map(v => configText(key, v)).join("、") : "未记录", permission(spec), sourceNote(spec)];
  });
  return table(["项目", "路线配置", "允许选项", "参数权限", "来源或依据"], rows);
}

function operatingTables(body, brief, task) {
  const cases = array(task?.operating_cases);
  if (cases.length) {
    body.append(element("h4", "实际计算工况"), table(["工况", "内圈转速", "外圈转速", "径向载荷", "轴向载荷"],
      cases.map(c => [c.case_id, ...["inner_speed_rpm","outer_speed_rpm","radial_load_n","axial_load_n"].map(k =>
        quantity(c[k], unitOf(k)))])));
  }
  const temps = [], inputs = [], seen = new Set();
  for (const [id, group] of Object.entries(object(brief.operating))) {
    const name = id === "default" ? "用户 · 通用" : `用户 · ${id}`;
    for (const [key, fact] of Object.entries(object(group.facts))) {
      const row = [name, operatingLabels[key] || key, domain(fact, fact.unit || unitOf(key)), sourceNote(fact)];
      if (key.endsWith("_c")) {
        seen.add(key);
        temps.push(row);
      }
      else inputs.push([...row, permission(fact)]);
    }
  }
  for (const c of cases) {
    seen.add({PRESCRIBED_SOLID:"requested_reference_temperature_c", AMBIENT:"ambient_temperature_c",
      OIL_INLET:"oil_inlet_temperature_c"}[c.temperature_kind]);
    temps.push([`计算 · ${c.case_id}`, temperatureKinds[c.temperature_kind] || "温度类型未记录",
      quantity(c.temperature_c, "°C"), sourceNote(c.field_basis?.temperature_c || c.basis)]);
  }
  for (const key of ["ambient_temperature_c","oil_inlet_temperature_c","requested_reference_temperature_c"]) {
    if (!seen.has(key)) temps.push(["—", operatingLabels[key], "未记录", "来源未记录"]);
  }
  body.append(element("h4", "温度条件"), table(["适用范围", "温度类型", "数值", "来源或依据"], temps),
    element("p", "给定的套圈参考温度是计算边界，无法据此确认实际工作温度。", "muted"));
  if (inputs.length) {
    const raw = element("details");
    raw.append(element("summary", "用户工况范围与权限"), table(["适用范围","输入","取值","来源","参数权限"], inputs));
    raw.open = !cases.length;
    body.append(raw);
  }
}

function showBrief() {
  const report = model().report || {};
  const body = $("#detail-body");
  body.replaceChildren();
  $("#detail-title").textContent = "需求与目标";
  const brief = report.brief || {};
  const ids = Object.keys(object(report.routes));
  const id = report.active_route || ids[0];
  const task = taskFor(report, id);
  if (!report.brief && !task) body.append(panelEmpty("暂无结构化需求", "提交自然语言设计需求后可在这里审查。"));
  else {
    const req = task?.performance_requirements;
    const goals = array(req?.objectives);
    const constraints = array(req?.constraints);
    const info = section("设计任务摘要");
    const summary = element("div", null, "brief-summary");
    summary.append(element("strong", brief.application?.text || "轴承设计任务"),
      element("span", goals.map(g => `${metricInfo(g.metric)[0]} · ${directions[g.direction] || "方向待定"}`).join(" / ") || "正式目标待确认"),
      element("span", task ? `${array(task.operating_cases).length} 个工况 · ${constraints.length} 项约束 · ${ids.length} 条路线` : "待生成设计任务"));
    info.append(summary);
    operatingTables(info, brief, task);
    const params = section("设计参数与权限");
    const sections = element("div");
    function showRoute(key) {
      const route = report.routes?.[key], actual = taskFor(report, key);
      sections.replaceChildren(element("h4", "安装包络"), geometryTable(dimensions, actual, brief, route, true));
      if (Object.keys(dimensions).some(k => (actual?.envelope_specs?.[k] || brief.envelope?.[k]?.requested)?.authority === "USER_SOFT_BOUND")) {
        sections.append(element("p", "优先满足用户给定范围。超出优先范围需按现有机制取得用户授权，且不得突破绝对边界。", "warning"));
      }
      const screen = route?.screening;
      sections.append(element("h4", "内部几何参数"), geometryTable(internals, actual, brief, route, false),
        ...(Number.isFinite(screen?.min_kw) && Number.isFinite(screen?.max_filling_angle_deg) ?
          [element("p", `常规自动选型采用 Dw/(D−d) ≥ ${screen.min_kw}、装球角 φ ≤ ${screen.max_filling_angle_deg}° 的研究范围。装配可行性待验证。`, "muted")] : []),
        element("p", "系统优先在 Ωinit 内搜索，可在 Ωhard 内进一步探索。各区间是单变量投影，参数需要联合满足几何约束，最终以几何校核结果为准。", "muted"),
        element("h4", "材料与润滑"), choicesTable(materials, actual, brief, route),
        element("h4", "装配配合"), choicesTable(fittings, actual, brief, route));
      const extra = Object.entries({internal_geometry:"内部几何整体", materials:"材料整体", lubrication_mode:"润滑方式",
        reference_temperature:"参考温度委托"}).filter(([k]) => brief.design_choices?.[k]);
      if (extra.length) sections.append(element("h4", "其他用户授权"), table(["项目","选择","权限","来源"], extra.map(([k, name]) => {
        const item = brief.design_choices[k];
        return [name, item.selection || array(item.options).join("、") || "未指定", permission(item), sourceNote(item)];
      })));
    }
    if (ids.length) {
      const select = element("select");
      for (const key of ids) select.add(new Option(key === report.active_route ? `${key} · 当前路线` : key, key, false, key === id));
      select.addEventListener("change", () => showRoute(select.value));
      const label = element("label", "查看路线配置与搜索范围  ");
      label.append(select);
      params.append(label);
    }
    showRoute(id);
    params.append(sections);
    const goalsPanel = section("优化目标与约束");
    if (goals.length) {
      goalsPanel.append(table(["目标指标","优化方向","评价范围","依据"], goals.map(g =>
        [objectiveLabel(g), directions[g.direction] || "未记录", scopes[g.scope] || "未记录", sourceNote({source:g.preference_source})])));
      if (array(task.operating_cases).length > 1 && goals.some(g => !g.target_case_id && g.case_aggregation !== "TIME_WEIGHTED"))
        goalsPanel.append(element("p", "未指定工况的目标按已计算工况中的最不利值比较。", "muted"));
    } else goalsPanel.append(element("p","正式优化目标待确认"));
    if (constraints.length) goalsPanel.append(table(["约束指标","阈值","适用工况","评价范围","依据"], constraints.map(c =>
      [metricInfo(c.metric)[0], `${c.operator} ${metricText(c.metric,c.threshold,c.unit)}`,
        array(task.operating_cases).length === 1 ? "当前工况" :
          c.applicable_cases === "ALL_CASES" ? "全部工况" : array(c.applicable_cases).join("、") || "未记录",
        scopes[c.scope] || "未记录", sourceNote(c)])));
    for (const p of array(brief.preferences)) goalsPanel.append(element("p", `用户偏好 · ${p.text}`, "muted"));
    if (!req) for (const q of array(brief.quantitative_requirements)) goalsPanel.append(element("p",
      `${metricInfo(q.metric)[0]} · ${domain(q.limit,q.limit?.unit)} · ${q.case || "用户需求"}`));
    const notes = section("假设与技术说明");
    for (const c of array(task?.operating_cases)) {
      const basis = c.field_basis?.temperature_c || c.basis;
      if (basis?.authority === "ASSUMED_EXTERNAL") notes.append(element("p", `${c.case_id} · 参考温度计算假设 · ${basis.source || "来源未记录"}`));
    }
    for (const item of constraints.filter(c => c.verifiable_by_robas === false)) notes.append(element("p", `${metricInfo(item.metric)[0]} · RoBAS 无法验证`, "warning"));
    for (const note of [...array(report.limitations), ...array(report.requirement_blockers)]) notes.append(element("p", note));
    notes.append(dataDisclosure("查看技术详情", {brief, tasks:report.tasks, routes:report.routes}));
    const nav = element("nav", null, "section-nav");
    for (const panel of [info, params, goalsPanel, notes]) {
      const link = element("button", panel.firstChild.textContent, "subtle");
      link.addEventListener("click", () => panel.scrollIntoView({block:"start"}));
      nav.append(link);
    }
    body.append(nav, info, params, goalsPanel, notes);
  }
  body.scrollTop = 0;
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
  if (!Array.isArray(report.trace) && !Array.isArray(report.solutions)) throw new Error("文件中没有可识别的设计结果。");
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
  const refresh = !live || live.task_id !== update.task_id || update.report_sequence == null ||
    update.report_sequence !== live.report_sequence;
  live = update;
  if (!history) render(refresh);
};
setInterval(updateClock, 500);
render();
