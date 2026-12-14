from types import SimpleNamespace

import pytest

from bearing_agent_system.agent_tools import TurnTools
from bearing_agent_system.brief_service import DesignBriefService
from bearing_agent_system.conversation import ChatTurn
from bearing_agent_system.models import DesignBrief
from bearing_agent_system.state_store import SQLiteDesignBriefStore
from bearing_agent_system.supervisor import SupervisorAgent, SupervisorDecision
from bearing_agent_system.workflow import DesignWorkflow


def test_run_signal_requires_current_evidence_and_never_changes_brief(tmp_path):
    service = DesignBriefService(SQLiteDesignBriefStore(tmp_path / 'state.db'))
    tools = TurnTools(service, 's', 't', '开始计算')
    tool = next(t for t in tools.tools() if t.name == 'request_design_run')
    assert not tool.invoke({'evidence_span': 'fabricated'})['ok']
    assert tool.invoke({'evidence_span': '开始计算'})['ok']
    assert service.get_brief('s')[1] == 0
    assert tools.trace[-1]['requested_revision'] == 0


def workflow(brief=None, trace=None, supervisor=None):
    conversation = SimpleNamespace(
        respond=lambda *a: ChatTurn('s', 't', 'reply', 0, tool_trace=trace or []),
        service=SimpleNamespace(get_brief=lambda s: (brief or DesignBrief(), 0)))
    return DesignWorkflow(conversation, supervisor)


def test_discussion_does_not_call_supervisor_or_solver():
    result = workflow(supervisor=object()).respond('s', '讨论设计')
    assert result['stage'] == 'conversation'
    assert 'decision' not in result


def test_missing_requirements_return_to_conversation_without_llm():
    trace = [dict(name='request_design_run', ok=True, requested_revision=0)]
    result = workflow(trace=trace, supervisor=object()).respond('s', '开始计算')
    assert result['decision']['action'] == 'ASK_USER'
    assert 'dimensions.d_mm' in result['issues']


def test_stale_request_cannot_launch_after_later_writes():
    trace = [dict(name='request_design_run', ok=True, requested_revision=8)]
    assert workflow(trace=trace).respond('s', '开始计算')['stage'] == 'conversation'


def test_supervisor_schema_and_own_prompt():
    class Model:
        def with_structured_output(self, schema, **kwargs):
            assert schema is SupervisorDecision
            return self

        def invoke(self, messages):
            assert 'never automatically retry' in messages[0]['content']
            return dict(action='ASK_USER', reason='需要确认', question='现在计算吗？')

    assert SupervisorAgent(Model()).decide({'phase': 'launch'}).action == 'ASK_USER'
    with pytest.raises(ValueError):
        SupervisorDecision(action='arbitrary_python', reason='no')

def test_ready_request_uses_supervisor_finite_decision(monkeypatch):
    from bearing_agent_system import workflow as module
    monkeypatch.setattr(module, 'admission_issues', lambda *a: [])
    supervisor = SimpleNamespace(decide=lambda context: SupervisorDecision(
        action='RUN_DESIGN', reason='Explicit current request'))
    trace = [dict(name='request_design_run', ok=True, requested_revision=0)]
    result = workflow(trace=trace, supervisor=supervisor).respond('s', '开始计算')
    assert result['stage'] == 'design_ready'
    assert result['decision']['action'] == 'RUN_DESIGN'


def test_supervisor_failure_pauses_without_execution(monkeypatch):
    from bearing_agent_system import workflow as module
    monkeypatch.setattr(module, 'admission_issues', lambda *a: [])

    def fail(context):
        raise RuntimeError('unavailable')

    trace = [dict(name='request_design_run', ok=True, requested_revision=0)]
    result = workflow(trace=trace, supervisor=SimpleNamespace(decide=fail)).respond('s', '开始')
    assert result['stage'] == 'paused'
    assert result['decision']['action'] == 'PAUSE'

