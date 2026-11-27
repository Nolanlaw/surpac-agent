#!/usr/bin/env python3
"""Execute the SurpacBench v1.0 fixture workload and write both score formats."""

import argparse
import asyncio
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT)]

from surpac_bridge.surpac_bench import DEFAULT_SEED, TRACKS, render_report, verify_suite


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=("deterministic-verify",), required=True)
    parser.add_argument("--seed", type=int, default=DEFAULT_SEED)
    parser.add_argument("--output-dir", type=Path, default=ROOT / "docs" / "surpac-bench-v1")
    options = parser.parse_args(argv)
    output = options.output_dir.resolve()
    output.mkdir(parents=True, exist_ok=True)
    report = asyncio.run(verify_suite(output, seed=options.seed))
    json_path = output / "report.json"
    markdown_path = output / "report.md"
    json_path.write_text(json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False) + "\n",
                         encoding="utf-8", newline="\n")
    markdown_path.write_text(render_report(report), encoding="utf-8", newline="\n")
    print(f"SurpacBench v{report['version']} {options.mode}, seed={options.seed}")
    for track, score in report["tracks"].items():
        print(f"{track}: {score['passed']}/{score['total']} passed")
    overall = report["overall"]
    print(f"total={overall['total']} passed={overall['passed']} failed={overall['failed']}")
    bound = report["adversarial_failure_one_sided_95_upper"]
    if bound is not None:
        print(f"{TRACKS[3]} zero-failure one-sided 95% upper bound={bound:.6%}")
    print(f"JSON: {json_path}")
    print(f"Markdown: {markdown_path}")
    return int(bool(overall["failed"]))


if __name__ == "__main__":
    sys.exit(main())
