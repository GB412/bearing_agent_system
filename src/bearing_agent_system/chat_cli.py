"""Interactive DGB multi-agent design workflow with explicit computation admission."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from uuid import uuid4

from .brief_service import DesignBriefService
from .catalog_choices import CatalogChoices
from .conversation import ConversationAgent
from .conversation_store import ConversationStore
from .design_agent import DesignAgent
from .dgb_direct_search import SearchConfig
from .llm_client import make_deepseek_model
from .optimization_agent import OptimizationAgent
from .progress import CLIProgress
from .state_store import SQLiteDesignBriefStore
from .supervisor import SupervisorAgent
from .validation_agent import ValidationAgent
from .workflow import DesignWorkflow


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="DGB multi-agent MVP chat and explicit design workflow")
    parser.add_argument("--model", default=None, help="DeepSeek model, e.g. deepseek-flash")
    parser.add_argument("--db", default=".bearing_agent/brief.sqlite3",
                        help="Local SQLite file path (not committed)")
    parser.add_argument("--session", default="dgb-demo", help="Session ID to resume")
    parser.add_argument("--max-tools", type=int, default=6)
    parser.add_argument("--catalog", type=Path, default=None, help="Exact RoBASCatalog/v1 JSON")
    parser.add_argument("--search-config", type=Path, help="Explicit SearchConfig JSON")
    parser.add_argument("--resources", type=Path, default=Path("local_resources/RoBAS_Resources"))
    parser.add_argument("--reference-data", type=Path, help="Audited original 43-row DATA")
    parser.add_argument("--runs", type=Path, default=Path(".bearing_agent/runs"))
    return parser


def main() -> None:
    args = build_parser().parse_args()
    db = Path(args.db)
    db.parent.mkdir(parents=True, exist_ok=True)
    try:
        model = make_deepseek_model(args.model)
    except (ValueError, RuntimeError) as exc:
        raise SystemExit(str(exc)) from exc
    service = DesignBriefService(SQLiteDesignBriefStore(
        db, catalog_choices=CatalogChoices(args.catalog)))
    agent = ConversationAgent(
        service=service, history=ConversationStore(db), model=model,
        max_tool_calls=args.max_tools,
    )
    config = (SearchConfig.model_validate_json(args.search_config.read_text(encoding="utf-8-sig"))
              if args.search_config else None)
    workflow = DesignWorkflow(
        agent, SupervisorAgent(model), config=config, resources=args.resources,
        reference_data=args.reference_data, output_dir=args.runs,
        design_agent=DesignAgent(), optimization_agent=OptimizationAgent(),
        validation_agent=ValidationAgent(model))
    results = {}
    session = args.session
    print("DGB Multi-Agent MVP | 模型:", args.model or model.model_name)
    print("当前会话:", session)
    print("输入中文需求；/status /brief /trace /result /new /exit")
    while True:
        try:
            message = input("\n用户> ").strip()
        except (KeyboardInterrupt, EOFError):
            print("\n会话结束。")
            break
        if not message:
            continue
        if message == "/exit":
            break
        if message == "/new":
            session = f"dgb-{uuid4().hex[:10]}"
            print("新的独立设计会话:", session)
            continue
        if message == "/status":
            draft = agent.draft(session)
            print(json.dumps(
                {"revision": draft["revision"], "design_status": draft["design_status"]},
                ensure_ascii=False, indent=2,
            ))
            continue
        if message == "/brief":
            print(json.dumps(agent.draft(session), ensure_ascii=False, indent=2))
            continue
        if message == "/trace":
            print(json.dumps(
                agent.history.latest_trace(session), ensure_ascii=False, indent=2
            ))
            continue
        if message == "/result":
            print(json.dumps(results.get(session, {"message": "本次会话尚无运行结果；历史路径见 /trace"}),
                             ensure_ascii=False, indent=2))
            continue
        with CLIProgress() as progress:
            workflow.on_progress = progress
            state = workflow.respond(session, message)
        workflow.on_progress = None
        turn = state["turn"]
        print("\nAgent>", state.get("final_answer") or state.get("question") or turn.answer)
        if state.get("run_directory"):
            results[session] = {k: state[k] for k in
                                ("stage", "run_directory", "design", "optimization", "validation")
                                if k in state}
        print(f"[revision={turn.revision} tools={len(turn.tool_trace)} "
              f"tokens={turn.usage.get('total_tokens', 'NA')} "
              f"conversation_elapsed={turn.elapsed_seconds:.2f}s]")
        if turn.error_type:
            print(f"[注意：{turn.error_type}；请先 /status，不要自动重复提交]")


if __name__ == "__main__":
    main()
