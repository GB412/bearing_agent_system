"""Existing numerical search adapter and algorithm-neutral completed/stage summary."""
import json
from collections import Counter
from pathlib import Path

from .design_agent import load_candidate_pool
from .dgb_direct_search import limits_for, optimize, write_json


def summarize_run(directory, *, limits, budget, error=None):
    """Read existing receipts once; never evaluate a candidate or duplicate constraints."""
    root = Path(directory)
    counts = Counter({key: 0 for key in ("evaluated", "usable", "feasible", "solver_anomalies",
                                        "convergence_unknown", "power_exceeded", "stress_exceeded")})
    first = best = None
    receipts = root / 'evaluations.jsonl'
    if receipts.exists():
        with receipts.open(encoding='utf-8') as stream:
            for line in stream:
                row = json.loads(line)
                counts['evaluated'] += 1
                counts['usable'] += bool(row['usable'])
                counts['feasible'] += bool(row['two_pass'])
                counts['solver_anomalies'] += not row['usable']
                counts['convergence_unknown'] += row.get('convergence') == 'UNKNOWN'
                if row['usable']:
                    for name, field in (('power_exceeded', 'power_margin_W'),
                                        ('stress_exceeded', 'stress_margin_MPa')):
                        counts[name] += row[field] < 0
                if row['two_pass']:
                    first = row['power_W'] if first is None else first
                    best = row['power_W'] if best is None else min(best, row['power_W'])
    choices_path = root / 'shortlist.json'
    choices = json.loads(choices_path.read_text(encoding='utf-8')) if choices_path.exists() else []
    result_path = root / 'result.json'
    result = json.loads(result_path.read_text(encoding='utf-8')) if result_path.exists() else {}
    size = result.get('grid_size')
    termination = ('ERROR' if error else result.get('stop_reason')) or (
        'BUDGET_EXHAUSTED' if counts['evaluated'] >= budget else
        'CONFIGURED_SPACE_EXHAUSTED' if size is not None and counts['evaluated'] >= size
        else 'SEARCH_STOPPED')
    return dict(schema_version='OptimizationSummary/v1', phase='final',
                candidate_space_size=size, termination_reason=termination,
                run_directory=str(root.resolve()),
                status='COMPLETED' if error is None else 'FAILED_WITH_EVIDENCE', error=error,
                counts=dict(counts), feasible_ratio=counts['feasible'] / counts['evaluated']
                if counts['evaluated'] else 0.0,
                budget=budget, budget_exhausted=counts['evaluated'] >= budget,
                improvement=dict(first_feasible_power_W=first, best_feasible_power_W=best,
                                 reduction_W=first-best if first is not None else None),
                limits=limits, candidates=choices,
                history={name: str((root / name).resolve()) for name in
                         ('evaluations.jsonl', 'rounds.json', 'neighbor_review.json', 'result.json')
                         if (root / name).exists()})


class OptimizationAgent:
    def run(self, brief, config, *, pool_directory, resources, reference_data, output_dir,
            on_progress=None):
        if Path(output_dir).exists():
            raise FileExistsError(output_dir)
        error = None
        try:
            optimize(brief, config, resources=resources, reference_data=reference_data,
                     output_dir=output_dir, candidate_pool=load_candidate_pool(pool_directory),
                     **({"on_progress": on_progress} if on_progress else {}))
        except Exception as exc:
            error = f'{type(exc).__name__}: {exc}'
        root = Path(output_dir)
        root.mkdir(parents=True, exist_ok=True)
        result = summarize_run(root, limits=limits_for(brief, config), budget=config.budget,
                               error=error)
        write_json(root / 'optimization_summary.json', result)
        return result
