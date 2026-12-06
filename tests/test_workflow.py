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
    graph = DesignWorkflow(chat, supervisor, config=config, resources=resources,
                           reference_data=resources / 'Reference.txt', output_dir=tmp_path / 'runs',
                           design_agent=DesignAgent(), optimization_agent=OptimizationAgent(),
                           validation_agent=ValidationAgent(Model()))
    state = graph.respond('s', '开始计算')
    assert state['stage'] == 'finished'
    assert len(calls) == len(set(calls)) > 0
    assert state['optimization']['counts']['evaluated'] == len(calls)
    assert not state['validation']['engineering_approved']
    assert 'UNVERIFIED' in state['final_answer']
    assert 'records' not in state['design']
