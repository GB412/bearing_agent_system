"""Reproduce the PR-01 checks with the original Windows executable and a saved baseline."""
import argparse
import json
import subprocess
import sys
from hashlib import sha256
from pathlib import Path


def read(path):
    return json.loads(path.read_bytes())


def write(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for path in ("baseline", "resources", "reference-data", "out"):
        parser.add_argument("--" + path, required=True, type=Path)
    args = parser.parse_args()
    baseline = args.baseline.resolve()
    root = args.out.resolve()
    root.mkdir(parents=True, exist_ok=False)
    cache = root / "cache"
    common = ["--resources", str(args.resources.resolve()), "--reference-data",
              str(args.reference_data.resolve()), "--timeout", "30"]
    candidate = read(baseline / "candidate.json")
    runs = {}

    def run(name, *, brief_changes=None, candidate_changes=None, profile=(), expected_exit=0):
        folder = root / name
        folder.mkdir()
        case = read(baseline / "brief.json")
        for path, value in (brief_changes or {}).items():
            section = case
            for part in path.split("."):
                section = section[part]
            section["value"] = value
            section["source"] = {"kind": "system", "ref": "PR-01 controlled test case"}
        write(folder / "brief.json", case)
        write(folder / "candidate.json", candidate | (candidate_changes or {}))
        command = [sys.executable, "-X", "utf8", "-B", "-m", "bearing_agent_system.robas_solve",
                   "--brief", str(folder / "brief.json"), "--candidate", str(folder / "candidate.json"),
                   "--out", str(folder), "--cache-dir", str(cache), *common, *profile]
        process = subprocess.run(command, capture_output=True, check=False, timeout=60)
        (folder / "cli_stdout.json").write_bytes(process.stdout)
        (folder / "cli_stderr.txt").write_bytes(process.stderr)
        assert process.returncode == expected_exit, (name, process.stderr, process.stdout[:400])
        if expected_exit == 2:
            reason = process.stderr.decode("utf-8")
            assert "Sourced materials required for every component" in reason
            assert "LEGACY_UNVERIFIED" in reason and "INHERITED_UNVERIFIED" in reason
            assert not process.stdout and not list(folder.glob("run-*"))
            runs[name] = {"command": command, "cli_exit": process.returncode, "reason": reason,
                          "solver_launched_for_request": False}
            return
        result = json.loads(process.stdout)
        receipt = read(Path(result["run_directory"]) / "solver_probe_report.json")
        runs[name] = {"command": command, "cli_exit": process.returncode, "result": result,
                      "exe_sha256": receipt["exe"]["sha256"]}
        write(root / "acceptance.json", {"baseline": str(baseline), "runs": runs, "passed": False})
        assert result["convergence_status"] == "UNKNOWN"
        assert result["engineering_feasibility"] == "UNASSESSED"
        assert result["output_validity"] == ("VALID_CORE" if expected_exit == 0 else "UNVERIFIED")
        assert (Path(result["run_directory"]) / "process.log").is_file()
        return result

    base = run("baseline")
    again = run("repeat")
    assert base["cache"]["status"] == "MISS" and base["solver_launched_for_request"]
    assert again["cache"]["status"] == "HIT" and not again["solver_launched_for_request"]
    assert again["run_directory"] == base["run_directory"]
    assert again["request_directory"] != base["request_directory"]
    assert not (Path(again["request_directory"]) / "process.log").exists()
    directory = Path(base["run_directory"])
    for name in ("DATA.txt", "OUT.txt"):
        assert sha256((directory / name).read_bytes()).digest() == sha256(
            (baseline / name).read_bytes()).digest(), name
    parsed = read(directory / "parsed_results.json")
    observations = parsed["summary"]
    assert len(parsed["contacts"]) == candidate["Z"]
    assert observations["total_power_loss"]["value"] == 23.23
    assert observations["internal_clearance"]["value"] == -0.0001123
    assert observations["churning_loss_fraction"]["value"] == 0.0
    assert observations["rolling_contact_lubricant_model"]["value"] == "MIL-L-7808"
    assert observations["film_ratio_at_heaviest_loaded_element"]["metrics"]["inner_race"]["value"] == 1.59
    assert base["metrics"]["basic_life_hours"]["IH"]["bearing"]["status"] == "IH_LIMIT_SPECIAL"
    assert base["metrics"]["basic_life_hours"]["Current LP"]["bearing"]["value"] == 2.123e7
    assert base["metrics"]["basic_life_hours"]["GZ"]["bearing"]["value"] == 4.992e7
    first_ball = parsed["contacts"][0]
    assert first_ball["inner"]["film_temperature"]["value"] == 80.15
    assert first_ball["outer"]["outer_contact_edge_depth"]["value"] == 0.003196
    assert first_ball["inner"]["outer_contact_edge_depth"]["value"] == 0.003067
    assert first_ball["outer"]["inner_contact_edge_chord"]["value"] == -0.003432

    bearing_steel = {f"engineering.materials.{part}_id": "material:100Cr6-IBC"
                     for part in ("inner_ring", "outer_ring", "ball")}
    for name, changes, geom in (
        ("radial_5500n", {"operating.radial_load_n": 5500}, None),
        ("speed_6600rpm", {"operating.inner_speed_rpm": 6600}, None),
        ("pitch_76mm", None, {"Dpw_mm": 76}),
        ("oil_VG46", {"engineering.lubrication.lubricant_id": "lubricant:VG46"}, None),
        ("ibc_100cr6", bearing_steel, None),
    ):
        result = run(name, brief_changes=changes, candidate_changes=geom)
        assert result["input_sha256"] != base["input_sha256"] and result["solver_launched_for_request"]
    oil_dir = Path(runs["oil_VG46"]["result"]["run_directory"])
    oil_manifest = read(oil_dir / "input_manifest.json")
    assert oil_manifest["lubricant_data_fields"] == ["rec 10.6.pocVis", "rec 10.6.gsVis"]
    rolling_model = read(oil_dir / "parsed_results.json")["summary"]["rolling_contact_lubricant_model"]
    assert rolling_model["value"] == observations["rolling_contact_lubricant_model"]["value"]
    material_dir = Path(runs["ibc_100cr6"]["result"]["run_directory"])
    materials = read(material_dir / "input_manifest.json")["material_sources_by_record"]
    assert materials["rec 8.1"]["status"] == "SOURCED_NOMINAL"
    assert materials["rec 8.5"]["status"] == "LEGACY_UNVERIFIED"
    assert materials["rec 8.3"]["status"] == "INHERITED_UNVERIFIED"
    # This request would otherwise hit the already populated baseline cache.
    run("sourced_policy_refuses_legacy", profile=("--require-sourced-materials",), expected_exit=2)
    steel = "material:C45-OVAKO"
    research = run(
        "sourced_research",
        brief_changes=bearing_steel | {"engineering.cage.material_id": steel},
        profile=("--require-sourced-materials", "--shaft-material-id", steel,
                 "--housing-material-id", steel),
    )
    assert research["solver_launched_for_request"]
    research_dir = Path(research["run_directory"])
    manifest = read(research_dir / "input_manifest.json")
    assert manifest["material_use"] == "SOURCED_NOMINAL_ONLY"
    assert not manifest["inherited_material_records"]
    assert len(manifest["material_sources_by_record"]) == 6
    assert all(m["status"] == "SOURCED_NOMINAL"
               for m in manifest["material_sources_by_record"].values())
    lines = (research_dir / "OUT.txt").read_text(encoding="utf-8").splitlines()
    density = next(line for line in lines if line.lstrip().startswith("DENSITY "))
    assert [float(token.rstrip("^")) for token in density.split()[-6:]] == [7830] * 3 + [7800] * 3

    for field, value, output_um in (("free-clearance", 5, -107.3),
                                    ("outer-fit", 0, -104.6), ("inner-fit", 0, -112.3)):
        result = run(field, profile=(f"--{field}-um", str(value)))
        info = read(Path(result["run_directory"]) / "input_manifest.json")
        selection = info["fit_and_clearance_inputs"][field.replace("-", "_")]
        assert selection["value"] == value / 1e6 and selection["source"] == "explicit_profile"
        assert round(result["metrics"]["internal_clearance"]["value"] * 1e6, 1) == output_um

    for name in ("clearance_408", "clearance_408_retry"):
        result = run(name, profile=("--free-clearance-um", "25"), expected_exit=1)
        assert result["process_exit_code"] == 408 and result["metrics"] is None
        assert result["cache"]["status"] == "MISS" and result["solver_launched_for_request"]
        failed = Path(result["run_directory"])
        assert (failed / "OUT.txt").stat().st_size > 0
        assert b"severe (408)" in (failed / "process.log").read_bytes()

    write(root / "acceptance.json", {"baseline": str(baseline), "runs": runs, "passed": True})
    print(root / "acceptance.json")


if __name__ == "__main__":
    main()