def test_graph_design_optimization_validation_without_duplicate_solves(tmp_path, monkeypatch):
    from test_dgb_prescreen import design
    from test_validation_agent import Model

    from bearing_agent_system import dgb_direct_search as search
    from bearing_agent_system import workflow as module
    from bearing_agent_system.design_agent import DesignAgent
    from bearing_agent_system.dgb_prescreen import PrescreenConfig
    from bearing_agent_system.optimization_agent import OptimizationAgent
    from bearing_agent_system.validation_agent import ValidationAgent

    monkeypatch.setattr(module, 'admission_issues', lambda *a: [])
    resources = tmp_path / 'resources'
    for name in ('Reference.txt', 'Resource/BallDB.csv', 'Resource/materialDB.csv',
                 'Resource/lubricantDB.csv', 'exe/RoBAS_v2.exe'):
        path = resources / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('diameter(mm)\n18\n19\n')
    calls = []

    def solver(*, candidate, **kw):
        calls.append(tuple(candidate.items()))
        return dict(status='PARSED', process_exit_code=0, run_directory='fixture',
                    metrics=dict(total_power_loss={'value': 25},
                                 peak_contact_stress_mpa={'inner': 700, 'outer': 690},
                                 rolling_element_count=candidate['Z'], convergence='UNKNOWN'))

    monkeypatch.setattr(search, 'evaluate_dgb_candidate', solver)
    brief = design(fi=0.52, fo=0.54, Z=8)
    trace = [dict(name='request_design_run', ok=True, requested_revision=0)]
    chat = SimpleNamespace(respond=lambda *a: ChatTurn('s', 't', 'signal', 0, tool_trace=trace),
                           service=SimpleNamespace(get_brief=lambda s: (brief, 0)))
    supervisor = SimpleNamespace(decide=lambda context: SupervisorDecision(
        action='RUN_DESIGN' if context['phase'] == 'launch' else 'FINISH', reason='accepted'))
    config = search.SearchConfig(power_limit_w=40, stress_limit_mpa=790.3, budget=24,
                                  grid=PrescreenConfig(dpw_window_mm=(72, 80)))
    events = []
    graph = DesignWorkflow(chat, supervisor, config=config, resources=resources,
                           reference_data=resources / 'Reference.txt', output_dir=tmp_path / 'runs',
                           design_agent=DesignAgent(), optimization_agent=OptimizationAgent(),
                           validation_agent=ValidationAgent(Model()), on_progress=events.append)
    state = graph.respond('s', '开始计算')
    assert state['stage'] == 'finished'
    assert len(calls) == len(set(calls)) > 0
    assert state['optimization']['counts']['evaluated'] == len(calls)
    assert not state['validation']['engineering_approved']
    assert 'UNVERIFIED' in state['final_answer']
    assert 'records' not in state['design']
    assert [e['stage'] for e in events if e['event'] == 'stage'] == [
        'conversation', 'admission', 'supervisor', 'design', 'optimization', 'validation', 'finish']
    assert any(e['event'] == 'evaluation_complete' for e in events)
    assert events[-1]['message'] == '本轮工作流已完成'

def test_admission_rejects_unsupported_constraints_and_bad_template(tmp_path):
    from test_dgb_prescreen import bound
    from test_robas_dgb_input import brief

    from bearing_agent_system.dgb_direct_search import SearchConfig
    from bearing_agent_system.workflow import admission_issues
    model = brief()
    config = SearchConfig(power_limit_w=40, stress_limit_mpa=790)
    model.requirements.constraints = [bound('life_hours', '>=', 1000, 'h')]
    assert 'life_hours' in admission_issues(model, config, tmp_path, tmp_path / 'missing')[0]
    model.requirements.constraints = []
    issues = admission_issues(model, config, tmp_path, tmp_path / 'missing')
    assert any('Missing resource' in x for x in issues)


def test_rejected_parameter_blocks_launch_even_when_required_brief_complete(monkeypatch):
    from bearing_agent_system import workflow as module
    monkeypatch.setattr(module, 'admission_issues', lambda *a: [])
    trace = [dict(name='update_design_brief', ok=False, applied_changes=[],
                  rejected_changes=[dict(path='optimization_slots.Z', reason='invalid')]),
             dict(name='request_design_run', ok=True, requested_revision=0)]
    state = workflow(trace=trace, supervisor=object()).respond('s', '计算')
    assert state['stage'] == 'needs_input'
    assert state['unresolved_paths'] == ['optimization_slots.Z']


def test_workflow_blockers_and_final_answer_share_existing_conversation_store(tmp_path):
    from bearing_agent_system.conversation_store import ConversationStore
    store = ConversationStore(tmp_path / 'chat.db')
    store.begin_turn('s', 't', 'user')
    store.finish_turn('s', 't', 'initial', [])
    store.record_workflow_blockers('s', 't', ['optimization_slots.Z'])
    assert store.latest_trace('s')[-1]['paths'] == ['optimization_slots.Z']
    store.record_workflow_result('s', 't', 'final computed answer', 'workflow_result.json')
    assert store.get_turn('s', 't').assistant_message == 'final computed answer'
    assert store.latest_trace('s')[-1]['name'] == 'workflow_result'


def test_cli_exposes_explicit_computation_inputs():
    from bearing_agent_system.chat_cli import build_parser
    args = build_parser().parse_args(['--search-config', 'config.json', '--resources', 'robas',
                                      '--reference-data', 'reference.txt', '--catalog', 'catalog.json'])
    assert args.search_config.name == 'config.json'
    assert args.reference_data.name == 'reference.txt'

