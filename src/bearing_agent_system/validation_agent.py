"""Evidence-owned final checks plus independent LLM engineering interpretation."""
import json
import math
from pathlib import Path

from pydantic import BaseModel, ConfigDict

from .dgb_direct_search import write_json

VALIDATION_PROMPT = """You are the DGB Validation Agent. Analyze only the supplied numerical evidence.
Discuss feasible counts/ratio, limiting constraints (exceedance counts may overlap), improvement,
solver anomalies, final candidate metrics and unverified issues. reduction_W compares first feasible
observation to best observed, not a baseline design or proof of optimum. Do not recompute candidates,
invent thresholds, alter parameters or declare engineering approval. UNKNOWN convergence and
prescribed temperature are unverified. A numerical threshold pass is only partial evidence.
If termination_reason is CONFIGURED_SPACE_EXHAUSTED, all configured candidates were evaluated;
unspent budget does not imply missing samples. Changing locked parameters/ranges requires a new
user-approved design; never imply automatic expansion.
Use Chinese. Give concrete observations and recommendations tied to evidence. No new calculations."""


class EngineeringAnalysis(BaseModel):
    model_config = ConfigDict(extra='forbid')
    assessment: str
    observations: list[str]
    recommendations: list[str]


def validation_evidence(summary):
    candidates = summary['candidates']
    incomplete = [c.get('candidate_id') for c in candidates if not all(
        isinstance(c.get(k), (int, float)) and math.isfinite(c[k])
        for k in ('power_W', 'stress_MPa', 'power_margin_W', 'stress_margin_MPa'))]
    failed = [c.get('candidate_id') for c in candidates if not c.get('two_pass')]
    status = ('INVALID_FINAL_EVIDENCE' if incomplete or failed else
              'NUMERICAL_THRESHOLDS_MET_UNVERIFIED' if candidates else
              'NO_SUPPORTED_RECOMMENDATION' if summary['counts'].get('feasible', 0) else
              'NO_FEASIBLE_RESULT' if summary["counts"].get("evaluated", 0) else
              'NO_COMPUTED_RESULT')
    limits = ['Engineering approval, manufacturing and material availability are UNVERIFIED.',
              'Parsed output and numerical thresholds do not prove solver convergence.',
              'Neighborhood evidence applies only to the sampled feasible grid.']
    if summary['limits'].get('max_bearing_temperature_c') is not None:
        limits.append('Temperature ceiling is UNKNOWN_PRESCRIBED; thermal constraint unverified.')
    return dict(status=status, engineering_approved=False, incomplete_candidates=incomplete,
                failed_candidates=failed, limitations=limits, optimization=summary)


class ValidationAgent:
    def __init__(self, model):
        self.analyst = model.with_structured_output(EngineeringAnalysis, method='function_calling')

    def run(self, summary, *, output_dir):
        evidence = validation_evidence(summary)
        try:
            analysis = EngineeringAnalysis.model_validate(self.analyst.invoke([
                {'role': 'system', 'content': VALIDATION_PROMPT},
                {'role': 'user', 'content': json.dumps(evidence, ensure_ascii=False)},
            ])).model_dump()
            analysis_status = 'COMPLETED'
        except Exception as exc:
            analysis = {'assessment': f'LLM analysis unavailable: {type(exc).__name__}',
                        'observations': [], 'recommendations': []}
            analysis_status = 'UNAVAILABLE'
        report = dict(evidence=evidence, analysis_status=analysis_status, analysis=analysis)
        root = Path(output_dir)
        root.mkdir(parents=True, exist_ok=True)
        write_json(root / 'validation.json', report)
        lines = ['# DGB validation', '', f"Evidence status: {evidence['status']}",
                 f'Analysis status: {analysis_status}', '', analysis['assessment'], '',
                 *[f'- {x}' for x in analysis['observations']], '',
                 *[f'- {x}' for x in analysis['recommendations']], '',
                 *[f'- {x}' for x in evidence['limitations']], '',
                 f"Numerical history: {summary['run_directory']}"]
        (root / 'validation.md').write_text('\n'.join(lines) + '\n', encoding='utf-8')
        return dict(status=evidence['status'], analysis_status=analysis_status,
                    engineering_approved=False, report_path=str((root / 'validation.json').resolve()),
                    markdown_path=str((root / 'validation.md').resolve()),
                    limitations=evidence['limitations'], analysis=analysis)
