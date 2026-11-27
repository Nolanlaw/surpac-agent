"""Prepare/launch one immutable, fixed course replay, with raw assay lineage."""
import argparse
import csv
import hashlib
import json
import math
import os
import re
import shutil
import sys
from collections import defaultdict
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT / "src"))
from surpac_bridge.trajectory import desurvey
from surpac_bridge.runtime import surpac_executable
from surpac_bridge.native_process import launch_surpac
from surpac_bridge.commit_boundary import atomic_write_json, read_process_start_time

EXE = surpac_executable(PROJECT)
HELD_OUT = {"RC025", "RC026", "RC027", "RC028"}


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def rows(path):
    with path.open(encoding="utf-8-sig", newline="") as stream:
        return list(csv.DictReader(stream))


def load_composites(domain):
    """Rebuild course intervals from raw assays, preserving domain and support."""
    domain_number = {"qv1": 1, "qv2": 2}[domain]
    cap = {"qv1": 21.0, "qv2": 13.0}[domain]
    normalized = PROJECT / "data/normalized/b0-drillholes"
    collars = {r["hole_id"]: r for r in rows(normalized / "collar.csv")}
    surveys, assays = defaultdict(list), defaultdict(list)
    for r in rows(normalized / "survey.csv"):
        surveys[r["hole_id"]].append(r)
    for r in rows(normalized / "assay.csv"):
        assays[r["hole_id"]].append(r)
    source = PROJECT / f"data/raw/course-bundle-v0/实习6/ore{domain_number}_组合样0.str"
    with source.open(encoding="gb18030", newline="") as stream:
        composite_rows = list(csv.reader(stream))[2:]
    composites, lineage = [], []
    for source_row in composite_rows:
        if not source_row or source_row[0].strip() != "1":
            continue
        hole = source_row[5].strip()
        start, end = float(source_row[6]), float(source_row[7])
        terms, covered, supporting = [], 0.0, []
        for r in assays[hole]:
            overlap = max(0, min(end, float(r["to"]))-max(start, float(r["from"])))
            if overlap <= 0:
                continue
            raw = r["au_raw"]
            if raw == "N/A" or raw.startswith("<"):
                raise ValueError(f"Selected composite contains qualified/missing value: {hole} {start}")
            terms.append(overlap*float(raw))
            covered += overlap
            supporting.append({"sample_id": r["sample_id"], "source_line": int(r["source_line"]), "overlap_m": overlap, "au_raw": raw})
        if abs(covered-(end-start)) > 1e-8:
            raise ValueError(f"Incomplete interval coverage: {hole} {start}..{end}")
        grade = math.fsum(terms)/covered
        if abs(grade-float(source_row[4])) > 1e-4:
            raise ValueError(f"Course composite differs from raw assay weighting: {hole} {start}")
        x, y, z, _, _ = desurvey(collars[hole], surveys[hole], (start+end)/2)
        coordinate_error = math.dist((x, y, z), (float(source_row[2]), float(source_row[1]), float(source_row[3])))
        if coordinate_error > 0.001:
            raise ValueError(f"Course composite position mismatch: {hole} {start}: {coordinate_error}")
        # Existing course regression cap; no claim of statistical optimality.
        capped = min(grade, cap)
        composites.append((hole, start, end, x, y, z, capped))
        lineage.append({"hole_id": hole, "from_m": start, "to_m": end, "au_uncapped_gpt": grade,
                        "au_capped_gpt": capped, "cap_gpt": cap, "domain": domain,
                        "x": x, "y": y, "z": z,
                        "course_coordinate_error_m": coordinate_error, "raw_assay_support": supporting})
    # Verify that the existing cut file implements exactly the declared cap.
    cut_source = source.with_name(f"ore{domain_number}_组合样_cut.str")
    with cut_source.open(encoding="gb18030", newline="") as stream:
        cut_rows = [r for r in list(csv.reader(stream))[2:] if r and r[0].strip() == "1"]
    if len(cut_rows) != len(composites):
        raise ValueError("Cut and uncut composite counts differ")
    for item, cut in zip(lineage, cut_rows):
        if (item["hole_id"], item["from_m"], item["to_m"]) != (cut[5].strip(), float(cut[6]), float(cut[7])):
            raise ValueError("Cut composite interval identity differs")
        if abs(item["au_capped_gpt"]-float(cut[4])) > 1e-4:
            raise ValueError("Declared cap differs from course cut file")
    return composites, lineage


