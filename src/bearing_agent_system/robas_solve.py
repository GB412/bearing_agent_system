"""Evaluate one DGB candidate using the local RoBAS 8.11 solver on Windows."""
from __future__ import annotations

import argparse
import json
from collections.abc import Mapping
from dataclasses import replace
from pathlib import Path

from .models import DesignBrief
from .robas_dgb_cli import ORIGINAL_DGB_SHA256
from .robas_dgb_input import DGBProfile, build_dgb_data
from .robas_results import ResultParseError, parse_static_results
from .robas_solver import _execute_run, create_run_directory, run_probe


def _write(path: Path, obj: dict) -> None:
    path.write_text(json.dumps(obj, ensure_ascii=False, allow_nan=False, indent=2), encoding="utf-8")


def candidate_metrics(parsed: dict) -> dict:
    """Summarize printed observations; convergence and fitness are assessed separately."""
    peaks = {}
    for side in ("outer", "inner"):
        samples = [row[side]["stress"]["value"] for row in parsed["contacts"]]
        peaks[side] = max(samples) if samples and None not in samples else None
    life = {}
    for table in parsed["model_tables"]:
        if table["id"] != "basic_life":
            continue
        for row in table["rows"]:
            parts = {}
            for part, metric in row["metrics"].items():
                special = row["model"] == "IH" and metric["raw"].upper() == "9.999E+99"
                parts[part] = {**metric, "line": row["line"]}
                if special:
                    parts[part].update(status="IH_LIMIT_SPECIAL", value=None)
            life[row["model"]] = parts
    return {"rolling_element_count": parsed["rolling_element_count"],
            "total_power_loss": parsed["summary"]["total_power_loss"],
            "peak_contact_stress_mpa": peaks, "basic_life_hours": life,
            "internal_clearance": parsed["summary"]["internal_clearance"],
            "nonfinite_count": len(parsed["nonfinite_evidence"]),
            "convergence": parsed["convergence"]["status"], "engineering_approved": False}


def solve_data(*, resources: Path, input_path: Path, output_dir: Path,
               timeout_s: int = 120, candidate: Mapping | None = None) -> dict:
    report = run_probe(resources=resources, input_path=input_path, output_dir=output_dir,
                       timeout_s=timeout_s, family="ball")
    return _evaluate_report(report, candidate)


def _evaluate_report(report: dict, candidate: Mapping | None) -> dict:
    folder = Path(report["run_directory"])
    evaluation = {"run_directory": str(folder), "candidate": candidate,
                  "input_sha256": report["input"]["input_sha256"],
                  "process_exit_code": report["process_exit_code"],
                  "status": report["output_status"], "metrics": None}
    if report["output_status"] == "OUTPUT_PRESENT_UNPARSED_NOT_CONVERGENCE_PROOF":
        try:
            parsed = parse_static_results(folder, probe_report=report)
        except ResultParseError as exc:
            evaluation.update(status="OUTPUT_PARSE_FAILED", reason=str(exc))
        else:
            _write(folder / "parsed_results.json", parsed)
            evaluation.update(status="PARSED", metrics=candidate_metrics(parsed))
    _write(folder / "evaluation.json", evaluation)
    return evaluation


def evaluate_dgb_candidate(*, brief: DesignBrief, candidate: dict, resources: Path,
                           reference_data: Path, output_dir: Path, timeout_s: int = 120,
                           profile: DGBProfile | None = None) -> dict:
    catalog = resources / "Resource"
    profile = profile or DGBProfile()
    if profile.reference_sha256 is None:
        profile = replace(profile, reference_sha256=ORIGINAL_DGB_SHA256)
    prepared = build_dgb_data(brief=brief, candidate=candidate, reference_data=reference_data,
                              material_csv=catalog / "materialDB.csv",
                              lubricant_csv=catalog / "lubricantDB.csv",
                              profile=profile)
    folder = create_run_directory(output_dir)
    _write(folder / "brief.json", brief.model_dump(mode="json"))
    _write(folder / "candidate.json", candidate)
    prepared.write(folder)
    report = _execute_run(resources, folder, "ball", timeout_s)
    return _evaluate_report(report, candidate)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--brief", type=Path, help="DGBDesignBrief/v2 JSON")
    mode.add_argument("--input", type=Path, help="Replay an existing 39-row DATA.txt")
    parser.add_argument("--candidate", type=Path)
    parser.add_argument("--reference-data", type=Path)
    parser.add_argument("--resources", type=Path, default=Path("local_resources/RoBAS_Resources"),
                        help="Resource root (default: local_resources/RoBAS_Resources under cwd)")
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--timeout", type=int, default=120)
    args = parser.parse_args(argv)
    common = dict(resources=args.resources, output_dir=args.out, timeout_s=args.timeout)
    try:
        if args.brief:
            if not (args.candidate and args.reference_data):
                parser.error("--brief requires --candidate and --reference-data")
            choice = json.loads(args.candidate.read_bytes())
            if not isinstance(choice, dict):
                parser.error("--candidate must contain a JSON object")
            result = evaluate_dgb_candidate(
                brief=DesignBrief.model_validate_json(args.brief.read_bytes()), candidate=choice,
                reference_data=args.reference_data, **common)
        else:
            if args.candidate or args.reference_data:
                parser.error("--candidate and --reference-data only apply to --brief")
            result = solve_data(input_path=args.input, **common)
    except (ValueError, OSError) as exc:
        parser.exit(2, f"RoBAS calculation failed: {exc}\n")
    print(json.dumps(result, ensure_ascii=False, allow_nan=False, indent=2))
    return 0 if result["status"] == "PARSED" else 1


if __name__ == "__main__":
    raise SystemExit(main())
