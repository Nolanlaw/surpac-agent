"""One fixed native string roundtrip, immutable plans, and checked job receipts.

This verifies functional behaviour of the existing installation. It does not
validate licence provenance and does not alter licence configuration.
"""
from __future__ import annotations

import csv
import ctypes
import json
import os
import re
from pathlib import Path

from .datasets import number, sha256, write_json
from .native_lock import acquire_native_lock, release_native_lock
from .native_process import launch_surpac

from .runtime import surpac_executable

SURPAC_EXE = surpac_executable()
TEMPLATE = "surpac/experiments/roundtrip_candidate.tcl"
DATASETS = ("b0-string", "t-geometry")


def dataset_path(project: Path, dataset_id: str) -> Path:
    if dataset_id not in DATASETS:
        raise ValueError("Dataset is outside the fixed P0 geometry registry")
    return project / "data/raw" / dataset_id / "input.str"


def identifier(value: str) -> str:
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,79}", value):
        raise ValueError("Invalid project artifact ID")
    return value


def digest(value: dict) -> str:
    import hashlib
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"),
                                     ensure_ascii=True, allow_nan=False).encode()).hexdigest()


def read_string(path: Path) -> list[dict]:
    """ASCII STR geometry is string,Y,X,Z; preserve point order and segment breaks."""
    lines = path.read_bytes().decode("gb18030").splitlines()
    if len(lines) < 4:
        raise ValueError("Truncated STR")
    axis = next(csv.reader([lines[1]]))
    if len(axis) < 7 or number(axis[0]) != 0:
        raise ValueError("Invalid STR axis record")
    rows = []
    segments = {}
    active = None
    ended = False
    for line_no, line in enumerate(lines[2:], 3):
        if not line.strip():
            continue
        fields = [x.strip() for x in next(csv.reader([line]))]
        if ended:
            raise ValueError("Data after STR END")
        sid = int(fields[0])
        if sid == 0:
            active = None
            ended = any(x.upper() == "END" for x in fields[1:])
            continue
        if sid < 0 or len(fields) < 4:
            raise ValueError(f"Invalid STR point at line {line_no}")
        if any(fields[4:]):
            raise ValueError("This P0 geometry tool does not yet validate nonempty point attributes")
        if active != sid:
            segments[sid] = segments.get(sid, -1) + 1
            point_index = 0
            active = sid
        rows.append({"string_id": sid, "segment_id": segments[sid], "point_index": point_index,
                     "x": number(fields[2]), "y": number(fields[1]), "z": number(fields[3])})
        point_index += 1
    if not ended or not rows:
        raise ValueError("STR is empty or lacks END")
    return rows


def read_receipt(path: Path) -> dict:
    values = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if "\t" in line:
            key, value = line.split("\t", 1)
            values[key] = value
    return values


