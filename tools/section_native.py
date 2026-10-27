"""Fixed section plot in a dedicated owned Surpac process, sharing the writer lock.

The existing interactive session is never switched into plot-preview mode.
This is a process boundary for recovery, not an OS security sandbox.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import subprocess

from section_delivery import compute_sha256, finalize_delivery, scoped_path
from surpac_bridge.datasets import write_json
from surpac_bridge.native import SURPAC_EXE, identifier, process_alive
from surpac_bridge.native_lock import acquire_native_lock, release_native_lock
from surpac_bridge.session import _process_identity
from surpac_bridge.native_process import launch_surpac


def run_plot(project: Path, delivery_id: str, command_id: str) -> dict:
    project = project.resolve()
    folder = scoped_path(project, f"runs/section-delivery/{identifier(delivery_id)}/native")
    marker = folder / "plot_job.json"
    command_id = identifier(command_id)
    if marker.exists():
        job = json.loads(marker.read_text(encoding="utf8"))
        if job["command_id"] != command_id:
            raise ValueError("Existing plot belongs to a different command; do not replay")
        return reconcile_plot(project, folder)
    finalize_delivery(folder.parent, project)  # Verify prepared inputs/outputs before execution.
    prepared = json.loads((folder.parent / "delivery_receipt.json").read_text(encoding="utf8"))
    script = folder / "native_plot.tcl"
    if compute_sha256(script) != prepared["native_script_sha256"]:
        raise ValueError("Prepared native script changed")
    # Existing checked project copy. Never change installation/global defaults.
    defaults = project / "runs/companion-native-20261023-01/defaults-display.ssi"
    target_defaults = folder / "defaults-display.ssi"
    defaults_bytes = defaults.read_bytes().replace(b"report=internal", b"report=stderr")
    if target_defaults.exists():
        if target_defaults.is_symlink() or target_defaults.read_bytes() != defaults_bytes:
            raise ValueError("Prepared plotting defaults changed; refusing to overwrite")
    else:
        with target_defaults.open("xb") as stream:
            stream.write(defaults_bytes)
    signature = hashlib.sha256((delivery_id + command_id + compute_sha256(script)).encode()).hexdigest()
    owner = "section-" + signature[:24]
    acquire_native_lock(project, {"run_id": owner, "token": signature, "delivery_id": delivery_id,
                                  "command_id": command_id, "scope": "dedicated_plot_process"})
    job = {"state": "LAUNCHING", "command_id": command_id, "delivery_id": delivery_id,
           "owner": owner, "token": signature, "exe_sha256": compute_sha256(SURPAC_EXE),
           "script_sha256": compute_sha256(script), "defaults_sha256": compute_sha256(target_defaults),
           "execution_scope": "dedicated_plot_process", "source_originals_written": False}
    write_json(marker, job)  # A recorded launch is never blindly repeated.
    env = os.environ.copy()
    env["SURPAC2_PICTURE"] = "msw/window0"
    try:
        with (folder / "plot.stdout.log").open("xb") as stdout, (folder / "plot.stderr.log").open("xb") as stderr:
            process = launch_surpac([str(SURPAC_EXE), "-defaults", "defaults-display.ssi", "native_plot.tcl"],
                root=project,cwd=folder,env=env,stdout=stdout,stderr=stderr)
        identity = _process_identity(process.pid)
        job.update(state="RUNNING", pid=process.pid, start_time=str(identity[1]) if identity else None)
        write_json(marker, job)
        try:
            code = process.wait(timeout=120)
        except subprocess.TimeoutExpired:
            return {"state": "RUNNING", "job": job,
                    "next_action": "Read the same delivery; do not resubmit or kill unrelated sessions"}
        job.update(exit_code=code, process_exit_observed=True)
        write_json(marker, job)
        return reconcile_plot(project, folder)
    except OSError as error:
        job.update(state="FAILED", error=str(error))
        write_json(marker, job)
        release_native_lock(project, owner, signature)
        raise


def reconcile_plot(project: Path, folder: Path) -> dict:
    marker = folder / "plot_job.json"
    job = json.loads(marker.read_text(encoding="utf8"))
    if job.get("process_exit_observed") is not True:
        alive = process_alive(job.get("pid", 0))
        identity = _process_identity(job["pid"]) if alive is True else None
        if alive is False or (identity and job.get("start_time") and str(identity[1]) != job["start_time"]):
            job["process_exit_observed"] = True
        else:
            return {"state": "RUNNING" if alive is True else "UNKNOWN_REQUIRES_RECONCILIATION", "job": job}
    # Native execution ended; preserving a failure must not permanently block useful work.
    release_native_lock(project, job["owner"], job["token"])
    if not (folder / "native_plot_receipt.tsv").is_file():
        job.update(state="FAILED", error="Owned process ended without a terminal native plot receipt")
        write_json(marker, job)
        return {"state": "FAILED", "job": job}
    try:
        delivery = finalize_delivery(folder.parent, project)
        if delivery.get("status") != "VERIFIED_PACKAGE_FILES":
            raise ValueError("Owned process ended without a verified complete native plot")
        if job.get("exit_code") not in (None, 0):
            raise ValueError(f"Owned native plot exited with code {job['exit_code']}")
        job.update(state="SUCCEEDED", native_receipt_sha256=compute_sha256(folder / "native_plot_receipt.tsv"))
        write_json(marker, job)
        return {"state": "SUCCEEDED", "job": job, "delivery": delivery}
    except (ValueError, OSError) as error:
        job.update(state="FAILED", error=str(error))
        write_json(marker, job)
        return {"state": "FAILED", "job": job}
