"""Evaluate one DGB candidate using the local RoBAS 8.11 solver on Windows."""
from __future__ import annotations

import argparse
import json
import re
from collections.abc import Mapping
from dataclasses import asdict, replace
from hashlib import sha256
from pathlib import Path
from tempfile import NamedTemporaryFile

from .models import DesignBrief
from .robas_dgb_input import (
    ORIGINAL_DGB_SHA256,
    DGBPoint,
    DGBProfile,
    PreparedData,
    build_dgb_data,
    build_dgb_point_data,
)
from .robas_results import IncompleteOutputError, ResultParseError, parse_static_results
from .robas_solver import (
    _execute_run,
    check_execution_options,
    create_run_directory,
    inspect_probe,
    prepare_replay,
    run_probe,
)

_PARSEABLE = "OUTPUT_PRESENT_UNPARSED_NOT_CONVERGENCE_PROOF"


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
            life[row["model"]] = {part: {**metric, "line": row["line"]}
                                  for part, metric in row["metrics"].items()}
    return {"rolling_element_count": parsed["rolling_element_count"],
            "total_power_loss": parsed["summary"]["total_power_loss"],
            "peak_contact_stress_mpa": peaks, "basic_life_hours": life,
            "internal_clearance": parsed["summary"]["internal_clearance"],
            "nonfinite_count": len(parsed["nonfinite_evidence"]),
            "convergence": parsed["convergence"]["status"], "engineering_approved": False}


def solve_data(*, resources: Path, input_path: Path, output_dir: Path,
               timeout_s: int = 120, candidate: Mapping | None = None,
               cache_dir: Path | None = None) -> dict:
    if cache_dir is not None:
        folder = prepare_replay(input_path, output_dir, "ball")
        return _solve_cached(resources, folder, candidate, timeout_s, cache_dir)
    report = run_probe(resources=resources, input_path=input_path, output_dir=output_dir,
                       timeout_s=timeout_s, family="ball")
    return _evaluate_report(report, candidate)


def _exit_issue(folder: Path) -> str:
    # The runner merges stdout and stderr. Code 408 alone cannot identify the array.
    log = folder / "process.log"
    if log.is_file() and not log.is_symlink():
        try:
            with log.open("rb") as stream:
                message = stream.read(65536)
        except OSError:
            message = b""
        match = re.search(
            rb"Subscript #\d+ of the array (HG1S|REMASS) has value -?\d+ which is "
            rb"(?:less than the lower|greater than the upper) bound", message, re.IGNORECASE,
        )
        if match:
            return match[1].decode("ascii").upper() + "_ARRAY_BOUNDS"
    return "UNKNOWN_SOLVER_ERROR"