def verify_native(project: Path, run_id: str) -> dict:
    run = project / "runs" / identifier(run_id)
    receipt = read_receipt(run / "native_receipt.tsv")
    if receipt.get("state") != "completed":
        raise ValueError(f"Native execution not completed: {receipt.get('state')}, {receipt.get('error')}")
    source = read_string(run / "input.str")
    exported = read_string(run / "output.str")
    with (run / "points.csv").open(encoding="utf-8", newline="") as stream:
        native = [{**{k: int(v) for k, v in r.items() if k in ("string_id", "segment_id", "point_index")},
                   **{k: number(r[k]) for k in ("x", "y", "z")}} for r in csv.DictReader(stream)]
    envelope_path = run / "plan.json"
    dataset_id = "b0-string"
    if envelope_path.exists():
        envelope = json.loads(envelope_path.read_text(encoding="utf-8"))
        if digest(envelope["plan"]) != envelope["plan_sha256"]:
            raise ValueError("Run plan hash mismatch")
        dataset_id = envelope["plan"]["dataset_id"]
        if sha256(run / "roundtrip.tcl") != envelope["plan"]["macro_sha256"]:
            raise ValueError("Staged macro does not match the plan")
    expected_sha = sha256(dataset_path(project, dataset_id))
    frozen = json.loads((project / f"data/manifests/{dataset_id}.json").read_text(encoding="utf-8"))
    if expected_sha != frozen["sha256"] or sha256(run / "input.str") != expected_sha:
        raise ValueError("Run input does not match the frozen B0 source")
    if len(source) != len(exported) or len(source) != len(native):
        raise ValueError("Independent/native/export point counts differ")
    maximum_error = 0.0
    for reference, output, observed in zip(source, exported, native, strict=True):
        for candidate in (output, observed):
            if any(reference[k] != candidate[k] for k in ("string_id", "segment_id", "point_index")):
                raise ValueError("String/segment/point identity or ordering changed")
            maximum_error = max(maximum_error, *(abs(reference[k] - candidate[k]) for k in ("x", "y", "z")))
    # Local source and text export both store 3 decimals; half of the export unit.
    tolerance = 0.0005
    if maximum_error > tolerance + 1e-12:
        raise ValueError(f"Coordinate error {maximum_error} exceeds {tolerance}")
    segment_count = len({(r["string_id"], r["segment_id"]) for r in source})
    string_count = len({r["string_id"] for r in source})
    for key, count in (("point_count", len(source)), ("reread_point_count", len(source)),
                       ("segment_count", segment_count), ("string_count", string_count)):
        if int(receipt[key]) != count:
            raise ValueError(f"Native receipt {key} disagrees with independent calculation")
    result = {"status": "PASS", "claim": "geometry_functional_roundtrip_only", "run_id": run_id, "dataset_id": dataset_id,
              "point_count": len(source), "segment_count": segment_count, "string_count": string_count,
              "max_coordinate_error": maximum_error, "coordinate_tolerance": tolerance,
              "coordinate_contract": "STR=string,Y,X,Z; CSV=string,segment,point,X,Y,Z",
              "bbox": {k: [min(p[k] for p in source), max(p[k] for p in source)] for k in ("x", "y", "z")},
              "native_receipt": receipt, "canonical_geometry_sha256": digest({"points": source}),
              "licence_provenance_verified": False,
              "licence_note": "User reports an unlicensed installation; API state is not proof of entitlement",
              "artifacts": {name: {"sha256": sha256(run / name), "bytes": (run / name).stat().st_size}
                            for name in ("input.str", "roundtrip.tcl", "output.str", "points.csv", "native_receipt.tsv")}}
    write_json(run / "checks/independent.json", result)
    return result


def plan_native(project: Path, run_id: str, dataset_id: str = "b0-string") -> dict:
    identifier(run_id)
    source = dataset_path(project, dataset_id)
    frozen = json.loads((project / f"data/manifests/{dataset_id}.json").read_text(encoding="utf-8"))
    if sha256(source) != frozen["sha256"]:
        raise ValueError("Frozen input changed")
    read_string(source)
    plan = {"schema": "surpac-ab/geometry-test-plan/v1", "run_id": run_id,
            "scope": "existing_installation_geometry_functional_test",
            "dataset_id": dataset_id, "input": f"data/raw/{dataset_id}/input.str", "input_sha256": sha256(source),
            "macro": TEMPLATE, "macro_sha256": sha256(project / TEMPLATE),
            "exe": SURPAC_EXE.as_posix(), "exe_sha256": sha256(SURPAC_EXE),
            "licence_provenance_verified": False,
            "authorization_source": "User requested project implementation on 2026-10-20; existing-installation functional tests only, no licence changes",
            "postconditions": ["native completed receipt", "nonempty native STR reopened in Surpac",
                               "independent geometry and identity match", "raw input unchanged"]}
    envelope = {"plan": plan, "plan_sha256": digest(plan)}
    target = project / "plans" / f"{run_id}.json"
    if target.exists() and json.loads(target.read_text(encoding="utf-8")) != envelope:
        raise ValueError("Plan ID already bound to different inputs; use a new run ID")
    write_json(target, envelope)
    return envelope


def process_alive(pid: int) -> bool | None:
    if os.name != "nt":
        try:
            os.kill(pid, 0)
            return True
        except ProcessLookupError:
            return False
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.argtypes = (ctypes.c_ulong, ctypes.c_int, ctypes.c_ulong)
    kernel.OpenProcess.restype = ctypes.c_void_p
    kernel.GetExitCodeProcess.argtypes = (ctypes.c_void_p, ctypes.POINTER(ctypes.c_ulong))
    kernel.CloseHandle.argtypes = (ctypes.c_void_p,)
    handle = kernel.OpenProcess(0x1000, 0, pid)
    if not handle:
        return False if ctypes.get_last_error() == 87 else None
    try:
        code = ctypes.c_ulong()
        return code.value == 259 if kernel.GetExitCodeProcess(handle, ctypes.byref(code)) else None
    finally:
        kernel.CloseHandle(handle)


