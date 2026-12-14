"""Explicit opt-in real LLM + Windows RoBAS MVP acceptance; credentials from environment only."""
import argparse
import hashlib
import json
import sys
from pathlib import Path

from bearing_agent_system.brief_service import DesignBriefService
from bearing_agent_system.conversation import ConversationAgent
from bearing_agent_system.conversation_store import ConversationStore
from bearing_agent_system.design_agent import DesignAgent
from bearing_agent_system.dgb_direct_search import SearchConfig, write_json
from bearing_agent_system.dgb_prescreen import PrescreenConfig
from bearing_agent_system.llm_client import make_deepseek_model
from bearing_agent_system.optimization_agent import OptimizationAgent
from bearing_agent_system.progress import CLIProgress
from bearing_agent_system.state_store import SQLiteDesignBriefStore
from bearing_agent_system.supervisor import SupervisorAgent
from bearing_agent_system.validation_agent import ValidationAgent
from bearing_agent_system.workflow import DesignWorkflow


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--resources', required=True, type=Path)
    parser.add_argument('--reference-data', required=True, type=Path)
    parser.add_argument('--out', required=True, type=Path)
    parser.add_argument('--model', default='deepseek-chat')
    parser.add_argument('--budget', type=int, default=8)
    args = parser.parse_args()
    assert sys.platform == "win32", "Real RoBAS acceptance requires Windows"
    args.out.mkdir(parents=True, exist_ok=False)
    db = args.out / 'chat.sqlite3'
    model = make_deepseek_model(args.model)
    service = DesignBriefService(SQLiteDesignBriefStore(db))
    chat = ConversationAgent(service, ConversationStore(db), model, max_tool_calls=12)
    graph = DesignWorkflow(chat, SupervisorAgent(model),
        config=SearchConfig(power_limit_w=40, stress_limit_mpa=790.3, temperature_limit_c=100,
                            budget=args.budget, batch_size=2, grid=PrescreenConfig(dpw_window_mm=(72,78))),
        resources=args.resources, reference_data=args.reference_data, output_dir=args.out / 'runs',
        design_agent=DesignAgent(), optimization_agent=OptimizationAgent(),
        validation_agent=ValidationAgent(model))
    messages = [
        '我想设计一个深沟球轴承，先收集需求，暂不计算。轴承内径50mm，外径110mm，宽27mm。',
        '内圈转速6000rpm，外圈0rpm，单轴承径向载荷5000N，轴向载荷1000N，分析工作温度80摄氏度。'
        '内圈、外圈和钢球材料均明确采用高碳铬轴承钢，保持架材料明确采用中碳合金钢碳。'
        '油润滑，润滑剂明确采用VG32。锁定球径22.5mm、球数6、内圈曲率0.52、外圈曲率0.52。'
        '节圆直径在72到78mm之间优化。请保存这些参数，先不要计算。',
        '确认上述已经提供的需求，现在开始实际设计计算和优化。',
    ]
    turns = []
    for index, message in enumerate(messages):
        with CLIProgress() as progress:
            graph.on_progress = progress
            state = graph.respond('live-mvp', message)
        turns.append(dict(user=message, stage=state['stage'], answer=state.get('final_answer')
                          or state.get('question') or state['turn'].answer,
                          trace=state['turn'].tool_trace, error=state['turn'].error_type))
        write_json(args.out / 'dialogue.json', turns)
        print(json.dumps({'turn': index + 1, 'stage': state['stage'], 'tools':
                          [t['name'] for t in state['turn'].tool_trace]}, ensure_ascii=False), flush=True)
        assert state['turn'].error_type is None
        if index < 2:
            assert not state.get('run_directory'), 'Discussion must not launch calculations'
        if index == 0:
            assert service.get_design_status('live-mvp').missing
        if index == 1:
            assert not state['unresolved_paths'], state['unresolved_paths']
    write_json(args.out / 'brief.json', service.get_brief('live-mvp')[0].model_dump(mode='json'))
    assert state['stage'] == 'finished', state.get('issues') or state.get('question')
    assert state['optimization']['counts'].get('evaluated', 0) > 0
    assert state['optimization']['counts'].get('usable', 0) > 0
    assert state['validation']['analysis_status'] == 'COMPLETED'
    assert not state['validation']['engineering_approved']
    assert state['optimization']['candidates'], 'No supported candidate in this fixture'
    receipts = Path(state['optimization']['run_directory']) / 'evaluations.jsonl'
    rows = [json.loads(line) for line in receipts.read_text(encoding='utf-8').splitlines()]
    assert len({row['candidate_id'] for row in rows}) == len(rows)
    for row in rows:
        folder = Path(row['run_directory'])
        evaluation = json.loads((folder / 'evaluation.json').read_text(encoding='utf-8'))
        assert evaluation['status'] == 'PARSED' and evaluation['process_exit_code'] == 0
        assert (folder / 'OUT.txt').is_file()
        assert hashlib.sha256((folder / 'DATA.txt').read_bytes()).hexdigest() == row['input_sha256']
    write_json(args.out / 'acceptance.json', dict(
        real_llm=True, real_windows_robas=True, model=args.model, stage=state['stage'],
        run_directory=state['run_directory'], optimization=state['optimization'],
        validation=state['validation']))
    print('REAL MVP ACCEPTANCE PASSED', flush=True)


if __name__ == '__main__':
    main()
