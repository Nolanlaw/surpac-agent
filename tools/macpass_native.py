"""Prepare and verify one bounded Macpass drillhole ingestion, not an estimate."""
import argparse
import csv
import json
import math
import re
import shutil
import subprocess
import sys
from collections import defaultdict
from pathlib import Path

from course_replay import EXE, PROJECT, launch, rows, sha
from screen_macpass import RELEASE_SHA
sys.path.insert(0, str(PROJECT / "src"))
from surpac_bridge.trajectory import desurvey
from surpac_bridge.runtime import powershell_executable,surpac_share

ROOT = PROJECT / "data/public/macpass-2024"


def write_csv(path, columns, data):
    with path.open("x", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, columns)
        writer.writeheader()
        writer.writerows(data)


def prepare(run):
    if sha(ROOT / "raw/FW_Dataset_20240227.zip") != RELEASE_SHA:
        raise ValueError("Unexpected release")
    audit = json.loads((ROOT / "quality_audit.json").read_text(encoding="utf-8"))
    raw = {k: rows(ROOT / "extracted" / v["file"]) for k, v in audit["profiles"].items()}
    for k, profile in audit["profiles"].items():
        if sha(ROOT / "extracted" / profile["file"]) != profile["sha256"]:
            raise ValueError("Audited input changed")
    selection = {r["HoleID"] for r in raw["collar"] if r["Prospect"] == "Boundary"
                 and r["HoleType"] == "DDH" and int(r["Year"]) >= 2017}
    first = {h: min(float(r["Depth_m"]) for r in raw["survey"] if r["HoleID"] == h) for h in selection}
    excluded = sorted(h for h in selection if first[h] != 0)
    selection -= set(excluded)
    if not selection or any(i["severity"] == "high" and i["hole_id"] in selection for i in audit["issues"]):
        raise ValueError("Selected subset has unresolved high-severity records")
    run.mkdir(exist_ok=False)
    (run / "database").mkdir()
    normalized = run / "input"
    normalized.mkdir()
    output = {}
    definitions = {
        "collar": [("hole_id", "text", 32), ("x", "double", 0), ("y", "double", 0), ("z", "double", 0),
                   ("max_depth", "double", 0), ("hole_path", "text", 8), ("year", "integer", 0), ("source_line", "integer", 0)],
        "survey": [("hole_id", "text", 32), ("depth", "double", 0), ("dip", "double", 0), ("azimuth", "double", 0), ("source_line", "integer", 0)],
        "samples": [("hole_id", "text", 32), ("depth_from", "double", 0), ("depth_to", "double", 0),
                    ("ag_ppm", "double", 0), ("pb_pct", "double", 0), ("zn_pct", "double", 0), ("bd", "double", 0),
                    ("bd_method", "text", 16), ("low_recovery", "text", 1), ("source_line", "integer", 0)],
        "interpretation": [("hole_id", "text", 32), ("depth_from", "double", 0), ("depth_to", "double", 0),
                           ("geo_code", "text", 16), ("source_line", "integer", 0)],
    }
    mappings = {
        "collar": {"hole_id": "HoleID", "x": "Easting", "y": "Northing", "z": "Elevation", "max_depth": "Length_m", "year": "Year"},
        "survey": {"hole_id": "HoleID", "depth": "Depth_m", "dip": "Dip", "azimuth": "Azimuth"},
        "samples": {"hole_id": "HoleID", "depth_from": "From_m", "depth_to": "To_m", "ag_ppm": "Ag_ppm", "pb_pct": "Pb_pct", "zn_pct": "Zn_pct", "bd": "BD_tonnes_m3", "bd_method": "Method", "low_recovery": "LowRecovery_<=85pct"},
        "interpretation": {"hole_id": "holeid", "depth_from": "from", "depth_to": "to", "geo_code": "Code"},
    }
    for table, mapping in mappings.items():
        data = []
        for line, row in enumerate(raw[table], 2):
            if row[mapping["hole_id"]] in selection:
                item = {k: row[v] for k, v in mapping.items()}
                item["source_line"] = str(line)
                if table == "collar":
                    item["hole_path"] = "CURVED"
                data.append(item)
        output[table] = data
        write_csv(normalized / (table + ".csv"), [f[0] for f in definitions[table]], data)
    tables, ddb = [], ['DATABASE "macpass"', '  TYPE "access2000"',
                      f'  DB_SPECIFIC "directory={(run / "database").as_posix()}"']
    for table, fields in definitions.items():
        columns = [dict(name=n, kind=k, width=w) for n, k, w in fields]
        sql = ",".join(f'[{n}] '+(f'TEXT({w})' if k == "text" else 'DOUBLE' if k == "double" else 'LONG') for n, k, w in fields)
        tables.append(dict(name=table, columns=columns, ddl=f'CREATE TABLE [{table}] ({sql})',
                           rows=[[r[n] for n, _, _ in fields] for r in output[table]]))
        ddb.append("  TABLE " + table)
        for name, kind, width in fields:
            ddb.extend(["    FIELD " + name,
                        "      TYPE " + (f"character({width})" if kind == "text" else "integer(10)" if kind == "integer" else "real(20,8)")])
            if table in ("samples",) and name in ("ag_ppm", "pb_pct", "zn_pct", "bd", "bd_method"):
                ddb.append("      NULLS")
        key = ["hole_id"] + (["depth"] if table == "survey" else ["depth_from"] if table in ("samples", "interpretation") else [])
        ddb.extend([f"    INDEX idx_{table} UNIQUE"] + ["      ASC " + k for k in key])
    # Surpac's standard empty system tables are retained from the validated local
    # schema, with no course records or Chinese grade fields copied into B1.
    source_ddb = (PROJECT / "data/raw/course-bundle-v0/实习3/实习3.ddb").read_text(encoding="gb18030")
    for table in ("translation", "styles"):
        block = re.search(r"^  TABLE " + table + r"\n.*?(?=^  TABLE |\Z)", source_ddb, re.M | re.S).group()
        ddb.append(block.rstrip())
        fields = [(m[0], "text" if m[1] == "character" else "integer" if m[1] == "integer" else "double", int(m[2]))
                  for m in re.findall(r"FIELD (\w+)\s+TYPE (character|integer|real)\(\s*(\d+)[^)]*\)", block)]
        tables.append(dict(name=table, columns=[dict(name=n, kind=k, width=w) for n, k, w in fields], rows=[],
                           ddl=f'CREATE TABLE [{table}] ('+",".join(f'[{n}] '+(f'TEXT({w})' if k == "text" else 'DOUBLE' if k == "double" else 'LONG') for n, k, w in fields)+')'))
    (run / "database/macpass.ddb").write_text("\n".join(ddb)+"\n", encoding="gb18030")
    (run / "database_input.json").write_text(json.dumps(dict(tables=tables)), encoding="utf-8")
    requests = []
    for collar in sorted(output["collar"], key=lambda r: r["hole_id"]):
        h, eoh = collar["hole_id"], float(collar["max_depth"])
        depths = {0.0, eoh, *[float(r["depth"]) for r in output["survey"] if r["hole_id"] == h]}
        depths.update(n * 10.0 for n in range(int(eoh / 10)+1))
        for r in output["interpretation"]:
            if r["hole_id"] == h:
                depths.update((float(r["depth_from"]), (float(r["depth_from"])+float(r["depth_to"]))/2, float(r["depth_to"])))
        requests.extend(dict(hole_id=h, depth=format(d, '.12g')) for d in sorted(depths))
    with (run / "trajectory_requests.tsv").open("x", encoding="ascii", newline="") as stream:
        for r in requests:
            stream.write(r["hole_id"]+"\t"+r["depth"]+"\n")
    shutil.copyfile(PROJECT / "surpac/experiments/macpass_probe.tcl", run / "replay.tcl")
    shutil.copyfile(PROJECT / "surpac/experiments/display_drillholes.tcl", run / "display_drillholes.tcl")
    shutil.copyfile(PROJECT / "docs/evidence/defaults-at-turn-start.ssi", run / "defaults-display.ssi")
    result = subprocess.run([str(powershell_executable()), "-NoProfile", "-File",
                             str(PROJECT / "tools/create_macpass_database.ps1"), "-RunDirectory", str(run)],
                            text=True, encoding="utf-8", errors="replace", capture_output=True)
    (run / "database_creation.log").write_text(result.stdout+result.stderr, encoding="utf-8")
    result.check_returncode()
    plan = dict(scenario="MACPASS_BOUNDARY_DRILLHOLE_INGESTION", native_exe_sha256=sha(EXE),
                driver_override_env={"SURPAC2_PICTURE": "msw/window0"}, startup_defaults="defaults-display.ssi",
                release_sha256=RELEASE_SHA, source_sha256={k: p["sha256"] for k, p in audit["profiles"].items()},
                selection="Prospect=Boundary; HoleType=DDH; Year>=2017; recorded survey at 0m",
                selected_holes=sorted(selection), excluded_no_zero_survey=excluded, hole_path_policy="CURVED, compared numerically with native desurveying; not proof of original survey accuracy",
                units=audit["facts"], source_mapping=mappings, requests=len(requests),
                stage_counts={k: len(v) for k, v in output.items()}, original_values_imputed=False,
                global_defaults_sha256_before=sha(surpac_share(PROJECT)/'etc/defaults.ssi'),
                input_files={p.relative_to(run).as_posix(): sha(p) for p in run.rglob("*") if p.is_file()})
    (run / "plan.json").write_text(json.dumps(plan, ensure_ascii=False, indent=2)+"\n", encoding="utf-8")
    print(json.dumps({k: plan[k] for k in ("selection", "stage_counts", "requests", "excluded_no_zero_survey")}, ensure_ascii=False))