def release_owned_lock(project: Path, run_id: str) -> None:
    release_native_lock(project, run_id)


def get_job(project: Path, run_id: str) -> dict:
    run = project / "runs" / identifier(run_id)
    job = json.loads((run / "job.json").read_text(encoding="utf-8"))
    if job["state"] == "SUCCEEDED":
        previous = json.loads((run / job["checks"]).read_text(encoding="utf-8"))
        if any(not (run / name).is_file() or sha256(run / name) != item["sha256"]
               for name, item in previous["artifacts"].items()):
            job.update(state="FAILED", error="Previously validated artifact changed or disappeared")
            write_json(run / "job.json", job)
        release_owned_lock(project, run_id)
        return job
    if job["state"] == "FAILED":
        release_owned_lock(project, run_id)
        return job
    native_path = run / "native_receipt.tsv"
    receipt = read_receipt(native_path) if native_path.exists() else {}
    if receipt.get("state") == "completed":
        job["state"] = "VALIDATING"
        try:
            checks = verify_native(project, run_id)
            job.update(state="SUCCEEDED", checks="checks/independent.json",
                       claim=checks["claim"], licence_provenance_verified=False)
        except (OSError, ValueError, KeyError) as error:
            job.update(state="FAILED", error=str(error))
    elif receipt.get("state") == "failed":
        job.update(state="FAILED", error=receipt.get("error"))
    elif not job.get("pid") or process_alive(job["pid"]) is not True:
        job.update(state="UNKNOWN_REQUIRES_RECONCILIATION", error="No completed native receipt and live owned process not confirmed")
    else:
        job["state"] = "RUNNING"
    write_json(run / "job.json", job)
    if job["state"] in ("SUCCEEDED", "FAILED"):
        release_owned_lock(project, run_id)
    return job


def submit_job(project: Path, run_id: str) -> dict:
    identifier(run_id)
    envelope = json.loads((project / "plans" / f"{run_id}.json").read_text(encoding="utf-8"))
    plan = envelope["plan"]
    if digest(plan) != envelope["plan_sha256"] or plan["run_id"] != run_id:
        raise ValueError("Plan hash/identity mismatch")
    expected_input = dataset_path(project, plan["dataset_id"]).relative_to(project).as_posix()
    if plan["macro"] != TEMPLATE or plan["exe"] != SURPAC_EXE.as_posix() or plan["input"] != expected_input:
        raise ValueError("Plan is outside the fixed P0 functional test scope")
    for source, key in ((project / plan["input"], "input_sha256"),
                        (project / TEMPLATE, "macro_sha256"), (SURPAC_EXE, "exe_sha256")):
        if sha256(source) != plan[key]:
            raise ValueError(f"Stale plan: {key}")
    run = project / "runs" / run_id
    if (run / "job.json").exists():
        old = get_job(project, run_id)
        if old["plan_sha256"] != envelope["plan_sha256"]:
            raise ValueError("Existing job belongs to another plan")
        return old  # Idempotent: never replays a launch, including uncertain launches.
    if run.exists():
        raise ValueError("Run directory already exists without this job: reconcile or choose a new ID")
    acquire_native_lock(project, {"run_id": run_id, "plan_sha256": envelope["plan_sha256"]})
    # Persist intent before launch. An interrupted launch is reconciled, never replayed.
    run.mkdir()
    (run / "input.str").write_bytes((project / plan["input"]).read_bytes())
    (run / "roundtrip.tcl").write_bytes((project / TEMPLATE).read_bytes())
    write_json(run / "plan.json", envelope)
    job = {"run_id": run_id, "state": "LAUNCHING", "plan_sha256": envelope["plan_sha256"],
           "execution_mode": "automatic_cli_macro", "licence_provenance_verified": False}
    write_json(run / "job.json", job)
    try:
        with (run / "launcher.stdout.log").open("wb") as out, (run / "launcher.stderr.log").open("wb") as err:
            process = launch_surpac([str(SURPAC_EXE), "roundtrip.tcl"], root=project, cwd=run,
                                    stdout=out, stderr=err)
        job.update(state="RUNNING", pid=process.pid,
                   execution_desktop=getattr(process,'desktop_name','isolated_guest_desktop'))
    except OSError as error:
        job.update(state="FAILED", error=str(error))
    write_json(run / "job.json", job)
    return get_job(project, run_id)
