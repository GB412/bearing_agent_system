"""Discrete, solver-evaluated DGB search. All distances use actual prescreen candidates."""

import argparse
import csv
import hashlib
import itertools
import json
import math
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from statistics import mean
from threading import Lock
from time import perf_counter

from pydantic import BaseModel, ConfigDict, Field, PositiveInt

from .dgb_prescreen import PrescreenConfig, build_dgb_candidate_pool
from .models import DesignBrief
from .parameter_catalog import EXTRA_QUANTITIES, _normalize_number
from .progress import emit_progress
from .robas_solve import evaluate_dgb_candidate

AXES = ("Dw_mm", "fi", "fo", "Z", "Dpw_mm")


class SearchConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    budget: PositiveInt = 2000
    batch_size: PositiveInt = 120
    workers: int = Field(default=1, ge=1, le=16)
    shortlist_size: int = Field(default=5, ge=1, le=9)
    power_limit_w: float | None = Field(default=None, gt=0)
    stress_limit_mpa: float | None = Field(default=None, gt=0)
    temperature_limit_c: float | None = None
    grid: PrescreenConfig = Field(default_factory=PrescreenConfig)


def limits_for(brief, config):
    limits = {
        "power_loss": config.power_limit_w,
        "max_contact_stress": config.stress_limit_mpa,
        "max_bearing_temperature_c": config.temperature_limit_c,
    }
    for req in brief.requirements.constraints:
        if req.field not in limits or req.operator != "<=":
            raise ValueError(f"Unsupported hard constraint: {req.field} {req.operator}")
        value = _normalize_number(req.value, req.unit, EXTRA_QUANTITIES[req.field])
        old = limits[req.field]
        limits[req.field] = value if old is None else min(old, value)
    for pref in brief.requirements.preferences:
        if (pref.field, pref.operator) != ("power_loss", "minimize"):
            raise ValueError(f"Unsupported optimization preference: {pref.field} {pref.operator}")
    if any(limits[k] is None or limits[k] <= 0 for k in ("power_loss", "max_contact_stress")):
        raise ValueError("Supply positive power and stress ceilings in brief or search config")
    return limits


class Grid:
    def __init__(self, records, curvature_step):
        self.points = {r["candidate_id"]: r["raw_candidate"] for r in records}
        self.groups = defaultdict(list)
        self.lookup = {}
        self.dw = sorted({p["Dw_mm"] for p in self.points.values()})
        dw_index = {v: i for i, v in enumerate(self.dw)}
        self.keys = {}
        self.step = curvature_step
        for cid, p in self.points.items():
            self.groups[(p["Dw_mm"], p["fi"], p["fo"])].append(cid)
            k = (dw_index[p["Dw_mm"]], p["fi"], p["fo"], p["Z"], p["Dpw_mm"])
            self.keys[cid] = k
            self.lookup[k] = cid
        self.spans = {}
        for group, ids in self.groups.items():
            zs, pitches = zip(*(self.keys[c][-2:] for c in ids), strict=True)
            self.spans[group] = (max(zs) - min(zs) or 1, max(pitches) - min(pitches) or 1)

    def distance(self, group, cid, center):
        z, pitch = self.keys[cid][-2:]
        rz, rp = self.spans[group]
        return ((z - center[0]) / rz) ** 2 + ((pitch - center[1]) / rp) ** 2

    def initial(self):
        first, second = {}, {}
        for group, ids in sorted(self.groups.items()):
            center = tuple(map(mean, zip(*(self.keys[c][-2:] for c in ids), strict=True)))
            pick = min(ids, key=lambda c: (round(self.distance(group, c, center), 12), c))
            first[pick] = ("", "group_center")
            if len(ids) > 1:
                other = min(
                    (c for c in ids if c != pick),
                    key=lambda c: (-round(self.distance(group, c, self.keys[pick][-2:]), 12), c),
                )
                second[other] = (pick, "group_far")
        return first, second

    def neighbors(self, cid, coupled=False):
        changes = [(i,) for i in range(5)]
        if coupled:
            changes += [(0, 3), (0, 4), (1, 2)]
        result = {}
        for axes in changes:
            for signs in itertools.product((-1, 1), repeat=len(axes)):
                key = list(self.keys[cid])
                for i, sign in zip(axes, signs, strict=True):
                    key[i] = round(key[i] + sign * (1, self.step, self.step, 1, 2)[i], 12)
                other = self.lookup.get(tuple(key))
                if other:
                    result[other] = "+".join(AXES[i] for i in axes)
        return result


