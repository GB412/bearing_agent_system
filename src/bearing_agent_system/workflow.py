"""Small serial LangGraph coordinator. No solver call exists in the conversation tool."""
from pathlib import Path
from typing import Any, TypedDict
from uuid import uuid4

from langgraph.graph import END, START, StateGraph

from .checks import get_design_status
from .dgb_direct_search import SearchConfig, limits_for, write_json
from .progress import emit_progress
from .robas_dgb_input import ORIGINAL_DGB_SHA256, _read_reference
from .supervisor import SupervisorDecision


class WorkflowState(TypedDict, total=False):
    session_id: str
    user_message: str
    turn: Any
    brief: Any
    revision: int
    stage: str
    decision: dict
    question: str
    issues: list[str]
    unresolved_paths: list[str]
    design: dict
    run_directory: str
    optimization: dict
    validation: dict
    final_answer: str


def admission_issues(brief, config, resources, reference_data):
    status = get_design_status(brief)
    issues = status.missing + status.pending_confirmation + status.conflicts
    if issues:
        return issues
    if config is None:
        return ["SearchConfig is required; supply explicit power/stress ceilings"]
    try:
        limits_for(brief, config)
        if resources is None or reference_data is None:
            return ["RoBAS resources and reference DATA are required"]
        root = Path(resources)
        for relative in ("Resource/BallDB.csv", "Resource/materialDB.csv",
                         "Resource/lubricantDB.csv", "exe/RoBAS_v2.exe"):
            if not (root / relative).is_file():
                issues.append(f"Missing resource: {root / relative}")
        _, digest = _read_reference(Path(reference_data))
        if digest != ORIGINAL_DGB_SHA256:
            issues.append("Reference DATA hash differs from audited original")
    except (ValueError, OSError) as exc:
        issues.append(str(exc))
    return issues


