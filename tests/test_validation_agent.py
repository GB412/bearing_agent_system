import json

from bearing_agent_system.optimization_agent import summarize_run
from bearing_agent_system.validation_agent import EngineeringAnalysis, ValidationAgent


def result(tmp_path):
    rows = [dict(candidate_id=str(i), usable=True, two_pass=i != 1,
                 power_W=p, stress_MPa=700, power_margin_W=40-p, stress_margin_MPa=90,
                 convergence='UNKNOWN') for i, p in enumerate((30, 45, 25))]
    (tmp_path / 'evaluations.jsonl').write_text('\n'.join(map(json.dumps, rows)))
    (tmp_path / 'shortlist.json').write_text(json.dumps([rows[-1]]))
    return summarize_run(tmp_path, limits={'power_loss': 40, 'max_contact_stress': 790,
                                          'max_bearing_temperature_c': 100}, budget=3)


def test_summary_reads_existing_evidence_and_improvement(tmp_path):
    summary = result(tmp_path)
    assert summary['counts']['feasible'] == 2
    assert summary['feasible_ratio'] == 2/3
    assert summary['counts']['power_exceeded'] == 1
    assert summary['improvement']['reduction_W'] == 5
    assert summary['budget_exhausted']


class Model:
    def with_structured_output(self, schema, **kw):
        assert schema is EngineeringAnalysis
        return self

    def invoke(self, messages):
        assert 'No new calculations' in messages[0]['content']
        assert 'power_exceeded' in messages[1]['content']
        return dict(assessment='功耗有改善，温度未验证。', observations=['2/3 可行'],
                    recommendations=['审查收敛证据'])


def test_validation_llm_and_immutable_evidence(tmp_path):
    report = ValidationAgent(Model()).run(result(tmp_path), output_dir=tmp_path / 'validation')
    assert report['status'] == 'NUMERICAL_THRESHOLDS_MET_UNVERIFIED'
    assert report['analysis_status'] == 'COMPLETED'
    assert not report['engineering_approved']
    assert any('temperature' in x.lower() for x in report['limitations'])


def test_failed_llm_retains_deterministic_report(tmp_path):
    class Failed(Model):
        def invoke(self, messages):
            raise RuntimeError('no API')
    summary = result(tmp_path)
    summary['candidates'] = []
    report = ValidationAgent(Failed()).run(summary, output_dir=tmp_path / 'validation')
    assert report['status'] == 'NO_SUPPORTED_RECOMMENDATION'
    assert report['analysis_status'] == 'UNAVAILABLE'


def test_empty_failed_optimization_can_be_validated(tmp_path):
    summary = summarize_run(tmp_path, limits={}, budget=5, error='solver unavailable')
    report = ValidationAgent(Model()).run(summary, output_dir=tmp_path / 'validation')
    assert report['status'] == 'NO_COMPUTED_RESULT'


def test_invalid_final_metrics_cannot_be_promoted(tmp_path):
    from bearing_agent_system.validation_agent import validation_evidence
    summary = result(tmp_path)
    summary['candidates'][0]['stress_MPa'] = None
    evidence = validation_evidence(summary)
    assert evidence['status'] == 'INVALID_FINAL_EVIDENCE'
    assert evidence['incomplete_candidates']

def test_all_infeasible_is_distinct_from_no_computation(tmp_path):
    summary = summarize_run(tmp_path, limits={}, budget=3)
    summary['counts']['evaluated'] = 3
    summary['counts']['feasible'] = 0
    from bearing_agent_system.validation_agent import validation_evidence
    assert validation_evidence(summary)['status'] == 'NO_FEASIBLE_RESULT'


def test_configured_grid_exhaustion_is_not_unused_budget_failure(tmp_path):
    (tmp_path / 'result.json').write_text(json.dumps({'grid_size': 0}))
    summary = summarize_run(tmp_path, limits={}, budget=8)
    assert summary['termination_reason'] == 'CONFIGURED_SPACE_EXHAUSTED'
    assert summary['candidate_space_size'] == 0
