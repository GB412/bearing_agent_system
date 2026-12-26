"""Run the PR-02 no-LLM engineering acceptance against the original Windows EXE."""

import argparse
import csv
import json
from hashlib import sha256
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

from bearing_agent_system.design_space import StageControl, build_route_problem, coarse_sample
from bearing_agent_system.design_task import (
    CandidateParameters,
    DesignTaskBrief,
    Interval,
    RouteConfig,
    TechnicalRoute,
)
from bearing_agent_system.engineering_evaluation import (
    PhysicalRunSettings,
    evaluate_candidate,
    evaluate_samples,
    summarize_stage,
)
from bearing_agent_system.lubrication import viscosity_ratio
from bearing_agent_system.robas_dgb_input import DGBPoint, DGBProfile
from bearing_agent_system.robas_solve import evaluate_dgb_point

ROUTES = {
    "all-steel": ("100Cr6-IBC", "100Cr6-IBC", [7830, 7830, 7830]),
    "hybrid": ("Si3N4-JTEKT", "100Cr6-IBC", [3200, 7830, 7830]),
    "m50": ("M50-VIMVAR-NOMINAL", "M50-VIMVAR-NOMINAL", [7972, 7972, 7972]),
}


def _read(path):
    return json.loads(path.read_bytes())


def _write(path, obj):
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=2, allow_nan=False) + "\n",
                    encoding="utf-8")


def _spec(lower, upper, authority, *, choices=None):
    return {"lower": lower, "upper": upper, "authority": authority,
            "source": "Hand-authored PR-02 gearbox research case", "discrete_values": choices}


def gearbox_task() -> DesignTaskBrief:
    """Editable input fixture with the authority of each fixed or selected field."""
    fixed_route = {
        "cage_material_id": "material:C45-OVAKO", "shaft_material_id": "material:C45-OVAKO",
        "housing_material_id": "material:C45-OVAKO", "lubricant_id": "lubricant:VG32",
        "inner_fit_um": 50, "outer_fit_um": 10, "room_temperature_c": 25,
    }
    nominal = {"case_id": "nominal", "radial_load_n": 5000, "axial_load_n": 1000,
               "inner_speed_rpm": 6000, "outer_speed_rpm": 0, "temperature_c": 80,
               "temperature_kind": "PRESCRIBED_SOLID",
               "basis": {"authority": "USER_FIXED", "source": "PR-01 reference operating point"}}
    return DesignTaskBrief.model_validate({
        "task_id": "pr02-gearbox-dgb",
        "envelope_specs": {
            "d_mm": _spec(50, 50, "USER_FIXED"),
            "D_mm": _spec(105, 110, "USER_SOFT_BOUND") | {
                "absolute_bounds": {"lower": 105, "upper": 110},
            },
            "B_mm": _spec(26, 28, "USER_BOUNDED"),
        },
        "internal_specs": {
            "Dw_mm": _spec(22, 22.5, "AGENT_DECIDED", choices=[22, 22.5]),
            "Z": _spec(6, 7, "AGENT_DECIDED"),
            "Dpw_mm": _spec(77, 78, "AGENT_DECIDED"),
            "fi": _spec(0.510, 0.520, "AGENT_DECIDED"), "fo": _spec(0.520, 0.530, "AGENT_DECIDED"),
            "free_clearance_um": _spec(0, 0, "USER_FIXED"),
        },
        "operating_cases": [nominal],
        "route_choices": {
            **{key: {"authority": "USER_FIXED", "allowed_values": [value],
                     "source": "Common PR-01 controlled profile"} for key, value in fixed_route.items()},
            **{key: {"authority": "AGENT_DECIDED", "source": "User-authorized research route choice"}
               for key in ("ball_material_id", "outer_ring_material_id", "inner_ring_material_id")},
        },
        "performance_requirements": {
            "user_preferences": ["Compact installation", "Lower model-estimated running power"],
            "objectives": [
                {"metric": "envelope_volume_mm3", "direction": "MIN", "scope": "ENGINEERING",
                 "preference_source": "Compact installation"},
                {"metric": "power_loss_w", "direction": "MIN", "scope": "RESEARCH",
                 "preference_source": "Lower running power"},
            ],
            "constraints": [
                {"constraint_id": "installation-od", "metric": "outside_diameter_mm", "unit": "mm",
                 "operator": "<=", "threshold": 110, "verifiable_by_robas": False,
                 "scope": "ENGINEERING", "source": "Installation envelope"},
                {"constraint_id": "model-stress-screen", "metric": "peak_contact_stress_mpa",
                 "unit": "MPa", "operator": "<=", "threshold": 3000, "verifiable_by_robas": True,
                 "scope": "RESEARCH", "source": "Demonstration numerical threshold only"},
                {"constraint_id": "bearing-thermal-limit", "metric": "steady_bearing_temperature_c",
                 "unit": "degC", "operator": "<=", "threshold": 100, "verifiable_by_robas": False,
                 "scope": "ENGINEERING", "source": "Demonstrate a requirement without solver evidence"},
            ],
        },
        "clarified_topics": ["Keep the bore and initial clearance fixed", "Use prescribed solids temperature"],
    })