def test_design_exception_is_reported_and_never_retried(tmp_path, monkeypatch):
    from bearing_agent_system import workflow as module
    monkeypatch.setattr(module, 'admission_issues', lambda *a: [])
    from bearing_agent_system.dgb_direct_search import SearchConfig

    calls = []

    class Design:
        def run(self, *a, **kw):
            calls.append('design')
            raise ValueError('real prescreen error')

    graph = workflow(trace=[dict(name='request_design_run', ok=True, requested_revision=0)],
                     supervisor=SimpleNamespace(decide=lambda context: SupervisorDecision(
                         action='RUN_DESIGN', reason='try')))
    graph.design_agent = Design()
    graph.config = SearchConfig()
    graph.resources = tmp_path
    graph.output_dir = tmp_path / 'runs'
    result = graph.respond('s', '运行')
    assert result['stage'] == 'failed'
    assert result['decision']['action'] == 'PAUSE'
    assert calls == ['design']
    assert 'real prescreen error' in result['final_answer']


def test_previous_rejection_survives_discussion_and_clears_on_valid_write(tmp_path):
    from bearing_agent_system.conversation_store import ConversationStore
    store = ConversationStore(tmp_path / 'chat.db')
    store.begin_turn('s', 'previous', 'previous')
    store.finish_turn('s', 'previous', 'rejected', [])
    store.record_workflow_blockers('s', 'previous', ['optimization_slots.Z'])
    counter = []

    def respond(session, message):
        turn_id = str(len(counter))
        counter.append(turn_id)
        trace = [] if message == 'discuss' else [dict(
            name='update_design_brief', ok=True, attempted_paths=['optimization_slots.Z'],
            applied_changes=[], rejected_changes=[])]
        store.begin_turn(session, turn_id, message)
        store.finish_turn(session, turn_id, 'reply', trace)
        return ChatTurn(session, turn_id, 'reply', 0, tool_trace=trace)

    chat = SimpleNamespace(respond=respond, history=store,
                           service=SimpleNamespace(get_brief=lambda s: (DesignBrief(), 0)))
    graph = DesignWorkflow(chat, object())
    assert graph.respond('s', 'discuss')['unresolved_paths'] == ['optimization_slots.Z']
    assert graph.respond('s', 'correct')['unresolved_paths'] == []


def test_cli_plain_chat_retains_original_commands(tmp_path, monkeypatch, capsys):
    from langchain_core.messages import AIMessage
    from test_pr02_conversation import ScriptedChatModel

    from bearing_agent_system import chat_cli
    replies = iter(['hello', '/status', '/brief', '/trace', '/result', '/new', '/exit'])
    monkeypatch.setattr('builtins.input', lambda *a: next(replies))
    monkeypatch.setattr('sys.argv', ['chat_cli', '--model', 'scripted', '--db', str(tmp_path / 'chat.db')])
    model = ScriptedChatModel(replies=[AIMessage(content='请补充设计需求')])
    monkeypatch.setattr(chat_cli, 'make_deepseek_model', lambda *a: model)
    chat_cli.main()
    assert '请补充设计需求' in capsys.readouterr().out
    assert not (tmp_path / 'runs').exists()

def test_natural_curvature_names_preserve_locked_slots_without_pending_label(tmp_path):
    from bearing_agent_system.reply_guard import format_field
    service = DesignBriefService(SQLiteDesignBriefStore(tmp_path / 'brief.db'))
    text = '内圈曲率0.52，外圈曲率0.54'
    tools = TurnTools(service, 's', 't', text)
    result = tools._run('update_design_brief', dict(operation='set', changes=[
        dict(path='optimization_slots.fi', value=dict(mode='locked', value=0.52),
             evidence_span='内圈曲率0.52'),
        dict(path='optimization_slots.fo', value=dict(mode='locked', value=0.54),
             evidence_span='外圈曲率0.54')]))
    assert result['ok']
    assert service.get_brief('s')[0].optimization_slots.fi.value == 0.52
    rendered = format_field('optimization_slots.fi', {'mode': 'locked', 'value': 0.52})
    assert '待确认' not in rendered

def test_launch_receipt_does_not_manufacture_repair_writes(tmp_path):
    from langchain_core.messages import AIMessage
    from test_pr02_conversation import ScriptedChatModel, action

    from bearing_agent_system.conversation import ConversationAgent
    from bearing_agent_system.conversation_store import ConversationStore
    service = DesignBriefService(SQLiteDesignBriefStore(tmp_path / 'chat.db'))
    model = ScriptedChatModel(replies=[
        action('request_design_run', {'evidence_span': '开始计算'}),
        AIMessage(content='已保存的需求将交给设计流程。')])
    agent = ConversationAgent(service, ConversationStore(tmp_path / 'chat.db'), model)
    turn = agent.respond('s', '开始计算')
    assert turn.error_type is None
    assert [t['name'] for t in turn.tool_trace] == ['request_design_run']
    assert model.calls == 2
    assert service.get_brief('s')[1] == 0
