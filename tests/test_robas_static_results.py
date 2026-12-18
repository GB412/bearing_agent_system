"""Portable parser checks and independent local Windows result goldens."""
import hashlib
import json

import pytest

from bearing_agent_system.robas_dgb_input import BUILTIN_LAYOUT as BALL_FIELDS
from bearing_agent_system.robas_results import ResultParseError, parse_static_results

CONTACT_KEYS = ("angle", "deflection", "load", "stress")
CONTACT_UNITS = ("deg", "mm", "N", "MPa")


def _hash(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


@pytest.fixture
def run(tmp_path):
    data = []
    for i, (label, fields) in enumerate(BALL_FIELDS):
        values = ["1"] * len(fields)
        if i == 0:
            values[0] = "-1"
        if i in (3, 4):
            values = ["'test'"] * len(fields)
        if i == 6:
            values[-1] = "0"
        if i == 5:
            values[2] = "2"
        data.append(",".join([f"'{label}'", *values]))
    (tmp_path / "DATA.txt").write_bytes(("\r\n".join(data) + "\r\n").encode())
    out = """\f
    Listing of input data records
    rec 1    -1  1  0  0  1  1  1  1  1  0  1  100  5  5
    rec 3.2   1  1  2  1  0  0  0  0  0  0  0  0
    Version (RoBAS 8.11)
    AT INF SLIP
    Race Angular Velocities Relative Race Displacements Stiffness Stiffness Stiffness
    Outer Inner x y z XX YY ZZ
    (rpm) (rpm) (m) (m) (m) (n/m) (n/m) (n/m)

    1. 0 1200 2.1E-4 0 6.1E-7 3E+7 4E+7 5E+7

    RE ....Contact Angle.... ...Contact Deflection  ....Contact Load..... ...Contact Stress........Race Flexing.....
    no (deg) (m) (n) (Pa) (m)
    Outer Race Inner Race Outer Race Inner Race Outer Race Inner Race Outer Race Inner Race Outer Race Inner Race

    1 12 18 1.23456E-5 3.125E-5 126 74 2.3E+8 1.6E+8 0 0
    2 10 20 0 0 0 0 0 0 0 0

    Internal Clearance (m) -2.4E-5
    Int ORace 0 0 0 0 0 0 Total Power Loss (W) 9.5E+1
    .....................Time Average Parameters.....................
    Step Time Outer Race Inner Race Power RE Orbital Cage Omega Cage Whirl Cage Average RE
    no Rotation Rotation Loss Vel Ratio Ratio Ratio Wear Rate Excursion
    (s) (rev) (rev) (W) (m**3/s) (m)

    0 0 0 0 95 0 0 0 0 0
"""
    (tmp_path / "OUT.txt").write_bytes(out.replace("\n", "\r\n").encode())
    return tmp_path


def _replace_out(run, old, new):
    path = run / "OUT.txt"
    raw = path.read_bytes()
    assert old.encode() in raw
    path.write_bytes(raw.replace(old.encode(), new.encode(), 1))


def _probe(run, *, executed=True, code=0, status="OUTPUT_PRESENT_UNPARSED_NOT_CONVERGENCE_PROOF"):
    return {
        "schema_version": "bearing-cad.robas-solver-probe.v1", "stage": "isolated_execution",
        "input": {"family": "ball", "input_sha256": _hash(run / "DATA.txt")},
        "output_files": [{"filename": name, "sha256": _hash(run / name)}
                         for name in ("OUT.txt", "a0_Final") if (run / name).exists()],
        "solver_executed": executed, "process_exit_code": code, "output_status": status,
        "solver_converged": True,  # An unaudited report flag cannot establish convergence.
    }


def test_builtin_dgb_life_result_parser_accepts_39_rows(run):
    data = run / "DATA.txt"
    rows = data.read_bytes().splitlines()
    rows = [row for row in rows if not any(
        row.startswith(("'" + rec + "'").encode())
        for rec in ("rec 8.6.0", "rec 8.6.1", "rec 8.6.2", "rec 8.6.3")
    )]
    rows[6] = rows[6].rsplit(b",", 1)[0] + b",0"
    data.write_bytes(b"\r\n".join(rows) + b"\r\n")
    result = parse_static_results(run, family="ball")
    assert result["rolling_element_count"] == 2
    assert result["summary"]["total_power_loss"]["value"] == 95

    rows[6] = rows[6].rsplit(b",", 1)[0] + b",1"
    data.write_bytes(b"\r\n".join(rows) + b"\r\n")
    with pytest.raises(ResultParseError, match="kLifeCons=0"):
        parse_static_results(run, family="ball")


def test_parses_units_rounding_and_keeps_execution_independent(run):
    result = parse_static_results(run, family="ball")
    assert result["execution"] == {"status": "UNKNOWN", "exit_code": None}
    assert result["convergence"] == {"status": "UNKNOWN"}
    assert result["source_binding"] == {"status": "UNVERIFIED", "evidence": "LIMITED_OUT_ECHO"}
    assert result["output_status"] == "PARSED_SUPPORTED_SECTIONS"
    assert result["files"]["a0_Final"] == {"status": "MISSING"}
    assert result["files"]["OUT.txt"]["sha256"] == _hash(run / "OUT.txt")
    assert result["nonfinite_evidence"] == []  # The `AT INF SLIP` heading is text.
    row = result["contacts"][0]
    assert row["outer"]["deflection"] == {
        "unit": "mm", "raw": "1.23456E-5", "value": 0.01235, "status": "VALID",
    }
    # This converted value is already at the C# five-decimal precision.
    assert row["inner"]["deflection"]["value"] == 0.03125
    assert row["outer"]["load"]["value"] == 126
    assert row["inner"]["stress"]["value"] == pytest.approx(160)
    assert result["contacts"][1]["outer"]["load"]["value"] == 0
    assert result["stiffness_sweep"][0]["inner_speed"]["value"] == 1200
    assert result["stiffness_sweep"][0]["stiffness_zz"]["unit"] == "N/m"
    assert result["summary"]["internal_clearance"]["value"] == -2.4e-5


@pytest.mark.parametrize(("old", "new", "invalid"), [
    ("Race Angular Velocities Relative Race Displacements Stiffness Stiffness Stiffness",
     "Other output", False),
    ("(rpm) (rpm) (m) (m) (m) (n/m) (n/m) (n/m)", "(rpm) (rpm) (mm) (m) (m) (n/m) (n/m) (n/m)", True),
    ("3E+7 4E+7 5E+7", "bad 4E+7 5E+7", True),
])
def test_optional_stiffness_table_does_not_hide_core_evidence(run, old, new, invalid):
    _replace_out(run, old, new)
    result = parse_static_results(run, family="ball")
    assert result["stiffness_sweep"] == []
    assert ("stiffness_sweep_error" in result) is invalid
    assert result["summary"]["total_power_loss"]["value"] == 95
    assert result["contacts"][0]["outer"]["load"]["value"] == 126


@pytest.mark.parametrize(("executed", "code", "probe_status", "expected"), [
    (True, 0, "OUTPUT_PRESENT_UNPARSED_NOT_CONVERGENCE_PROOF", "EXITED_ZERO"),
    (True, 0, "OUTPUT_ABSENT_OR_INVALID", "EXITED_ZERO"),
    (True, 6, "PROCESS_NONZERO_EXIT", "EXITED_NONZERO"),
    (True, None, "PROCESS_TIMEOUT", "TIMEOUT"),
    (False, None, "PROCESS_START_FAILED", "START_FAILED"),
    (False, None, "NOT_EXECUTED", "NOT_EXECUTED"),
])
def test_uses_hash_bound_execution_evidence(run, executed, code, probe_status, expected):
    (run / "a0_Final").write_bytes(b"0 0.05\r\n0 1\r\n")
    result = parse_static_results(run, family="ball", probe_report=_probe(
        run, executed=executed, code=code, status=probe_status,
    ))
    assert result["execution"] == {"status": expected, "exit_code": code}
    assert result["source_binding"] == {"status": "HASH_VERIFIED", "evidence": "PROBE_REPORT_SHA256"}
    assert result["convergence"]["status"] == "UNKNOWN"
    assert result["files"]["a0_Final"]["status"] == "PRESENT_UNINTERPRETED"
    assert result["files"]["a0_Final"]["sha256"] == _hash(run / "a0_Final")


def test_probe_hash_mismatch_is_rejected(run):
    report = _probe(run)
    _replace_out(run, "2.3E+8", "2.4E+8")
    with pytest.raises(ResultParseError, match="OUT.txt SHA-256 mismatch"):
        parse_static_results(run, family="ball", probe_report=report)


def test_equal_echo_does_not_bind_modified_operating_conditions(run):
    report = _probe(run)
    data = run / "DATA.txt"
    data.write_bytes(data.read_bytes().replace(b"'rec 9.1.1',1,", b"'rec 9.1.1',1500,"))
    result = parse_static_results(run, family="ball")
    assert result["output_status"] == "PARSED_SUPPORTED_SECTIONS"
    assert result["source_binding"]["status"] == "UNVERIFIED"
    with pytest.raises(ResultParseError, match="DATA.txt family or SHA-256 mismatch"):
        parse_static_results(run, family="ball", probe_report=report)


@pytest.mark.parametrize(("executed", "code", "status"), [
    (True, 0, "PROCESS_NONZERO_EXIT"),
    (True, 0, "PROCESS_TIMEOUT"),
    (True, 3, "OUTPUT_PRESENT_UNPARSED_NOT_CONVERGENCE_PROOF"),
    (True, 3, "OUTPUT_ABSENT_OR_INVALID"),
    (True, None, "PROCESS_START_FAILED"),
    (False, None, "PROCESS_TIMEOUT"),
    (False, None, "OUTPUT_PRESENT_UNPARSED_NOT_CONVERGENCE_PROOF"),
    (False, None, "UNRECOGNIZED_STATUS"),
    (False, 1, "PROCESS_NONZERO_EXIT"),
    (True, False, "OUTPUT_ABSENT_OR_INVALID"),
    (1, 0, "OUTPUT_PRESENT_UNPARSED_NOT_CONVERGENCE_PROOF"),
])
def test_rejects_contradictory_execution_fields(run, executed, code, status):
    report = _probe(run, executed=executed, code=code, status=status)
    with pytest.raises(ResultParseError, match="inconsistent execution fields") as error:
        parse_static_results(run, family="ball", probe_report=report)
    assert error.value.filename == "solver_probe_report.json"


def test_missing_exit_code_is_distinct_from_explicit_null(run):
    report = _probe(run, executed=True, code=None, status="PROCESS_TIMEOUT")
    del report["process_exit_code"]
    with pytest.raises(ResultParseError, match="missing execution fields"):
        parse_static_results(run, family="ball", probe_report=report)


@pytest.mark.parametrize("name", ["DATA.txt", "OUT.txt"])
def test_requires_input_and_output_files(run, name):
    (run / name).unlink()
    with pytest.raises(ResultParseError, match="required file is missing") as error:
        parse_static_results(run, family="ball")
    assert error.value.filename == name


@pytest.mark.parametrize(("old", "new", "detail"), [
    ("(deg) (m) (n) (Pa) (m)", "(deg) (m) (n) (MPa) (m)", "contact units"),
    ("2 10 20 0 0 0 0 0 0 0 0", "2 10 20 0", "contact row width"),
    ("2 10 20 0 0 0 0 0 0 0 0", "", "expected 2 contact rows"),
    ("2.3E+8", "bad", "invalid numeric field"),
    ("rec 3.2   1  1  2", "rec 3.2   1  2  2", "does not match DATA.txt"),
    ("0 0 0 0 95 0 0 0 0 0", "0 0 0 0 95", "incomplete Time Average Parameters"),
    ("Time Average Parameters", "truncated", "missing header"),
])
def test_rejects_malformed_and_truncated_reports(run, old, new, detail):
    _replace_out(run, old, new)
    with pytest.raises(ResultParseError, match=detail) as error:
        parse_static_results(run, family="ball")
    assert error.value.filename == "OUT.txt"


def test_invalid_numbers_keep_tokens_and_never_serialize_nonstandard_json(run):
    _replace_out(run, "2.3E+8 1.6E+8", "NaN -Infinity")
    _replace_out(run, "1.23456E-5", "1E+999")
    result = parse_static_results(run, family="ball")
    assert result["output_status"] == "PARSED_SUPPORTED_SECTIONS"
    assert result["execution"]["status"] == result["convergence"]["status"] == "UNKNOWN"
    row = result["contacts"][0]
    for metric, raw in ((row["outer"]["stress"], "NaN"), (row["inner"]["stress"], "-Infinity"),
                        (row["outer"]["deflection"], "1E+999")):
        assert (metric["value"], metric["status"], metric["raw"]) == (None, "INVALID", raw)
    assert [entry["raw"] for entry in result["nonfinite_evidence"]] == ["NaN", "-Infinity"]
    assert json.loads(json.dumps(result, allow_nan=False)) == result


@pytest.fixture
def extended_run(run):
    # Independently transcribed output headers / RE #1 values, plus a zero
    # row. Expected conversions below are literal C# reference results.
    extra = """
RE ...Orbital .....Axial ...Rel Orb ...RE Ang Position...........Angular Velocity........
no Position Position Position Mis Skew Amplitude Theta Phi
(deg) (m) (rad) (deg) (deg) (rpm) (deg) (deg)

1 0 4.056E-05 -3.331E-16 0 0 6.339E+04 1.691E+02 0
2 0 0 0 0 0 0 0 0

RE ...Orbital Centrifugal ......Moving Frame Forces...... ..Time Ave ......Bulk Convec HTC
no Velocity Force (n) Wear Rate Temp
(rpm) (n) Radial Orbital Axial (m**3/s) (K) (W/m**2/K)

1 8.495E+03 5.099E+01 0 0 0 4.512E-13 3.230E+02 0
2 0 0 0 0 0 0 0 0

RE ..Major Half Width... ..Minor Half Width... .Outer Contact Edge.. ..Chordal Distance...
no (m) (m) Depth from Shoulder of Inner Contact Edge
(m) (m)
Outer Race Inner Race Outer Race Inner Race Outer Race Inner Race Outer Race Inner Race

1 1.760E-03 1.363E-03 2.356E-04 2.267E-04 8.348E-04 1.035E-03 -8.062E-04 3.544E-04
2 0 0 0 0 0 0 0 0

RE ...Rolling Velocity.. ......Spin/Roll...... Isothermal Lub Film.. ..Reduction Factor...
no (m/s) (m)
Outer Race Inner Race Outer Race Inner Race Outer Race Inner Race Outer Race Inner Race

1 2.765E+01 2.764E+01 0 6.329E-02 4.582E-07 3.967E-07 6.509E-01 6.048E-01
2 0 0 0 0 0 0 0 0

RE ..Max Slip Velocity.. .....Trac Coeff...... ...Lubricant Film.... ...Max Stress*Slip... ..Normalized Position
no (m/s) (m) (Pa.m/s) of Max Stress*Slip
Outer Race Inner Race Outer Race Inner Race Outer Race Inner Race Outer Race Inner Race Outer Race Inner Race

1 1.893E+00 2.110E+00 3.104E-02 5.959E-02 2.983E-07 2.399E-07 1.852E+09 3.061E+09 -6.700E-01 6.700E-01
2 0 0 0 0 0 0 0 0 0 0

RE ....Contact Loss..... ..Contact Temp Rise.. .....Contact Temp.... ....Lub Film Temp.... ....Load*Slip Int....
no (W) (K) (K) (K) (W)
Outer Race Inner Race Outer Race Inner Race Outer Race Inner Race Outer Race Inner Race Outer Race Inner Race

1 1.406E+02 2.481E+02 1.048E+01 2.384E+01 3.230E+02 3.230E+02 3.782E+02 4.238E+02 9.645E+02 8.056E+02
2 0 0 0 0 0 0 0 0 0 0

"""
    path = run / "OUT.txt"
    raw = path.read_bytes()
    path.write_bytes(raw.replace(b"    Internal Clearance", extra.replace("\n", "\r\n").encode() + b"    Internal Clearance"))
    return run


def test_extended_sections_use_csharp_units_and_rounding(extended_run):
    result = parse_static_results(extended_run, family="ball")
    assert set(result["additional_sections"].values()) == {"PARSED"}
    outer, inner = result["contacts"][0]["outer"], result["contacts"][0]["inner"]
    for field, unit, value in (("major_half_width", "m", .00176), ("minor_half_width", "m", .0002356),
                               ("rolling_velocity", "m/s", 27.65), ("spin_roll_ratio", "1", 0),
                               ("film_thickness", "um", .2983), ("isothermal_film_thickness", "um", .4582),
                               ("film_temperature", "degC", 105.05), ("contact_temperature", "degC", 49.85),
                               ("contact_temperature_rise", "K", 10.48), ("contact_loss", "W", 140.6)):
        assert outer[field]["value"] == pytest.approx(value, rel=1e-12)
        assert outer[field]["unit"] == unit
    assert inner["film_temperature"]["value"] == 150.65
    assert inner["film_thickness"]["value"] == .2399
    assert inner["spin_roll_ratio"]["value"] == .06329
    # Literal values cover the remaining paired columns, so equal row counts
    # alone cannot hide a shifted source column.
    for field, expected in {
        "major_half_width": (.00176, .001363), "minor_half_width": (.0002356, .0002267),
        "outer_contact_edge_depth": (.0008348, .001035), "inner_contact_edge_chord": (-.0008062, .0003544),
        "rolling_velocity": (27.65, 27.64), "film_reduction_factor": (.6509, .6048),
        "max_slip_velocity": (1.893, 2.11), "traction_coefficient": (.03104, .05959),
        "max_stress_slip": (1.852e9, 3.061e9), "max_stress_slip_position": (-.67, .67),
        "contact_loss": (140.6, 248.1), "contact_temperature_rise": (10.48, 23.84),
        "contact_temperature": (49.85, 49.85), "load_slip_integral": (964.5, 805.6),
    }.items():
        assert (outer[field]["value"], inner[field]["value"]) == pytest.approx(expected, rel=1e-12)
    motion = result["rolling_elements"][0]
    assert motion["spin_speed"]["value"] == 63390
    assert motion["orbit_speed"]["value"] == 8495
    assert motion["centrifugal_force"]["value"] == 50.99
    assert motion["relative_orbital_position"]["unit"] == "rad"
    # N222 prints zero kelvin for film temperature: retain zero as raw
    # evidence, not a usable -273.15°C lubricant temperature.
    zero = result["contacts"][1]["outer"]["film_temperature"]
    assert zero == {"line": zero["line"], "value": None, "unit": "degC", "status": "INVALID", "raw": "0",
                    "reason": "NONPOSITIVE_ABSOLUTE_TEMPERATURE"}


@pytest.mark.parametrize(("old", "new", "message"), [
    ("no (m/s) (m)", "no (rpm) (m)", "unexpected units"),
    ("1 2.765E+01 2.764E+01 0", "1 2.765E+01 bad 0", "invalid numeric"),
    ("2 0 0 0 0 0 0 0 0", "2 0 0 0", "row width"),
])
def test_extended_tables_reject_wrong_units_numbers_and_truncation(extended_run, old, new, message):
    _replace_out(extended_run, old, new)
    with pytest.raises(ResultParseError, match=message):
        parse_static_results(extended_run, family="ball")


def test_extended_nonfinite_values_are_json_safe(extended_run):
    _replace_out(extended_run, "3.782E+02 4.238E+02", "NaN Infinity")
    result = parse_static_results(extended_run, family="ball")
    assert result["contacts"][0]["outer"]["film_temperature"]["value"] is None
    assert result["contacts"][0]["inner"]["film_temperature"]["raw"] == "Infinity"
    json.dumps(result, allow_nan=False)


def test_old_reports_mark_extended_sections_absent(run):
    result = parse_static_results(run, family="ball")
    assert set(result["additional_sections"].values()) == {"NOT_PRESENT"}
    assert result["model_tables"] == []
    assert result["raw_report"]["status"] == "PRINTED_EVIDENCE_ONLY"


@pytest.fixture
def model_run(run):
    printed = """
     Computed Dynamic Capacities at Heaviest Loaded Rolling Element on Primary Race Segments ***
             Model .............Stress Capacities............. ..............Load Capacities..............
                                       (Pa)                                         (n)
                   Outer Race Inner Race ...Rolling Element... Outer Race Inner Race ...Rolling Element...
                                         Outer Race Inner Race                       Outer Race Inner Race

       Original LP                                              1.242E+04  5.629E+03
        Current LP  1.043E+12  1.585E+12  1.007E+10  1.531E+10  1.463E+11  2.225E+11  1.319E+05  2.005E+05
                GZ  3.659E+11  5.561E+11  3.534E+09  5.372E+09  6.323E+09  9.614E+09  5.701E+03  8.665E+03
                IH  0.000E+00  0.000E+00  0.000E+00  0.000E+00  0.000E+00  0.000E+00  0.000E+00  0.000E+00

     Basic Life (Hours) with Various Life Models
             Model Outer Race Inner Race  Roll Elem    Bearing

       Original LP  0.000E+00  2.099E+00             0.000E+00
        Current LP  1.388E+04  1.868E+04  5.495E-01  9.608E-02
                GZ  1.709E+03  2.300E+03  4.487E-01  9.608E-02
                IH  0.000E+00  0.000E+00  0.000E+00  0.000E+00

"""
    path = run / "OUT.txt"
    raw = path.read_bytes()
    path.write_bytes(raw.replace(b"    Internal Clearance", printed.replace("\n", "\r\n").encode() + b"    Internal Clearance"))
    return run


def test_model_tables_preserve_sparse_columns_without_claiming_applicability(model_run):
    tables = parse_static_results(model_run, family="ball")["model_tables"]
    capacity, life = tables
    metrics = capacity["rows"][0]["metrics"]
    assert metrics["stress_outer"]["status"] == "NOT_REPORTED"
    assert metrics["load_outer"]["value"] == 12420
    assert metrics["load_inner"]["value"] == 5629
    assert metrics["load_outer"]["unit"] == "N"
    assert metrics["stress_outer"]["unit"] == "Pa"
    assert life["rows"][0]["metrics"]["element"]["value"] is None
    assert life["rows"][0]["metrics"]["bearing"]["value"] == 0
    assert all(table["interpretation"] == "UNVERIFIED_MODEL_APPLICABILITY" for table in tables)


@pytest.mark.parametrize(("old", "new", "message"), [
    ("(Pa)                                         (n)", "(MPa)                                        (n)", "capacities units"),
    ("Model Outer Race Inner Race  Roll Elem    Bearing", "Model Inner Race Outer Race  Roll Elem    Bearing", "basic_life columns"),
    ("  1.242E+04", "        NaN", None),
    ("  5.629E+03", "bad!", "invalid numeric"),
    ("                GZ  3.659E+11", "                ZZ  3.659E+11", "unsupported capacities"),
])
def test_model_tables_diagnose_invalid_values_and_headers(model_run, old, new, message):
    _replace_out(model_run, old, new)
    if message:
        with pytest.raises(ResultParseError, match=message):
            parse_static_results(model_run, family="ball")
    else:
        result = parse_static_results(model_run, family="ball")
        metric = result["model_tables"][0]["rows"][0]["metrics"]["load_outer"]
        assert metric["value"] is None and metric["status"] == "INVALID"
        json.dumps(result, allow_nan=False)


def test_candidate_metrics_keep_ih_special_local_to_the_printed_component(model_run):
    from bearing_agent_system.robas_solve import candidate_metrics

    _replace_out(model_run, "IH  0.000E+00  0.000E+00  0.000E+00  0.000E+00\r\n",
                 "IH  9.999E+99  8.121E+24  7.384E+26  8.073E+24\r\n")
    parsed = parse_static_results(model_run, probe_report=_probe(model_run))
    result = candidate_metrics(parsed)
    ih = result["basic_life_hours"]["IH"]
    assert ih["outer"]["value"] is None and ih["outer"]["status"] == "IH_LIMIT_SPECIAL"
    assert ih["outer"]["raw"] == "9.999E+99"
    assert ih["bearing"]["value"] == 8.073e24
    assert result["peak_contact_stress_mpa"]["inner"] == 160
    reported = parsed["model_tables"][1]["rows"][-1]["metrics"]["outer"]
    assert reported["value"] is None and reported["raw"] == "9.999E+99"


@pytest.mark.parametrize(("status", "exit_code"), [
    ("PROCESS_NONZERO_EXIT", 408),
    ("PROCESS_TIMEOUT", None),
    ("OUTPUT_ABSENT_OR_INVALID", 0),
])
def test_solve_excludes_failed_runs_even_with_parseable_out(model_run, monkeypatch, status, exit_code):
    from bearing_agent_system import robas_solve

    report = _probe(model_run)
    report.update(run_directory=str(model_run), output_status=status, process_exit_code=exit_code)
    monkeypatch.setattr(robas_solve, "run_probe", lambda **kwargs: report)
    result = robas_solve.solve_data(resources=model_run, input_path=model_run / "DATA.txt",
                                    output_dir=model_run)
    assert result["status"] == status and result["process_exit_code"] == exit_code
    assert result["issue_type"] == {
        "PROCESS_NONZERO_EXIT": "UNKNOWN_SOLVER_ERROR", "PROCESS_TIMEOUT": "PROCESS_TIMEOUT",
        "OUTPUT_ABSENT_OR_INVALID": "OUTPUT_INCOMPLETE",
    }[status]
    assert result["metrics"] is None
    assert result["convergence_status"] == "UNKNOWN"
    assert result["engineering_feasibility"] == "UNASSESSED"
    assert result["output_validity"] == (
        "MISSING_OR_INVALID" if status == "OUTPUT_ABSENT_OR_INVALID" else "UNVERIFIED"
    )
    assert not (model_run / "parsed_results.json").exists()
    assert json.loads((model_run / "evaluation.json").read_bytes()) == result


def test_solve_rejects_out_from_wrong_execution(model_run, monkeypatch):
    from bearing_agent_system import robas_solve

    report = _probe(model_run)
    report["run_directory"] = str(model_run)
    monkeypatch.setattr(robas_solve, "run_probe", lambda **kwargs: report)
    with (model_run / "OUT.txt").open("ab") as stream:
        stream.write(b" ")
    result = robas_solve.solve_data(resources=model_run, input_path=model_run / "DATA.txt",
                                    output_dir=model_run)
    assert result["metrics"] is None and result["status"] == "OUTPUT_PARSE_FAILED"
    assert "SHA-256 mismatch" in result["reason"]


def test_disk_cache_revalidates_saved_evidence_and_solver_identity(model_run, monkeypatch):
    from shutil import copyfile

    from bearing_agent_system import robas_solve

    # Unlike the two-contact parser fixture, replay must use a supported count.
    data = model_run / "DATA.txt"
    data.write_bytes(data.read_bytes().replace(b"'rec 3.2',1,1,2,", b"'rec 3.2',1,1,3,"))
    _replace_out(model_run, "rec 3.2   1  1  2", "rec 3.2   1  1  3")
    row = "    2 10 20 0 0 0 0 0 0 0 0"
    _replace_out(model_run, row, row + "\r\n" + row.replace("2 10", "3 10"))
    source = _probe(model_run)
    executable_hash = "a" * 64
    calls = []

    def execute(resources, folder, family, timeout):
        calls.append(folder)
        for output in source["output_files"]:
            name = output["filename"]
            copyfile(model_run / name, folder / name)
        report = {**source, "run_directory": str(folder), "exe": {"sha256": executable_hash}}
        (folder / "solver_probe_report.json").write_text(json.dumps(report), encoding="utf-8")
        return report

    monkeypatch.setattr(robas_solve, "check_execution_options", lambda timeout: None)
    monkeypatch.setattr(robas_solve, "inspect_probe", lambda **kwargs: {
        "input": source["input"], "exe": {"sha256": executable_hash},
    })
    monkeypatch.setattr(robas_solve, "_execute_run", execute)
    args = dict(resources=model_run, input_path=model_run / "DATA.txt",
                output_dir=model_run / "requested", cache_dir=model_run / "cache")
    first = robas_solve.solve_data(**args)
    hit = robas_solve.solve_data(**args)
    assert len(calls) == 1 and hit["cache"]["status"] == "HIT"
    assert hit["run_directory"] == first["run_directory"]
    assert hit["request_directory"] != hit["run_directory"]
    with (calls[0] / "OUT.txt").open("ab") as stream:
        stream.write(b" ")
    refreshed = robas_solve.solve_data(**args)
    assert refreshed["cache"]["status"] == "MISS" and len(calls) == 2
    executable_hash = "b" * 64
    assert robas_solve.solve_data(**args)["cache"]["status"] == "MISS"
    assert len(calls) == 3


@pytest.mark.parametrize("count", [2, 3, 40, 41, 42])
def test_replay_checks_ball_count_before_exe(run, monkeypatch, count):
    from types import SimpleNamespace

    from bearing_agent_system import robas_solver

    data = run / "DATA.txt"
    data.write_bytes(data.read_bytes().replace(b"'rec 3.2',1,1,2,", f"'rec 3.2',1,1,{count},".encode()))
    calls = []

    def launch(exe, folder, timeout):
        calls.append(folder)
        return SimpleNamespace(returncode=408)

    monkeypatch.setattr(robas_solver, "_launch", launch)
    monkeypatch.setattr(robas_solver, "check_execution_options", lambda timeout: None)
    monkeypatch.setattr(robas_solver, "inspect_executable", lambda resources: {"relative_path": "unused"})
    args = dict(resources=run, input_path=data, output_dir=run / "replay", family="ball")
    if 3 <= count <= 40:
        report = robas_solver.run_probe(**args)
        assert len(calls) == 1 and report["process_exit_code"] == 408
    else:
        with pytest.raises(robas_solver.SolverProbeError, match="3 <= Z <= 40"):
            robas_solver.run_probe(**args)
        assert not calls


# First lines from the two RoBAS 8.11 failures in run mas-6e638dd77024.
@pytest.mark.parametrize(("message", "expected"), [
    ("forrtl: severe (408): fort: (2): Subscript #1 of the array REMASS has value 41 "
     "which is greater than the upper bound of 40", "REMASS_ARRAY_BOUNDS"),
    ("forrtl: severe (408): fort: (3): Subscript #1 of the array HG1S has value -1 "
     "which is less than the lower bound of 1", "HG1S_ARRAY_BOUNDS"),
    ("Unexpected termination while reporting HG1S and REMASS", "UNKNOWN_SOLVER_ERROR"),
    (None, "UNKNOWN_SOLVER_ERROR"),
])
def test_exit_classification_preserves_evidence(run, message, expected):
    from bearing_agent_system.robas_solve import _evaluate_report

    log = run / "process.log"
    if message:
        log.write_bytes(message.encode())
    report = _probe(run, code=408, status="PROCESS_NONZERO_EXIT")
    result = _evaluate_report(dict(report, run_directory=str(run)), {"Z": 40})
    assert result["status"] == "PROCESS_NONZERO_EXIT" and result["process_exit_code"] == 408
    assert result["issue_type"] == expected and result["candidate"] == {"Z": 40}
    assert result["metrics"] is None and result["input_sha256"] == _hash(run / "DATA.txt")
    assert (log.read_bytes() if log.exists() else None) == (message.encode() if message else None)


def test_truncated_output_keeps_parse_reason(run):
    from bearing_agent_system.robas_solve import _evaluate_report

    _replace_out(run, "Time Average Parameters", "truncated")
    report = dict(_probe(run), run_directory=str(run))
    result = _evaluate_report(report, None)
    assert result["issue_type"] == "OUTPUT_INCOMPLETE"
    assert result["status"] == "OUTPUT_PARSE_FAILED" and "missing header" in result["reason"]
    assert result["metrics"] is None