def route_problem(task, route_id):
    ball, ring, _ = ROUTES[route_id]
    fixed = {name: choice.allowed_values[0] for name, choice in task.route_choices.items()
             if choice.authority == "USER_FIXED"}
    route = TechnicalRoute(
        route_id=route_id, source="Hand-authored matched material comparison",
        discrete_config=RouteConfig.model_validate(fixed | {
            "ball_material_id": f"material:{ball}",
            "outer_ring_material_id": f"material:{ring}",
            "inner_ring_material_id": f"material:{ring}",
        }),
    )
    return build_route_problem(
        task, route, recommendation_source="Hand-authored local geometry recommendation",
        omega_llm={"D_mm": Interval(lower=107, upper=110),
                   "B_mm": Interval(lower=26.75, upper=27.25),
                   "Z": Interval(lower=6, upper=6)},
        stage_control=StageControl(sample_count=3, seed=306),
    )


def _hash_file(path):
    return sha256(path.read_bytes()).hexdigest()


def _evidence_bundle(root, cases):
    manifest = {}
    with ZipFile(root / "representative_evidence.zip", "w", ZIP_DEFLATED) as bundle:
        for label, folder in cases.items():
            for name in ("DATA.txt", "OUT.txt", "process.log", "parsed_results.json",
                         "input_manifest.json", "solver_probe_report.json", "evaluation.json",
                         "physical_point.json"):
                path = folder / name
                if path.is_file():
                    key = f"{label}/{name}"
                    bundle.write(path, key)
                    manifest[key] = {"sha256": _hash_file(path), "bytes": path.stat().st_size}
    return manifest


def _old_run(path, settings, profile=None):
    brief = _read(path / "brief.json")
    dims = {k: v["value"] for k, v in brief["dimensions"].items()}
    op = {k: v["value"] for k, v in brief["operating"].items() if v is not None}
    eng = brief["engineering"]
    point = DGBPoint(
        dimensions=dims, candidate=_read(path / "candidate.json"),
        radial_load_n=op["radial_load_n"], axial_load_n=op["axial_load_n"],
        outer_speed_rpm=op["outer_speed_rpm"], inner_speed_rpm=op["inner_speed_rpm"],
        work_temperature_c=op["temperature_c"],
        ball_material_id=eng["materials"]["ball_id"]["value"],
        outer_ring_material_id=eng["materials"]["outer_ring_id"]["value"],
        inner_ring_material_id=eng["materials"]["inner_ring_id"]["value"],
        cage_material_id=eng["cage"]["material_id"]["value"],
        lubricant_id=eng["lubrication"]["lubricant_id"]["value"],
        profile=profile or DGBProfile(),
    )
    return evaluate_dgb_point(
        point=point, resources=settings.resources, reference_data=settings.reference_data,
        output_dir=settings.output_dir, timeout_s=settings.timeout_s, cache_dir=settings.cache_dir,
    )