class DesignWorkflow:
    def __init__(self, conversation, supervisor, *, config: SearchConfig | None = None,
                 resources=None, reference_data=None, design_agent=None,
                 output_dir=".bearing_agent/runs", optimization_agent=None, validation_agent=None, on_progress=None):
        self.on_progress = on_progress
        self.conversation, self.supervisor = conversation, supervisor
        self.config, self.resources, self.reference_data = config, resources, reference_data
        self.design_agent, self.output_dir = design_agent, Path(output_dir)
        self.optimization_agent, self.validation_agent = optimization_agent, validation_agent
        graph = StateGraph(WorkflowState)
        graph.add_node("conversation", self._progress_node("conversation", self._conversation))
        graph.add_node("supervisor", self._supervise)
        graph.add_edge(START, "conversation")
        graph.add_edge("conversation", "supervisor")
        graph.add_node("design", self._progress_node("design", self._design))
        graph.add_conditional_edges("supervisor", lambda s: (
            "design" if s["stage"] == "design_ready" and self.design_agent is not None else "end"
        ), {"design": "design", "end": END})
        graph.add_node("optimization", self._progress_node("optimization", self._optimization))
        graph.add_node("validation", self._progress_node("validation", self._validation))
        graph.add_node("finish", self._progress_node("finish", self._finish))
        graph.add_conditional_edges("design", lambda s: (
            "optimization" if s["stage"] == "optimization_ready"
            and self.optimization_agent is not None else "finish"
        ), {"optimization": "optimization", "finish": "finish"})
        graph.add_conditional_edges("optimization", lambda s: (
            "validation" if "optimization" in s and self.validation_agent is not None else "finish"
        ), {"validation": "validation", "finish": "finish"})
        graph.add_edge("validation", "finish")
        graph.add_edge("finish", END)
        self.graph = graph.compile()

    def _progress_node(self, stage, handler):
        def execute(state):
            emit_progress(self.on_progress, "stage", stage=stage)
            result = handler(state)
            emit_progress(self.on_progress, "stage_completed", stage=stage,
                          stage_status="未完成，转入问题处理" if result.get("issues") else "已完成")
            if result.get("issues"):
                emit_progress(self.on_progress, "message", message="；".join(result["issues"]))
            return result
        return execute

    def respond(self, session_id, user_message):
        state = self.graph.invoke({"session_id": session_id, "user_message": user_message})
        if state.get("run_directory"):
            root = Path(state["run_directory"])
            root.mkdir(parents=True, exist_ok=True)
            result_path = root / "workflow_result.json"
            write_json(result_path, {k: v for k, v in state.items()
                                     if k not in ("brief", "turn", "user_message")})
            history = getattr(self.conversation, "history", None)
            if history is not None:
                history.record_workflow_result(session_id, state["turn"].turn_id,
                                               state.get("final_answer", ""), str(result_path.resolve()))
        elif state.get("question") and state.get("decision"):
            history = getattr(self.conversation, "history", None)
            if history is not None:
                history.record_workflow_result(session_id, state["turn"].turn_id,
                                               state["question"], None)
        emit_progress(self.on_progress, "message", message=(
            "本轮工作流已完成" if state.get("stage") == "finished" else
            "等待用户补充或确认" if state.get("stage") == "needs_input" else
            "当前任务已停止" if state.get("stage") in ("failed", "paused", "stopped") else
            "本轮需求交流完成"))
        return state

    def _conversation(self, state):
        history = getattr(self.conversation, "history", None)
        previous = history.latest_trace(state["session_id"]) if history else []
        unresolved = set()
        for event in previous:
            if event["name"] == "workflow_blockers":
                unresolved = set(event["paths"])
        turn = self.conversation.respond(state["session_id"], state["user_message"])
        for event in turn.tool_trace:
            if event["name"] == "update_design_brief":
                unresolved.difference_update(event.get("attempted_paths", []) if event.get("ok")
                                             else event.get("applied_changes", []))
                unresolved.update(item["path"] for item in event.get("rejected_changes", []))
        if history and unresolved:
            history.record_workflow_blockers(state["session_id"], turn.turn_id, sorted(unresolved))
        brief, revision = self.conversation.service.get_brief(state["session_id"])
        return dict(turn=turn, brief=brief, revision=revision, stage="conversation",
                    unresolved_paths=sorted(unresolved))

    def _supervise(self, state):
        turn = state["turn"]
        requested = any(t["name"] == "request_design_run" and t.get("ok")
                        and t.get("requested_revision") == state["revision"]
                        for t in turn.tool_trace)
        if not requested or turn.error_type:
            return {"stage": "conversation"}
        emit_progress(self.on_progress, "stage", stage="admission")
        issues = ["Unresolved rejected parameter: " + p for p in state["unresolved_paths"]]
        issues += admission_issues(state["brief"], self.config,
                                  self.resources, self.reference_data)
        if issues:
            return dict(stage="needs_input", issues=issues,
                        question="请补充或确认以下运行条件：" + "; ".join(issues),
                        decision=SupervisorDecision(action="ASK_USER",
                                                    reason="Admission blocked").model_dump())
        emit_progress(self.on_progress, "stage", stage="supervisor")
        try:
            decision = self.supervisor.decide({"phase": "launch",
                                              "user_message": state["user_message"],
                                              "revision": state["revision"],
                                              "admission": "passed"})
        except Exception as exc:
            return dict(stage="paused", issues=[f"Supervisor: {type(exc).__name__}"],
                        decision={"action": "PAUSE", "reason": "Supervisor unavailable"})
        return dict(stage="design_ready" if decision.action == "RUN_DESIGN" else "needs_input",
                    decision=decision.model_dump(), question=decision.question or decision.reason)

    def _design(self, state):
        root = self.output_dir / f"wf-{uuid4().hex[:16]}"
        emit_progress(self.on_progress, "message", message=f"本次运行目录：{root.resolve()}")
        try:
            design = self.design_agent.run(
                state["brief"], self.config.grid,
                ball_catalog=Path(self.resources) / "Resource/BallDB.csv",
                output_dir=root / "design",
                **({"on_progress": self.on_progress} if self.on_progress else {}))
        except Exception as exc:
            return dict(stage="failed", run_directory=str(root.resolve()),
                        issues=[f"Design: {type(exc).__name__}: {exc}"])
        emit_progress(self.on_progress, "message", message=(
            f"设计阶段结束：{design['status']}，候选 {design['count']} 个。"))
        return dict(stage="optimization_ready" if design["status"] == "READY" else "stopped",
                    run_directory=str(root.resolve()), design=design,
                    issues=[] if design["status"] == "READY" else [
                        f"Design space {design['status']}; inspect {design['report_path']}"])

    def _optimization(self, state):
        try:
            result = self.optimization_agent.run(
                state["brief"], self.config, pool_directory=state["design"]["pool_directory"],
                resources=self.resources, reference_data=self.reference_data,
                output_dir=Path(state["run_directory"]) / "optimization",
                **({"on_progress": self.on_progress} if self.on_progress else {}))
            if result.get("error"):
                emit_progress(self.on_progress, "search_finished", reason="ERROR")
                emit_progress(self.on_progress, "message", message=result["error"])
            return dict(stage="validation_ready", optimization=result)
        except Exception as exc:
            return dict(stage="failed", issues=[f"Optimization: {type(exc).__name__}: {exc}"])

    def _validation(self, state):
        try:
            result = self.validation_agent.run(
                state["optimization"], output_dir=Path(state["run_directory"]) / "validation")
            emit_progress(self.on_progress, "message", message=(
                f"校核报告已保存：{result['markdown_path']}；模型分析 {result['analysis_status']}。"))
            return dict(stage="validated", validation=result)
        except Exception as exc:
            return dict(stage="failed", issues=[f"Validation: {type(exc).__name__}: {exc}"])

    def _finish(self, state):
        validation = state.get("validation")
        optimization = state.get("optimization", {})
        exceptional = (state.get("issues") or optimization.get("error") or
                       validation and (validation["analysis_status"] != "COMPLETED" or
                       validation["status"] != "NUMERICAL_THRESHOLDS_MET_UNVERIFIED"))
        decision = SupervisorDecision(action="FINISH", reason="Workflow stage completed")
        if exceptional:
            emit_progress(self.on_progress, "message", message="总控正在请求模型分析异常或工程处置意见……")
            try:
                decision = self.supervisor.decide({
                    "phase": "exception", "stage": state["stage"],
                    "issues": state.get("issues", []), "optimization_error": optimization.get("error"),
                    "validation": validation,
                })
                if decision.action == "RUN_DESIGN":
                    decision = SupervisorDecision(action="PAUSE", reason="Automatic redesign disabled")
            except Exception as exc:
                decision = SupervisorDecision(action="PAUSE",
                                              reason=f"Supervisor unavailable: {type(exc).__name__}")
        answer = decision.question or decision.reason
        if optimization:
            counts = optimization["counts"]
            answer += (f"\n计算 {counts.get('evaluated', 0)} 个候选；数值可行 "
                       f"{counts.get('feasible', 0)} 个（{optimization['feasible_ratio']:.1%}）。"
                       f"\n本次门槛：{optimization['limits']}"
                       f"\n历史：{optimization['run_directory']}")
            for index, candidate in enumerate(optimization["candidates"], 1):
                parameters = {k: candidate[k] for k in ("Dw_mm", "Z", "Dpw_mm", "fi", "fo")}
                answer += (f"\n方案 {index}：{parameters}；功耗 {candidate['power_W']} W；"
                           f"峰值应力 {candidate['stress_MPa']} MPa；"
                           f"邻点通过 {candidate['passed']}/{candidate['possible']}。")
        if validation:
            answer += (f"\n校核证据状态：{validation['status']}"
                       f"\n工程分析：{validation['analysis']['assessment']}"
                       f"\n报告：{validation['markdown_path']}\n"
                       + "\n".join(validation["limitations"]))
        elif state.get("issues"):
            answer += "\n" + "; ".join(state["issues"])
        return dict(stage="finished" if validation else state["stage"],
                    decision=decision.model_dump(), question=decision.question or "",
                    final_answer=answer)
