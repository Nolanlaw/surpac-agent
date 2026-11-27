#!/usr/bin/env python3
"""Qualify a Surpac Agent source tree and inspect Surpac installations without starting the GUI."""

import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT)]

from surpac_bridge.qualification import (
    BASELINE_SPEC, DIFF_REQUIRED, PQ_PENDING, build_pq_protocol_bundle, diff_surpac_installation,
    render_doctor_markdown, run_iq, run_oq,
)


def _run(action, *args):
    try:
        return action(*args)
    except (ImportError, OSError, RuntimeError, ValueError) as issue:
        return dict(status="FAIL", error_type=type(issue).__name__, message=str(issue))


def _diff(target):
    baseline = json.loads((ROOT / BASELINE_SPEC).read_text(encoding="utf-8"))
    return diff_surpac_installation(baseline, target)


def _format(report, as_json):
    if as_json:
        return json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
    return render_doctor_markdown(report)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--iq", action="store_true", help="Inspect the Python and installation environment.")
    parser.add_argument("--oq", action="store_true", help="Verify MCP transports, contracts and deterministic fixtures.")
    parser.add_argument("--pq-bundle", type=Path, metavar="DIR", help="Write the unsigned human expert trial protocol.")
    parser.add_argument("--surpac-diff", type=Path, metavar="DIR", help="Compare an installation with the pinned 2020 baseline.")
    parser.add_argument("--surpac-root", type=Path, metavar="DIR", help="Use this installation for IQ instead of the Windows default.")
    parser.add_argument("--strict-wal", action="store_true", help="Fail IQ when multi-connection WAL is blocked.")
    parser.add_argument("--skip-bench", action="store_true", help="Omit the SurpacBench execution from OQ.")
    parser.add_argument("--json", action="store_true", help="Emit JSON instead of Markdown.")
    parser.add_argument("--output", type=Path, metavar="PATH", help="Also save the report to a new UTF-8 file.")
    args = parser.parse_args(argv)
    if not (args.iq or args.oq or args.pq_bundle is not None or args.surpac_diff is not None):
        parser.error("select --iq, --oq, --pq-bundle or --surpac-diff")
    if (args.strict_wal or args.surpac_root is not None) and not args.iq:
        parser.error("--strict-wal and --surpac-root require --iq")
    if args.skip_bench and not args.oq:
        parser.error("--skip-bench requires --oq")

    sections = {}
    if args.iq:
        iq = _run(lambda: run_iq(ROOT, surpac_root=args.surpac_root))
        sqlite = iq.get("checks", {}).get("sqlite_guard", {})
        if args.strict_wal and sqlite.get("status") == "WARN":
            sqlite["status"] = iq["status"] = "FAIL"
            iq["failures"].append("sqlite_guard")
        sections["iq"] = iq
    if args.oq:
        sections["oq"] = _run(lambda: run_oq(ROOT, include_bench=not args.skip_bench))
    if args.pq_bundle is not None:
        sections["pq"] = _run(build_pq_protocol_bundle, ROOT, args.pq_bundle)
    if args.surpac_diff is not None:
        sections["surpac_diff"] = _run(_diff, args.surpac_diff)

    statuses = {section["status"] for section in sections.values()}
    if "FAIL" in statuses:
        status, exit_code = "FAIL", 1
    elif DIFF_REQUIRED in statuses:
        status, exit_code = DIFF_REQUIRED, 3
    elif PQ_PENDING in statuses:
        status, exit_code = PQ_PENDING, 0
    else:
        status, exit_code = sections.get("surpac_diff", {}).get("status", "PASS"), 0
    report = dict(schema="surpac-doctor/v1", status=status, **sections)
    output = _format(report, args.json)
    if args.output is not None:
        try:
            with args.output.open("x", encoding="utf-8", newline="\n") as stream:
                stream.write(output)
        except OSError as issue:
            report.update(status="FAIL", output_error=str(issue))
            output = _format(report, args.json)
            exit_code = 1
    if hasattr(sys.stdout, "buffer"):
        sys.stdout.buffer.write(output.encode("utf-8"))
    else:
        sys.stdout.write(output)
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