def _result(report: dict, candidate: Mapping | None) -> tuple[dict, dict | None]:
    folder = Path(report["run_directory"])
    output_status = report["output_status"]
    exit_code = report["process_exit_code"]
    if exit_code is not None:
        process_status = "EXITED_ZERO" if exit_code == 0 else "EXITED_NONZERO"
    else:
        process_status = {"PROCESS_TIMEOUT": "TIMEOUT", "PROCESS_START_FAILED": "START_FAILED"
                          }.get(output_status, "NOT_EXECUTED")
    evaluation = {"run_directory": str(folder), "candidate": candidate,
                  "input_sha256": report["input"]["input_sha256"],
                  "process_exit_code": exit_code, "process_status": process_status,
                  "output_validity": ("MISSING_OR_INVALID"
                                      if output_status == "OUTPUT_ABSENT_OR_INVALID" else "UNVERIFIED"),
                  "convergence_status": "UNKNOWN", "engineering_feasibility": "UNASSESSED",
                  "exe_elapsed_seconds": report.get("elapsed_seconds"),
                  "status": output_status, "metrics": None}
    parsed = None
    if output_status == "PROCESS_NONZERO_EXIT":
        evaluation["issue_type"] = _exit_issue(folder)
    elif output_status == "OUTPUT_ABSENT_OR_INVALID":
        evaluation["issue_type"] = "OUTPUT_INCOMPLETE"
    elif output_status == _PARSEABLE:
        try:
            parsed = parse_static_results(folder, probe_report=report)
        except ResultParseError as exc:
            evaluation.update(status="OUTPUT_PARSE_FAILED", output_validity="PARSE_FAILED",
                              reason=str(exc))
            if isinstance(exc, IncompleteOutputError):
                evaluation["issue_type"] = "OUTPUT_INCOMPLETE"
        else:
            core = [parsed["summary"][key] for key in ("total_power_loss", "internal_clearance")]
            core.extend(row[side][field] for row in parsed["contacts"]
                        for side in ("outer", "inner") for field in ("load", "stress"))
            if all(item["status"] == "VALID" for item in core):
                evaluation.update(status="PARSED", output_validity="VALID_CORE",
                                  metrics=candidate_metrics(parsed))
            else:
                evaluation.update(status="OUTPUT_CORE_INVALID", output_validity="INVALID_CORE",
                                  reason="Invalid power, working clearance or contact metrics")
    if evaluation["status"] != "PARSED":
        evaluation.setdefault("issue_type", evaluation["status"])
    return evaluation, parsed


def _save_result(folder: Path, evaluation: dict, parsed: dict | None) -> dict:
    if parsed is not None:
        _write(folder / "parsed_results.json", parsed)
    _write(folder / "evaluation.json", evaluation)
    return evaluation


def _evaluate_report(report: dict, candidate: Mapping | None) -> dict:
    return _save_result(Path(report["run_directory"]), *_result(report, candidate))


def _cached_run(index: Path, identity: tuple[str, str], candidate: Mapping | None):
    """Validate and reparse the original artifacts before returning a hit."""
    try:
        folder = Path(json.loads(index.read_bytes())["run_directory"])
        report = json.loads((folder / "solver_probe_report.json").read_bytes())
        if (Path(report["run_directory"]) != folder
                or (report["input"]["input_sha256"], report["exe"]["sha256"]) != identity
                or report["output_status"] != _PARSEABLE):
            return None
        result, parsed = _result(report, candidate)
    except (ValueError, KeyError, TypeError, OSError):
        return None
    return (result, parsed) if result["status"] == "PARSED" else None