def local_plan(grid, seen, limit, number):
    ranked = sorted(
        (c for c in seen if seen[c]["usable"]),
        key=lambda c: (seen[c]["violation"], seen[c]["power_W"], c),
    )
    centers, covered = [], set()
    for i, cid in enumerate(ranked):
        if (len(centers) >= 10 and i >= math.ceil(len(ranked) * 0.1)) or len(centers) == 20:
            break
        if cid not in covered:
            centers.append(cid)
            covered.update(grid.neighbors(cid, coupled=True))
            covered.add(cid)
    plan = {}
    fronts = []
    for c in centers:
        options = grid.neighbors(c, coupled=True)
        order = sorted(
            options.keys() - seen.keys(),
            key=lambda k: hashlib.sha256(f"{number}/{k}".encode()).digest(),
        )
        fronts.append(iter([(key, options[key]) for key in order]))
    local_limit = int(0.8 * limit)
    while len(plan) < local_limit:
        before = len(plan)
        for center, front in zip(centers, fronts, strict=True):
            item = next((pair for pair in front if pair[0] not in plan), None)
            if item:
                plan[item[0]] = (center, item[1])
            if len(plan) == local_limit:
                break
        if len(plan) == before:
            break
    by_group = defaultdict(list)
    for cid in itertools.chain(seen, plan):
        group = tuple(grid.points[cid][k] for k in AXES[:3])
        by_group[group].append(grid.keys[cid][-2:])
    for g in sorted(grid.groups, key=lambda g: (len(by_group[g]) / len(grid.groups[g]), g)):
        remaining = [c for c in grid.groups[g] if c not in seen and c not in plan]
        if remaining:

            def separation(c, g=g):
                return min((grid.distance(g, c, p) for p in by_group[g]), default=0)

            extra = max(remaining, key=lambda c: (separation(c), c))
            plan[extra] = ("", "global_gap")
        if len(plan) == limit:
            break
    return plan


def review(grid, seen):
    """Review only observed center points. Every possible in-pool one-step neighbor counts."""
    rows = []
    for cid, obs in seen.items():
        if not obs["two_pass"]:
            continue
        neighbors = set(grid.neighbors(cid))
        observed = neighbors & seen.keys()
        passed = sum(seen[n]["two_pass"] for n in observed)
        required = (4 * len(neighbors) + 4) // 5  # ceil(80% of the entire feasible neighborhood)
        unsuccessful = sorted(n for n in observed if not seen[n]["two_pass"])
        rows.append(
            dict(
                candidate_id=cid,
                required=required,
                all_passed=bool(neighbors) and passed == len(neighbors),
                neighbor_exceptions=[
                    {
                        k: seen[n].get(k)
                        for k in (
                            "candidate_id",
                            "usable",
                            "power_W",
                            "stress_MPa",
                            "power_margin_W",
                            "stress_margin_MPa",
                        )
                    }
                    for n in unsuccessful
                ],
                possible=len(neighbors),
                checked=len(observed),
                passed=passed,
                neighbor_ids=sorted(neighbors),
                max_observed_power_W=max(
                    [obs["power_W"]] + [seen[n]["power_W"] for n in observed if seen[n]["usable"]]
                ),
                missing=sorted(neighbors - observed),
                supported=bool(neighbors) and passed >= required,
            )
        )
    return rows


def shortlist(grid, seen, reviews, limit):
    choices, excluded = [], set()
    ranked = sorted(
        (r for r in reviews if r["supported"]),
        key=lambda r: (seen[r["candidate_id"]]["power_W"], r["candidate_id"]),
    )
    for index in range(limit):
        available = [r for r in ranked if r["candidate_id"] not in excluded]
        if not available:
            break
        pick = available[0]
        if index == limit - 1 and choices and not any(r["all_passed"] for r in choices):
            pick = next((r for r in available if r["all_passed"]), pick)
        cid = pick["candidate_id"]
        choices.append({**seen[cid], **pick, "selection": "at_least_80_percent_of_all_neighbors"})
        excluded.add(cid)
        excluded.update(grid.neighbors(cid))
    choices.sort(key=lambda r: (r["power_W"], r["candidate_id"]))
    return choices


def summary(ev, expected_z, limits):
    metrics = ev.get("metrics") or {}
    power = (metrics.get("total_power_loss") or {}).get("value")
    peaks = metrics.get("peak_contact_stress_mpa") or {}
    inner, outer = peaks.get("inner"), peaks.get("outer")
    usable = (
        ev["status"] == "PARSED"
        and ev["process_exit_code"] == 0
        and metrics.get("rolling_element_count") == expected_z
        and metrics.get("convergence") not in ("FAILED", "NOT_CONVERGED")
        and all(
            isinstance(v, (int, float)) and math.isfinite(v) and v >= 0
            for v in (power, inner, outer)
        )
    )
    violation = (
        max(
            0.0,
            power / limits["power_loss"] - 1,
            max(inner, outer) / limits["max_contact_stress"] - 1,
        )
        if usable
        else None
    )
    return dict(
        usable=usable,
        two_pass=usable and violation == 0,
        violation=violation,
        power_margin_W=limits["power_loss"] - power if usable else None,
        stress_margin_MPa=limits["max_contact_stress"] - max(inner, outer) if usable else None,
        power_W=power,
        inner_MPa=inner,
        outer_MPa=outer,
        stress_MPa=max(inner, outer) if usable else None,
        temperature_status="UNKNOWN_PRESCRIBED"
        if limits["max_bearing_temperature_c"] is not None
        else "NOT_REQUESTED",
        convergence=metrics.get("convergence"),
        solver_status=ev["status"],
        run_directory=ev["run_directory"],
        input_sha256=ev.get("input_sha256"),
    )