def _research_replay(root, task, anchor, settings):
    """Reuse the real matched points to verify a declared life/power trade-off."""
    life = "life_current_lp_basic_h"
    data = task.model_dump(mode="json")
    requirement = data["performance_requirements"]
    requirement["objectives"][0] = {
        "metric": life, "direction": "MAX",
        "scope": "RESEARCH", "preference_source": "Declared Current LP basic life comparison",
    }
    requirement["constraints"] = [{
        "constraint_id": "model-minimum-life", "metric": life, "unit": "h", "operator": ">=",
        "threshold": 500, "verifiable_by_robas": True, "scope": "RESEARCH",
        "source": "Explicit model-only demonstration threshold",
    }]
    research_task = DesignTaskBrief.model_validate(data)
    results = tuple(evaluate_candidate(route_problem(research_task, route_id), anchor, settings)
                    for route_id in ROUTES)
    stage = summarize_stage(results, stage_id="research-life-power")
    assert stage.solver_launches == 0 and stage.cache_hits == len(results)
    assert all(r.qualification == "FULLY_VERIFIED_FEASIBLE" and r.objectives_complete
               and r.engineering_feasibility == "UNVERIFIED" for r in results)
    front = stage.pareto["FULLY_VERIFIED_FEASIBLE"]
    assert len(front) >= 2
    _write(root / "research-life-power.json", stage.model_dump(mode="json"))

    requirement["constraints"][0]["threshold"] = 10_000
    restricted = route_problem(DesignTaskBrief.model_validate(data), "all-steel")
    shortfall = evaluate_candidate(restricted, anchor, settings)
    assert shortfall.check_states == {"model-minimum-life": "FAIL"}
    assert shortfall.qualification == "INFEASIBLE" and shortfall.engineering_feasibility == "UNVERIFIED"
    assert [case.state for case in shortfall.cases] == ["EVALUATED"]
    assert shortfall.cases[0].cache_status == "HIT"
    _write(root / "research-life-shortfall.json", shortfall.model_dump(mode="json"))
    return {
        "metric": life, "research_limit_h": 500, "cache_hits": stage.cache_hits + 1,
        "cohort": {r.route_id: {"life_h": r.objectives[0].value,
                                "power_w": r.objectives[1].value,
                                "qualification": r.qualification,
                                "engineering_feasibility": r.engineering_feasibility,
                                "pareto": r.candidate_id in front}
                   for r in results},
        "shortfall": {"threshold_h": 10_000, "observed_h": shortfall.cases[0].checks[0].observed,
                      "state": shortfall.check_states["model-minimum-life"]},
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("resources", "reference-data", "legacy-baseline", "legacy-sourced", "out"):
        parser.add_argument(f"--{name}", type=Path, required=True)
    args = parser.parse_args()
    root = args.out.resolve()
    root.mkdir(parents=True, exist_ok=False)
    settings = PhysicalRunSettings(args.resources.resolve(), args.reference_data.resolve(),
                                   root / "runs", root / "cache", timeout_s=40)
    task = gearbox_task()
    _write(root / "task.json", task.model_dump(mode="json"))
    results, controls, evidence_files = [], {}, {}
    anchor = CandidateParameters.model_validate(
        {"d_mm": 50, "D_mm": 110, "B_mm": 27, "free_clearance_um": 0}
        | _read(args.legacy_baseline / "candidate.json")
    )
    stock = _old_run(args.legacy_baseline, settings)
    stock_folder = Path(stock["run_directory"])
    for name in ("DATA.txt", "OUT.txt"):
        assert _hash_file(stock_folder / name) == _hash_file(args.legacy_baseline / name), name
    evidence_files["legacy-baseline"] = stock_folder

    for route_id, (_, _, expected_density) in ROUTES.items():
        problem = route_problem(task, route_id)
        baseline = evaluate_candidate(problem, anchor, settings)
        nominal = baseline.cases[0]
        assert nominal.run_directory, nominal
        folder = Path(nominal.run_directory)
        evidence_files[f"{route_id}-nominal"] = folder
        _write(root / f"control-{route_id}.json", baseline.model_dump(mode="json"))
        assert nominal.state == "EVALUATED" and nominal.process_exit_code == 0, nominal
        assert nominal.convergence_status == "UNKNOWN"
        assert baseline.engineering_feasibility == "UNVERIFIED"
        manifest = _read(folder / "input_manifest.json")
        assert len(manifest["material_sources_by_record"]) == 6
        assert all(m["status"] == "SOURCED_NOMINAL"
                   for m in manifest["material_sources_by_record"].values())
        density = next(line for line in (folder / "OUT.txt").read_text(encoding="utf-8").splitlines()
                       if line.lstrip().startswith("DENSITY "))
        echoed = [float(token.rstrip("^")) for token in density.split()[-6:]]
        assert echoed == expected_density + [7800] * 3, echoed
        parsed = _read(folder / "parsed_results.json")
        assert parsed["summary"]["rolling_contact_lubricant_model"]["value"] == "MIL-L-7808"
        assert manifest["lubricant_data_fields"] == ["rec 10.6.pocVis", "rec 10.6.gsVis"]
        controls[route_id] = {
            "density_echo_kg_m3": echoed, "exit_code": nominal.process_exit_code,
            "output_validity": nominal.output_validity, "convergence": nominal.convergence_status,
            "engineering_feasibility": baseline.engineering_feasibility,
            "data_sha256": _hash_file(folder / "DATA.txt"), "out_sha256": _hash_file(folder / "OUT.txt"),
            "metrics": {name: metric.model_dump(mode="json") for name, metric in nominal.metrics.items()},
            "run": folder.relative_to(root).as_posix(),
        }
        batch = coarse_sample(problem)
        stage = evaluate_samples(problem, batch, settings, stage_id=f"coarse-{route_id}")
        _write(root / f"problem-{route_id}.json", problem.model_dump(mode="json"))
        _write(root / f"samples-{route_id}.json", batch.model_dump(mode="json"))
        _write(root / f"stage-{route_id}.json", stage.model_dump(mode="json"))
        assert len(stage.candidates) == problem.stage_control.sample_count
        assert any(all(case.state == "EVALUATED" for case in item.cases) for item in stage.candidates)
        results.extend(stage.candidates)
    combined = summarize_stage(tuple(results), stage_id="pr02-multi-route")
    assert combined.pareto["CONDITIONALLY_FEASIBLE"]
    _write(root / "stage-all.json", combined.model_dump(mode="json"))
    research = _research_replay(root, task, anchor, settings)

    sourced = "material:C45-OVAKO"
    replay = _old_run(args.legacy_sourced, settings, DGBProfile(
        shaft_material_id=sourced, housing_material_id=sourced, free_clearance_um=0,
        outer_fit_um=10, inner_fit_um=50, require_sourced_materials=True,
    ))
    request = Path(replay["request_directory"])
    evidence_files["cross-entry-cache-hit"] = request
    assert replay["cache"]["status"] == "HIT" and not replay["solver_launched_for_request"]
    assert (request / "DATA.txt").read_bytes() == (evidence_files["all-steel-nominal"] / "DATA.txt").read_bytes()
    assert not (request / "process.log").exists()

    failures = []
    for attempt in range(2):
        failed = _old_run(args.legacy_baseline, settings, DGBProfile(free_clearance_um=25))
        folder = Path(failed["run_directory"])
        evidence_files[f"legacy-408-{attempt + 1}"] = folder
        assert failed["process_exit_code"] == 408 and failed["metrics"] is None
        assert failed["cache"]["status"] == "MISS" and failed["solver_launched_for_request"]
        assert b"severe (408)" in (folder / "process.log").read_bytes()
        failures.append({"exit_code": 408, "cache": "MISS", "run": folder.relative_to(root).as_posix()})
    assert failures[0]["run"] != failures[1]["run"]

    constraint = {"constraint_id": "test-short-circuit", "metric": "power_loss_w", "unit": "W",
                  "operator": "<=", "threshold": 1, "verifiable_by_robas": True,
                  "scope": "RESEARCH", "source": "Deliberately low threshold to test short-circuit"}
    data = task.model_dump(mode="json")
    data["performance_requirements"]["constraints"].append(constraint)
    restricted = route_problem(DesignTaskBrief.model_validate(data), "all-steel")
    short = evaluate_candidate(restricted, anchor, settings)
    assert [case.state for case in short.cases] == ["EVALUATED"]
    assert short.cases[0].cache_status == "HIT" and short.qualification == "INFEASIBLE"
    assert short.engineering_feasibility == "UNVERIFIED"
    _write(root / "short-circuit.json", short.model_dump(mode="json"))

    with (settings.resources / "Resource" / "lubricantDB.csv").open(encoding="utf-8-sig") as stream:
        vg32 = next(record for record in csv.DictReader(stream) if record["oilName"] == "VG32")
    viscosity_args = {"inner_speed_rpm": 6000, "outer_speed_rpm": 0, "work_temperature_c": 80,
                      "pitch_diameter_mm": 74, "bore_mm": 50, "outside_mm": 110, "oil_record": vg32}
    pitch = viscosity_ratio(**viscosity_args)
    mean = viscosity_ratio(**viscosity_args, diameter_basis="MEAN")
    assert abs(pitch["kappa"] - 1.303) < 0.001 and abs(mean["kappa"] - 1.355) < 0.001
    evidence = _evidence_bundle(root, evidence_files)
    receipt = _read(evidence_files["all-steel-nominal"] / "solver_probe_report.json")
    _write(root / "acceptance.json", {
        "passed": True, "solver_exe_sha256": receipt["exe"]["sha256"],
        "reference_sha256": _hash_file(args.reference_data),
        "controlled_routes": controls, "kappa": {"pitch": pitch, "mean": mean},
        "coarse": {"candidates": len(results), "solver_launches": combined.solver_launches,
                   "cache_hits": combined.cache_hits, "qualifications": combined.qualifications,
                   "calculation_issues": combined.calculation_issues, "pareto": combined.pareto},
        "cross_entry": {"cache": "HIT", "data_sha256": replay["input_sha256"],
                        "request": request.relative_to(root).as_posix()},
        "legacy_408": failures, "legacy_baseline_byte_hash_match": True,
        "short_circuit": [case.state for case in short.cases],
        "research_replay": research,
        "evidence": evidence, "evidence_archive_sha256": _hash_file(root / "representative_evidence.zip"),
    })
    print(root / "acceptance.json")


if __name__ == "__main__":
    main()