def prepare(run, domain="qv1"):
    composites, lineage = load_composites(domain)
    run.mkdir(exist_ok=False)
    domain_number = {"qv1": 1, "qv2": 2}[domain]
    cap = {"qv1": 21.0, "qv2": 13.0}[domain]
    template = (PROJECT / "surpac/experiments/idw_recorded.tcl").read_text(encoding="ascii")
    records, versions = {}, {}
    for stage, version in enumerate(("v0", "v1"), 1):
        directory = run / version
        directory.mkdir()
        shutil.copyfile(PROJECT / f"data/raw/course-bundle-v0/实习7/{domain}.mdl", directory / "model.mdl")
        for extension in ("str", "dtm"):
            shutil.copyfile(PROJECT / f"runs/solids-probe-02/ore.{extension}", directory / f"ore.{extension}")
        selected = [r for r in composites if version == "v1" or r[0] not in HELD_OUT]
        with (directory / "points.str").open("x", encoding="ascii", newline="\n") as stream:
            stream.write("points,,Course historical replay,\n0,0,0,0,0,0,0\n")
            for hole, start, end, x, y, z, grade in selected:
                stream.write(f"1,{y:.3f},{x:.3f},{z:.3f},{grade:.8f},{hole},{start:.3f},{end:.3f},,{end-start:.3f}\n")
            stream.write("0,0,0,0,\n0,0,0,0,END\n")
        estimate = template.replace('location="model/ore1.str"', 'location="points.str"')
        estimate = estimate.replace('"MODEL/ORE.DTM"', '"ore.dtm"').replace('outfile="idw_gui_baseline"', 'outfile="idw_parameters"')
        estimate = estimate.replace('numsam_att=""', 'numsam_att="\\u6837\\u54c1\\u6570\\u91cf"')
        estimate = estimate.replace('dist_att=""', 'dist_att="\\u6700\\u8fd1\\u8ddd\\u79bb"', 1)
        estimate = estimate.replace('avgdist_att=""', 'avgdist_att="\\u5e73\\u5747\\u8ddd\\u79bb"', 1)
        # QV2 has no stage attribute; grade/sample diagnostics identify estimates.
        if domain == "qv1":
            estimate = estimate.replace('classification_att=""', 'classification_att="\\u4f30\\u503c\\u6b21\\u6570"')
            estimate = estimate.replace('classification_value=""', f'classification_value="{stage}"')
        estimate = estimate.replace('"ore.dtm" "" "" "1" "1"',
                                    f'"ore.dtm" "" "" "{domain_number}" "{domain_number}"')
        (directory / "estimate.tcl").write_text(estimate, encoding="ascii")
        versions[version] = {"collar_selection_count": 28 if version == "v1" else 24,
                             f"{domain}_composites": len(selected),
                             f"{domain}_informing_holes": len({r[0] for r in selected})}
        for file in directory.iterdir():
            records[file.relative_to(run).as_posix()] = sha(file)
    shutil.copyfile(PROJECT / "surpac/experiments/course_replay.tcl", run / "replay.tcl")
    records["replay.tcl"] = sha(run / "replay.tcl")
    (run / "composite_lineage.json").write_text(json.dumps(lineage, ensure_ascii=False, indent=2), encoding="utf-8")
    records["composite_lineage.json"] = sha(run / "composite_lineage.json")
    plan = {"scenario": "COURSE_HISTORICAL_REPLAY_NOT_NEW_OBSERVATIONS", "domain": domain,
            "solid_object": domain_number, "solid_trisolation": domain_number, "versions": versions,
            "withheld_then_added_holes": sorted(HELD_OUT), "density": "missing_no_tonnage",
            "native_exe": EXE.as_posix(), "native_exe_sha256": sha(EXE), "input_files": records,
            "geometry": "Frozen full-course interpretation; grade-only replay, not blind geological validation",
            "estimate": {"method": "IDW2", "search_radius_m": 100, "min_samples": 3, "max_samples": 15,
                         "diagnostics_refreshed": True,
                         "max_samples_per_hole": 3, "discretization": [1, 1, 1], "estimation_cell_m": [10, 10, 5],
                         "cap_gpt": cap, "cap_basis": "Existing course cut file, regression choice, not validated for new mine"}}
    (run / "plan.json").write_text(json.dumps(plan, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"run": run.name, "status": "PREPARED", "versions": versions}))