def _solve_cached(resources: Path, folder: Path, candidate: Mapping | None,
                  timeout_s: int, cache_dir: Path) -> dict:
    check_execution_options(timeout_s)
    preflight = inspect_probe(resources=resources, input_path=folder / "DATA.txt", family="ball")
    identity = (preflight["input"]["input_sha256"], preflight["exe"]["sha256"])
    # Mode and all solver settings/physical properties are serialized in DATA.
    # The isolated Mode=-1 runner has no external case files.
    key = sha256(":".join(identity).encode("ascii")).hexdigest()
    cache_dir = Path(cache_dir)
    cache_dir.mkdir(parents=True, exist_ok=True)
    index = cache_dir / (key + ".json")
    cached = _cached_run(index, identity, candidate)
    if cached is not None:
        result, parsed = cached
        result.update(cache={"status": "HIT", "key": key}, request_directory=str(folder),
                      solver_launched_for_request=False)
        return _save_result(folder, result, parsed)

    report = _execute_run(resources, folder, "ball", timeout_s)
    result, parsed = _result(report, candidate)
    result.update(cache={"status": "MISS", "key": key}, request_directory=str(folder),
                  solver_launched_for_request=report["solver_executed"])
    _save_result(folder, result, parsed)
    if (result["status"] == "PARSED"
            and (report["input"]["input_sha256"], report["exe"]["sha256"]) == identity):
        with NamedTemporaryFile(dir=cache_dir, suffix=".tmp", delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(json.dumps({"run_directory": str(folder)}).encode("utf-8"))
        try:
            temporary.replace(index)
        finally:
            temporary.unlink(missing_ok=True)
    return result


def evaluate_dgb_candidate(*, brief: DesignBrief, candidate: dict, resources: Path,
                           reference_data: Path, output_dir: Path, timeout_s: int = 120,
                           profile: DGBProfile | None = None, cache_dir: Path | None = None) -> dict:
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
    return _solve_prepared(prepared, folder, candidate, resources, timeout_s, cache_dir)


def evaluate_dgb_point(*, point: DGBPoint, resources: Path, reference_data: Path,
                       output_dir: Path, timeout_s: int = 120, cache_dir: Path | None = None) -> dict:
    """Solve a strictly sourced physical point with no dependency on DesignBrief."""
    profile = replace(
        point.profile, require_sourced_materials=True,
        reference_sha256=point.profile.reference_sha256 or ORIGINAL_DGB_SHA256,
    )
    point = replace(point, profile=profile)
    catalog = resources / "Resource"
    prepared = build_dgb_point_data(
        point=point, reference_data=reference_data, material_csv=catalog / "materialDB.csv",
        lubricant_csv=catalog / "lubricantDB.csv",
    )
    folder = create_run_directory(output_dir)
    _write(folder / "physical_point.json", asdict(point))
    return _solve_prepared(prepared, folder, point.candidate, resources, timeout_s, cache_dir)


def _solve_prepared(prepared: PreparedData, folder: Path, candidate: Mapping,
                    resources: Path, timeout_s: int, cache_dir: Path | None) -> dict:
    prepared.write(folder)
    if cache_dir is not None:
        return _solve_cached(resources, folder, candidate, timeout_s, cache_dir)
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
    parser.add_argument("--cache-dir", type=Path, help="Optional local cache for raw solver evidence")
    parser.add_argument("--free-clearance-um", type=float, help="RoBAS freeIntCls in micrometres")
    parser.add_argument("--outer-fit-um", type=float, help="Signed RoBAS raceFit1 in micrometres")
    parser.add_argument("--inner-fit-um", type=float, help="Signed RoBAS raceFit2 in micrometres")
    parser.add_argument("--shaft-material-id", help="Catalog material ID for the shaft")
    parser.add_argument("--housing-material-id", help="Catalog material ID for the housing")
    parser.add_argument("--require-sourced-materials", action="store_true",
                        help="Reject unverified CSV and inherited material records before solving")
    args = parser.parse_args(argv)
    common = dict(resources=args.resources, output_dir=args.out, timeout_s=args.timeout,
                  cache_dir=args.cache_dir)
    profile = DGBProfile(free_clearance_um=args.free_clearance_um, outer_fit_um=args.outer_fit_um,
                         inner_fit_um=args.inner_fit_um,
                         shaft_material_id=args.shaft_material_id,
                         housing_material_id=args.housing_material_id,
                         require_sourced_materials=args.require_sourced_materials)
    try:
        if args.brief:
            if not (args.candidate and args.reference_data):
                parser.error("--brief requires --candidate and --reference-data")
            choice = json.loads(args.candidate.read_bytes())
            if not isinstance(choice, dict):
                parser.error("--candidate must contain a JSON object")
            result = evaluate_dgb_candidate(
                brief=DesignBrief.model_validate_json(args.brief.read_bytes()), candidate=choice,
                reference_data=args.reference_data, profile=profile, **common)
        else:
            if args.candidate or args.reference_data:
                parser.error("--candidate and --reference-data only apply to --brief")
            if profile != DGBProfile():
                parser.error("Clearance, fit and material checks only apply to --brief")
            result = solve_data(input_path=args.input, **common)
    except (ValueError, OSError) as exc:
        parser.exit(2, f"RoBAS calculation failed: {exc}\n")
    print(json.dumps(result, ensure_ascii=False, allow_nan=False, indent=2))
    return 0 if result["status"] == "PARSED" else 1


if __name__ == "__main__":
    raise SystemExit(main())
