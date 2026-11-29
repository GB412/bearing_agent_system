"""Build a DGB prescreen pool offline from a DesignBrief JSON file."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from .dgb_prescreen import PrescreenConfig, build_dgb_candidate_pool
from .models import DesignBrief


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--brief", type=Path, required=True)
    parser.add_argument(
        "--config", type=Path, help="PrescreenConfig JSON; uses defaults if omitted"
    )
    parser.add_argument("--ball-catalog", type=Path, help="Optional RoBAS BallDB.csv")
    parser.add_argument("--out", type=Path, required=True, help="New output directory")
    args = parser.parse_args(argv)
    try:
        if args.out.exists():
            raise ValueError(f"Output directory exists: {args.out}")
        brief = DesignBrief.model_validate_json(args.brief.read_bytes())
        config = (
            PrescreenConfig.model_validate_json(args.config.read_bytes())
            if args.config
            else PrescreenConfig()
        )
        catalog = args.ball_catalog
        local_catalog = Path("local_resources/RoBAS_Resources/Resource/BallDB.csv")
        if catalog is None and local_catalog.is_file():
            catalog = local_catalog
        records, report = build_dgb_candidate_pool(brief, config, catalog)
        args.out.parent.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(dir=args.out.parent) as staging:
            folder = Path(staging) / "pool"
            folder.mkdir()
            with (folder / "prescreen_candidates.jsonl").open(
                "w", encoding="utf-8", newline="\n"
            ) as stream:
                for record in records:
                    stream.write(json.dumps(record, ensure_ascii=False, allow_nan=False) + "\n")
            (folder / "prescreen_report.json").write_text(
                json.dumps(report, ensure_ascii=False, allow_nan=False, indent=2), encoding="utf-8"
            )
            folder.rename(args.out)
    except (OSError, ValueError) as exc:
        parser.exit(2, f"{exc}\n")
    if report["diameter_source"] == "NO_CATALOG_EXPLORATION":
        print("BallDB.csv not supplied or installed: using exploratory diameters.")
    print(f"Selected {report['selected']} of {report['generated']} proposals: {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