def launch(run):
    plan = json.loads((run / "plan.json").read_text(encoding="utf-8"))
    child_env = None
    override = plan.get("driver_override_env")
    if override is not None:
        if set(override) != {"SURPAC2_PICTURE"} or override["SURPAC2_PICTURE"] not in ("msw/window0", "opengl2/window0"):
            raise ValueError("Unsupported graphics environment override")
        child_env = os.environ.copy()
        child_env.update(override)
    arguments = [str(EXE)]
    if "startup_translate" in plan:
        if plan["startup_translate"] != "native-config/translate.ssi" or plan["startup_translate"] not in plan["input_files"]:
            raise ValueError("Unsupported startup translation path")
        arguments += ["-trans", plan["startup_translate"]]
    if "startup_defaults" in plan:
        if plan["startup_defaults"] != "defaults-display.ssi" or "defaults-display.ssi" not in plan["input_files"]:
            raise ValueError("Unsupported startup defaults path")
        # Surpac 2020 can crash before macro entry on a long Unicode -defaults
        # argument. Its working directory already pins this checked local file.
        arguments += ["-defaults", "defaults-display.ssi"]
    arguments.append("replay.tcl")
    for name, expected in plan["input_files"].items():
        if sha(run / name) != expected:
            raise ValueError(f"Prepared input changed: {name}")
    if sha(EXE) != plan["native_exe_sha256"]:
        raise ValueError("Surpac executable changed")
    marker = run / "launch.json"
    plan_sha256 = sha(run / "plan.json")
    with marker.open("x", encoding="utf-8") as stream:
        json.dump({"state": "LAUNCHING", "plan_sha256": plan_sha256}, stream)
    with (run / "surpac.stdout.log").open("xb") as out, (run / "surpac.stderr.log").open("xb") as err:
        child = launch_surpac(arguments, root=PROJECT, cwd=run,
                              stdout=out, stderr=err, env=child_env)
    pid_start_time = read_process_start_time(child.pid)
    if pid_start_time is not None and child.poll() is not None:
        # The process handle returned by launch still identifies the original
        # child. Its exit makes a subsequent PID lookup unsafe to attribute.
        pid_start_time = None
    atomic_write_json(marker, {"state": "RUNNING", "pid": child.pid, "pid_start_time": pid_start_time,
                              "argv": arguments, "driver_override_env": override,
                              "execution_desktop": getattr(child, 'desktop_name', 'isolated_guest_desktop'),
                              "plan_sha256": plan_sha256})
    print(json.dumps({"run": run.name, "state": "RUNNING", "pid": child.pid}))


def resume_v1(run):
    """Resume the exact observed directory failure without repeating V0 writes."""
    receipt = (run / "native_receipt.tsv").read_text(encoding="utf-8")
    if "stage\tv0_completed\n" not in receipt or 'couldn\'t change working directory to "./v1"' not in receipt:
        raise ValueError("This resume applies only to the observed relative-directory failure")
    plan = json.loads((run / "plan.json").read_text(encoding="utf-8"))
    for name, expected in plan["input_files"].items():
        if name.startswith("v1/") and sha(run / name) != expected:
            raise ValueError(f"V1 input changed: {name}")
    if sha(EXE) != plan["native_exe_sha256"]:
        raise ValueError("Surpac executable changed")
    if (run / "v1/blocks.csv").exists():
        raise ValueError("V1 output already exists; reconcile before resuming")
    template = (PROJECT / "surpac/experiments/course_replay.tcl").read_text(encoding="ascii")
    template = template.replace("foreach version {v0 v1}", "foreach version {v1}")
    template = template.replace("native_receipt.tsv", "native_resume_v1.tsv")
    script = run / "resume_v1.tcl"
    with script.open("x", encoding="ascii") as stream:
        stream.write(template)
    marker = run / "resume_v1_launch.json"
    metadata = {"state": "LAUNCHING", "original_plan_sha256": sha(run / "plan.json"),
                "resume_script_sha256": sha(script), "preserved_v0_blocks_sha256": sha(run / "v0/blocks.csv"),
                "preserved_v0_model_sha256": sha(run / "v0/model.mdl")}
    with marker.open("x", encoding="utf-8") as stream:
        json.dump(metadata, stream)
    with (run / "resume_v1.stdout.log").open("xb") as out, (run / "resume_v1.stderr.log").open("xb") as err:
        child = launch_surpac([str(EXE), "resume_v1.tcl"], root=PROJECT, cwd=run,
                              stdout=out, stderr=err)
    metadata.update(state="RUNNING", pid=child.pid)
    marker.write_text(json.dumps(metadata), encoding="utf-8")
    print(json.dumps({"run": run.name, "state": "V1_RESUMING", "pid": child.pid, "v0_replayed": False}))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["prepare", "launch", "resume-v1"])
    parser.add_argument("run_id")
    parser.add_argument("--domain", choices=["qv1", "qv2"], default="qv1")
    args = parser.parse_args()
    if not re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", args.run_id):
        raise ValueError("Invalid run ID")
    run = PROJECT / "runs" / args.run_id
    if args.action == "prepare":
        prepare(run, args.domain)
    else:
        {"launch": launch, "resume-v1": resume_v1}[args.action](run)
