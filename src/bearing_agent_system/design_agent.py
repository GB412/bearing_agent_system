"""Deterministic Design Agent; full candidate data stays outside graph state."""
import json
from pathlib import Path

from .dgb_direct_search import write_json
from .dgb_prescreen import build_dgb_candidate_pool
from .progress import emit_progress


class DesignAgent:
    def run(self, brief, config, *, ball_catalog, output_dir, on_progress=None):
        root = Path(output_dir)
        root.mkdir(parents=True, exist_ok=False)
        write_json(root / 'brief.json', brief.model_dump(mode='json'))
        records, report = build_dgb_candidate_pool(brief, config, ball_catalog, full_grid=True)
        emit_progress(on_progress, "message", message=(
            f"几何预筛结束：{len(records)} 个候选；正在保存完整候选池。"))
        write_json(root / 'prescreen.json', report)
        with (root / 'candidates.jsonl').open('w', encoding='utf-8') as stream:
            for row in records:
                stream.write(json.dumps(row, ensure_ascii=False, allow_nan=False) + '\n')
        status = ('EMPTY' if not records else
                  'READY' if report['stop_reason'] == 'SPACE_EXHAUSTED' else 'TRUNCATED')
        return dict(status=status, pool_directory=str(root.resolve()),
                    count=len(records), stop_reason=report['stop_reason'],
                    report_path=str((root / 'prescreen.json').resolve()))


def load_candidate_pool(directory):
    root = Path(directory)
    with (root / 'candidates.jsonl').open(encoding='utf-8') as stream:
        records = [json.loads(line) for line in stream if line.strip()]
    return records, json.loads((root / 'prescreen.json').read_text(encoding='utf-8'))