def verify(run):
    plan = json.loads((run / "plan.json").read_text(encoding="utf-8"))
    receipt = (run / "native_receipt.tsv").read_text(encoding="utf-8")
    if not receipt.rstrip().endswith("state\tcompleted"):
        raise ValueError("Native receipt is not completed")
    errors = []
    counts = {}
    null_proof = json.loads((run / "mdb_nulls.json").read_text(encoding="utf-8"))["fields"]
    audit = json.loads((ROOT / "quality_audit.json").read_text(encoding="utf-8"))
    null_display_cells = 0
    for table in ("collar", "survey", "samples", "interpretation"):
        expected = rows(run / "input" / (table+".csv"))
        actual = rows(run / (table+".csv"))
        source_path = ROOT / "extracted" / audit["profiles"][table]["file"]
        if sha(source_path) != plan["source_sha256"][table]:
            errors.append(dict(table=table, kind="raw_source_changed"))
        source_rows = rows(source_path)
        by_line = {int(r["source_line"]): r for r in actual}
        counts[table] = len(actual)
        if len(by_line) != len(actual) or len(actual) != len(expected):
            errors.append(dict(table=table, kind="row_count_or_duplicate_line"))
        numeric = {f["name"] for f in json.loads((run / "database_input.json").read_text(encoding="utf-8"))["tables"]
                   if f["name"] == table for f in f["columns"] if f["kind"] != "text"}
        if table == "samples":
            for field in null_proof:
                if {int(r["source_line"]) for r in expected if r[field] == ""} != set(null_proof[field]):
                    errors.append(dict(table=table, field=field, kind="mdb_null_proof_differs"))
        for e in expected:
            a = by_line.get(int(e["source_line"]), {})
            source = source_rows[int(e["source_line"])-2]
            for key, source_key in plan["source_mapping"][table].items():
                if e[key] != source[source_key]:
                    errors.append(dict(table=table, line=e["source_line"], field=key, kind="staging_differs_from_raw"))
            for key, value in e.items():
                observed = a.get(key)
                same = observed == value
                if key in numeric and value != "" and observed not in (None, ""):
                    same = math.isclose(float(observed), float(value), rel_tol=0, abs_tol=1e-8)
                if key in null_proof and value == "" and int(e["source_line"]) in null_proof[key] and observed == "-1.0":
                    # Verified database NULL, not a negative measurement. Keep
                    # the native CSV unchanged and disclose its display token.
                    same = True
                    null_display_cells += 1
                if not same:
                    errors.append(dict(table=table, line=e["source_line"], field=key, expected=value, actual=observed))
    collars = {r["hole_id"]: r for r in rows(run / "input/collar.csv")}
    surveys = defaultdict(list)
    for r in rows(run / "input/survey.csv"):
        surveys[r["hole_id"]].append(r)
    requests = [tuple(line.split("\t")) for line in (run / "trajectory_requests.tsv").read_text().splitlines()]
    actual = rows(run / "trajectory.csv")
    identities = {(r["hole_id"], float(r["depth"])) for r in actual}
    if len(identities) != len(actual) or identities != {(h, float(d)) for h, d in requests}:
        errors.append(dict(kind="trajectory_request_coverage"))
    max_position = max_angle = 0.0
    for r in actual:
        expected = desurvey(collars[r["hole_id"]], surveys[r["hole_id"]], float(r["depth"]),
                            arc_linear_below_radians=0.001)
        observed = tuple(float(r[k]) for k in ("x", "y", "z", "azimuth", "dip"))
        position = math.dist(expected[:3], observed[:3])
        angle = max(abs((expected[3]-observed[3]+180)%360-180), abs(expected[4]-observed[4]))
        max_position, max_angle = max(max_position, position), max(max_angle, angle)
        if position > 1e-5 or angle > 1e-5:
            errors.append(dict(kind="trajectory_mismatch", hole=r["hole_id"], depth=r["depth"], position=position, angle=angle))
    unchanged = {k: sha(run/k) == h for k, h in plan["input_files"].items()}
    globals_unchanged = sha(surpac_share(PROJECT)/'etc/defaults.ssi') == plan["global_defaults_sha256_before"]
    if not all(unchanged.values()) or not globals_unchanged:
        errors.append(dict(kind="preservation_failure"))
    result = dict(status="PASS" if not errors else "FAIL", scope="Native B1 table export and circular-arc trajectory, not resource estimation or visual acceptance",
                  counts=counts, trajectory_points=len(actual), max_position_error_m=max_position, max_angle_error_deg=max_angle,
                  error_count=len(errors), errors=errors[:30], input_preservation=unchanged, global_defaults_unchanged=globals_unchanged,
                  native_small_angle_branch_rad=0.001, native_branch_evidence="runs/macpass-arc-fixture-01/independent_verification.json",
                  database_null_cells_displayed_as_minus_one=null_display_cells, database_null_values_modified=False,
                  licence_provenance_verified=False, visual_acceptance_verified=False,
                  hashes={p.relative_to(run).as_posix(): sha(p) for p in run.rglob("*") if p.is_file() and p.suffix != ".ldb" and p.name != "independent_verification.json"})
    (run / "independent_verification.json").write_text(json.dumps(result, ensure_ascii=False, indent=2)+"\n", encoding="utf-8")
    print(json.dumps({k: v for k, v in result.items() if k not in ("hashes", "input_preservation", "errors")}, ensure_ascii=False))
    return 0 if result["status"] == "PASS" else 1


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["prepare", "launch", "verify"])
    parser.add_argument("run_id")
    args = parser.parse_args()
    if not re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", args.run_id):
        raise ValueError("Invalid run id")
    run = PROJECT / "runs" / args.run_id
    if args.action == "prepare":
        prepare(run)
    elif args.action == "launch":
        launch(run)
    else:
        sys.exit(verify(run))