def write_json(path, data):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False), encoding="utf8")
    tmp.replace(path)


def write_csv(path, rows, fields):
    with path.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fields, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def optimize(brief, config, *, resources, reference_data, output_dir, candidate_pool=None, on_progress=None):
    """Start a new experiment. Each run owns its immutable inputs and solver artifacts."""
    limits = limits_for(brief, config)
    root = Path(output_dir)
    resources, reference_data = Path(resources).resolve(), Path(reference_data).resolve()
    catalog = resources / "Resource" / "BallDB.csv"
    files = [
        reference_data,
        catalog,
        resources / "Resource" / "materialDB.csv",
        resources / "Resource" / "lubricantDB.csv",
        resources / "exe" / "RoBAS_v2.exe",
    ]
    hashes = {}
    for f in files:
        hashes[str(f)] = hashlib.sha256(f.read_bytes()).hexdigest()
    root.mkdir(parents=True, exist_ok=False)
    write_json(root / "brief.json", brief.model_dump(mode="json"))
    write_json(root / "config.json", dict(config=config.model_dump(), limits=limits, sha256=hashes))
    if candidate_pool is None:
        records, report = build_dgb_candidate_pool(brief, config.grid, catalog, full_grid=True)
    else:
        records, report = candidate_pool
        dimensions = {k: getattr(brief.dimensions, k).value for k in ("d_mm", "D_mm", "B_mm")}
        if (report["config"] != config.grid.model_dump(mode="json")
                or report["dimensions_mm"] != dimensions
                or report["slots"] != brief.optimization_slots.model_dump(mode="json")
                or report["geometric_bounds"] != [
                    r.model_dump(mode="json") for r in brief.requirements.geometric_bounds]):
            raise ValueError("Candidate pool does not match brief/search grid")
    if not records:
        raise ValueError("No geometrically valid candidates; inspect prescreen report")
    write_json(root / "prescreen.json", report)
    if report["stop_reason"] != "SPACE_EXHAUSTED":
        raise ValueError("Prescreen enumeration truncated; increase grid budgets")
    grid = Grid(records, config.grid.curvature_step)
    del records
    write_csv(
        root / "candidates.csv",
        (dict(candidate_id=c, **p) for c, p in grid.points.items()),
        ["candidate_id", *AXES],
    )
    first, second = grid.initial()
    if len(first) + len(second) > config.budget:
        raise ValueError(
            f"Two global batches need {len(first) + len(second)} calls; increase budget"
        )
    seen, rounds = {}, []
    progress_lock = Lock()
    progress_counts = dict(completed=0, feasible=0, infeasible=0, unusable=0, best_W=None)
    emit_progress(on_progress, "message", **progress_counts, budget=config.budget, recorded=0, message=(
        f"候选池 {len(grid.points)} 个；初始覆盖 {len(first) + len(second)} 次；"
        f"预算上限 {config.budget} 次，并行上限 {config.workers}。"))

    def batch(tag, plan):
        if not plan:
            return
        write_json(root / f"plan_{tag}.json", plan)
        batch_finished = 0
        label = ("初始覆盖·中心点" if tag == "global_center" else
                 "初始覆盖·远点" if tag == "global_far" else "局部搜索与邻点复核")
        emit_progress(on_progress, "batch_started", label=label, batch_total=len(plan),
                      batch_completed=0, budget=config.budget, recorded=len(seen))

        def run(cid):
            nonlocal batch_finished
            started = perf_counter()
            ev = evaluate_dgb_candidate(
                brief=brief,
                candidate=grid.points[cid],
                resources=resources,
                reference_data=reference_data,
                output_dir=root / "raw" / cid,
            )
            row = summary(ev, grid.points[cid]["Z"], limits)
            result_row = dict(
                candidate_id=cid,
                **grid.points[cid],
                batch=tag,
                parent=plan[cid][0],
                reason=plan[cid][1],
                seconds=round(perf_counter() - started, 4),
                **row,
            )
            with progress_lock:
                batch_finished += 1
                progress_counts["completed"] += 1
                progress_counts["feasible"] += bool(row["two_pass"])
                progress_counts["infeasible"] += bool(row["usable"] and not row["two_pass"])
                progress_counts["unusable"] += not row["usable"]
                if row["two_pass"]:
                    best = progress_counts["best_W"]
                    progress_counts["best_W"] = row["power_W"] if best is None else min(best, row["power_W"])
                emit_progress(on_progress, "evaluation_complete", **progress_counts,
                              budget=config.budget, batch_completed=batch_finished)
            return result_row

        with (
            ThreadPoolExecutor(config.workers) as ex,
            (root / "evaluations.jsonl").open("a", encoding="utf8") as log,
        ):
            for row in ex.map(run, plan):
                row["seq"] = len(seen) + 1
                seen[row["candidate_id"]] = row
                log.write(json.dumps(row, allow_nan=False) + "\n")
                log.flush()
                emit_progress(on_progress, "receipt_saved", recorded=len(seen))
        good = [r for r in seen.values() if r["two_pass"]]
        rounds.append(
            dict(
                batch=tag,
                calls=len(plan),
                cumulative_calls=len(seen),
                cumulative_two_pass=len(good),
                best_W=min((r["power_W"] for r in good), default=None),
            )
        )
        write_json(root / "rounds.json", rounds)
        if not any(seen[c]["usable"] for c in plan):
            raise ValueError(f"No usable solver results in {tag}; inspect raw receipts")

    stop_reason = "NO_NEW_CANDIDATES"
    batch("global_center", first)
    batch("global_far", second)
    stale = 0
    iteration = 0
    reviews = review(grid, seen)
    choices = shortlist(grid, seen, reviews, config.shortlist_size)
    emit_progress(on_progress, "batch_completed", recommended=len(choices))
    while len(seen) < min(config.budget, len(grid.points)):
        iteration += 1
        previous = [r["candidate_id"] for r in choices]
        pending = []
        for row in reviews:
            need = row["required"] - row["passed"]
            if not (0 < need <= len(row["missing"])):
                continue
            if need > 2 and (stale < 2 or len(choices) == config.shortlist_size):
                continue
            cid = row["candidate_id"]
            if (
                len(choices) == config.shortlist_size
                and seen[cid]["power_W"] >= choices[-1]["power_W"]
            ):
                continue
            pending.append((need, row["max_observed_power_W"], seen[cid]["power_W"], cid, row))
        limit = min(config.batch_size, config.budget - len(seen))
        plan = {}
        # Probe one missing point per promising center, then use feedback from this batch.
        for _, _, _, cid, row in sorted(pending):
            if len(plan) >= max(1, limit // 5):
                break
            n = next((n for n in row["missing"] if n not in plan), None)
            if n:
                plan[n] = (cid, "verify_neighbor")
        if len(plan) < limit:
            local = local_plan(grid, seen, limit - len(plan), iteration)
            for n, source in local.items():
                if len(plan) == limit:
                    break
                plan.setdefault(n, source)
        if not plan:
            break
        batch(f"adaptive_{iteration}", plan)
        reviews = review(grid, seen)
        choices = shortlist(grid, seen, reviews, config.shortlist_size)
        emit_progress(on_progress, "batch_completed", recommended=len(choices))
        stale = stale + 1 if previous == [r["candidate_id"] for r in choices] else 0
        if len(choices) == config.shortlist_size and stale >= 2:
            stop_reason = "STABLE_SHORTLIST"
            break

    if len(seen) >= len(grid.points):
        stop_reason = "CONFIGURED_SPACE_EXHAUSTED"
    elif len(seen) >= config.budget:
        stop_reason = "BUDGET_EXHAUSTED"
    write_json(root / "neighbor_review.json", reviews)
    write_json(root / "shortlist.json", choices)
    if seen:
        write_csv(root / "evaluations.csv", seen.values(), list(next(iter(seen.values()))))
    write_json(
        root / "result.json",
        dict(
            stop_reason=stop_reason,
            calls=len(seen),
            families=len(grid.groups),
            global_center=len(first),
            global_far=len(second),
            grid_size=len(grid.points),
            two_pass=sum(r["two_pass"] for r in seen.values()),
            shortlisted=len(choices),
            unchanged_shortlist_rounds=stale,
            neighbor_rule="80_percent_of_all_feasible_single_steps",
        ),
    )
    emit_progress(on_progress, "search_finished", reason=stop_reason, recommended=len(choices))
    return choices


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("brief", "config", "resources", "reference-data", "out"):
        parser.add_argument("--" + key, type=Path, required=True)
    args = parser.parse_args(argv)
    selected = optimize(
        DesignBrief.model_validate_json(args.brief.read_bytes()),
        SearchConfig.model_validate_json(args.config.read_bytes()),
        resources=args.resources,
        reference_data=args.reference_data,
        output_dir=args.out,
    )
    print(f"{len(selected)} reviewed choices: {args.out / 'shortlist.json'}")


if __name__ == "__main__":
    main()
