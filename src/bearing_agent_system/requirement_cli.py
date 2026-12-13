"""Independent interactive entry point for PR-04 demand capture."""

import argparse
import json
import os
from getpass import getpass
from pathlib import Path

from .llm_client import make_deepseek_model
from .requirement_agent import RequirementAgent


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", help="DeepSeek model (defaults to existing client configuration)")
    parser.add_argument("--mode", choices=("collaborative", "autonomous"), default="collaborative")
    parser.add_argument("--out", type=Path, help="Write the handoff JSON when the conversation is ready")
    args = parser.parse_args()
    key = os.environ.get("DEEPSEEK_API_KEY") or getpass("DeepSeek API key (not saved): ")
    try:
        model = make_deepseek_model(args.model, api_key=key)
    except (RuntimeError, ValueError) as exc:
        raise SystemExit("无法初始化 DeepSeek 客户端，请检查模型和凭据配置。") from exc
    agent = RequirementAgent(model, mode=args.mode)
    print(f"DGB Requirement Agent | {model.model_name} | {args.mode}")
    print("用自然语言说明需求。/brief 查看需求，/status 查看待澄清项，/new 新会话，/exit 退出。")
    while True:
        try:
            text = input("\n用户> ").strip()
        except (KeyboardInterrupt, EOFError):
            break
        if text == "/exit":
            break
        if text == "/new":
            agent = RequirementAgent(model, mode=args.mode)
            continue
        if text == "/brief":
            print(agent.brief.model_dump_json(indent=2))
            continue
        if text == "/status":
            print(json.dumps(agent.status(), ensure_ascii=False) if agent.status() else "可交接方案设计。")
            continue
        if not text:
            continue
        turn = agent.respond(text)
        print("Agent>", "\n".join(item for item in (turn.reply, *turn.questions) if item))
        if turn.changed:
            print(f"需求版本 {turn.brief.revision} · 已更新 {'、'.join(turn.changed)}")
        for edit in turn.rejected:
            print(f"待核对 {edit.field} · {edit.reason}")
        if turn.ready_for_design and turn.pending_design_bounds:
            print(f"设计阶段待确定有限边界 · {'、'.join(turn.pending_design_bounds)}")
        if turn.ready_for_design and args.out:
            args.out.parent.mkdir(parents=True, exist_ok=True)
            args.out.write_text(turn.brief.model_dump_json(indent=2) + "\n", encoding="utf-8")
            print(f"需求书已导出到 {args.out}")


if __name__ == "__main__":
    main()
