"""Compact filesystem contract for local geology workbench."""
from __future__ import annotations

import contextlib
import hashlib
import json
import os
from pathlib import Path
import re
import tempfile
import time
from typing import Any


REGISTERED_RECIPES = {"w1-yukon", "w2-changes", "map-bundle"}

ESTABLISHED_STATES = {
    "PREPARED",
    "LAUNCHING",
    "RUNNING",
    "CANCEL_REQUESTED",
    "CANCELLED",
    "SUCCEEDED",
    "FAILED",
    "UNKNOWN_REQUIRES_RECONCILIATION",
}

IDENTIFIER_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,79}")


def _validate_identifier(ident: str, name: str = "identifier") -> None:
    if not isinstance(ident, str) or not IDENTIFIER_RE.fullmatch(ident):
        raise ValueError(f"Invalid {name} '{ident}': must be strict lowercase alphanumeric and hyphen")


def canonical_json_dumps(obj: Any) -> str:
    """Serialize to canonical JSON without NaN or Inf."""
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False)


def canonical_json_bytes(obj: Any) -> bytes:
    """Encode canonical JSON to utf-8 bytes."""
    return canonical_json_dumps(obj).encode("utf-8")


def stream_sha256(path: Path) -> str:
    """Stream file contents and return SHA256 hex digest."""
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(65536):
            h.update(chunk)
    return h.hexdigest()


def write_atomic_json(target_path: Path, data: Any, exclusive: bool = False) -> None:
    """Atomic JSON write via same-directory temp+fsync+replace, or exclusive create for immutability."""
    target_path = Path(target_path)
    parent_dir = target_path.parent
    parent_dir.mkdir(parents=True, exist_ok=True)

    canonical_bytes = canonical_json_bytes(data)

    if exclusive:
        flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_BINARY", 0)
        fd = os.open(target_path, flags)
        try:
            with open(fd, "wb", closefd=True) as f:
                f.write(canonical_bytes)
                f.flush()
                os.fsync(f.fileno())
        except Exception:
            if target_path.exists():
                try:
                    target_path.unlink()
                except OSError:
                    pass
            raise
    else:
        prefix = f".tmp-{target_path.name}-"
        temp_fd, temp_path_str = tempfile.mkstemp(dir=parent_dir, prefix=prefix)
        temp_path = Path(temp_path_str)
        try:
            with open(temp_fd, "wb", closefd=True) as f:
                f.write(canonical_bytes)
                f.flush()
                os.fsync(f.fileno())
            os.replace(temp_path, target_path)
        except Exception:
            if temp_path.exists():
                try:
                    temp_path.unlink()
                except OSError:
                    pass
            raise


class LocalJobStore:
    """Filesystem-backed job store and release coordinator for local geology workbench."""

    def __init__(self, project_root: str | Path):
        self.project_root = Path(project_root).resolve()
        self.runs_dir = self.project_root / "runs"
        self.store_dir = self.runs_dir / "workbench-jobs"
        self.releases_dir = self.store_dir / "releases"
        self.lock_path = self.runs_dir / ".arcgis.lock"
        self.publish_lock_path = self.store_dir / ".publish.lock"
        self.current_pointer_path = self.store_dir / "current.json"
        self._owned_path(self.runs_dir)
        self._owned_path(self.store_dir)
        self._owned_path(self.releases_dir)

    def _owned_path(self, path: Path) -> Path:
        """Never redirect store writes through a symlink/junction, even within the project."""
        resolved=path.resolve()
        if resolved!=path.absolute() or not resolved.is_relative_to(self.project_root):
            raise ValueError(f"Store path is redirected outside its owned location: {path}")
        return path

    def _resolve_safe_path(self, rel_path: str | Path, must_exist: bool = False, must_be_file: bool = False) -> Path:
        """Resolve path strictly inside project_root, following symlinks and rejecting escapes."""
        if not rel_path:
            raise ValueError("Path must not be empty")
        p = Path(rel_path)
        if p.is_absolute() or p.drive:
            raise ValueError(f"Path must be project-relative: {rel_path}")

        root = self.project_root.resolve()
        resolved = (self.project_root / p).resolve()
        try:
            rel = resolved.relative_to(root)
            if str(rel) == ".":
                raise ValueError(f"Path points to project root itself: {rel_path}")
        except ValueError:
            raise ValueError(f"Path escapes project root: {rel_path}")

        if must_exist and not resolved.exists():
            raise FileNotFoundError(f"Path does not exist: {rel_path}")
        if must_be_file and resolved.exists() and not resolved.is_file():
            raise ValueError(f"Path is not a regular file: {rel_path}")

        return resolved

    def _job_dir(self, job_id: str) -> Path:
        _validate_identifier(job_id,"job_id")
        if job_id=="releases":
            raise ValueError("Job ID is reserved for release manifests")
        return self._owned_path(self.store_dir / job_id)

    def _job_meta_path(self, job_id: str) -> Path:
        return self._job_dir(job_id) / "job.json"

    def _plan_path(self, job_id: str) -> Path:
        return self._job_dir(job_id) / "plan.json"

    def _release_arcgis_lock(self, job_id: str, plan_sha256: str) -> bool:
        """Release .arcgis.lock ONLY after terminal evidence and exact owner/plan match."""
        if not self.lock_path.exists():
            return False
        try:
            content = self.lock_path.read_text(encoding="utf-8")
            data = json.loads(content)
            if data.get("job_id") == job_id and data.get("plan_sha256") == plan_sha256:
                self.lock_path.unlink()
                return True
            return False
        except Exception:
            return False

    @contextlib.contextmanager
    def _publication_lock(self, timeout_sec: float = 5.0):
        """Kernel-held publication lock; process death releases it without stale-file deletion."""
        self.store_dir.mkdir(parents=True, exist_ok=True)
        lock_file = self._owned_path(self.publish_lock_path)
        fd = os.open(lock_file, os.O_CREAT | os.O_RDWR | getattr(os, "O_BINARY", 0), 0o600)
        try:
            if os.fstat(fd).st_size == 0:
                os.write(fd, b"\0")
        except BaseException:
            os.close(fd)
            raise
        deadline = time.monotonic() + timeout_sec
        acquired = False
        if os.name == "nt":
            import msvcrt
            def lock():
                os.lseek(fd, 0, os.SEEK_SET)
                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            def lock():
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            while time.monotonic() < deadline:
                try:
                    lock()
                    acquired = True
                    break
                except OSError as e:
                    if e.errno not in (11, 13, 35, 36):
                        raise
                    time.sleep(0.02)
            if not acquired:
                raise RuntimeError(f"Could not acquire publication lock within {timeout_sec}s")
            yield
        finally:
            try:
                if acquired:
                    if os.name == "nt":
                        os.lseek(fd, 0, os.SEEK_SET)
                        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
                    else:
                        fcntl.flock(fd, fcntl.LOCK_UN)
            finally:
                os.close(fd)
            # Keep the same inode/path so competing descriptors cannot lock different files.

    def prepare(
        self,
        job_id: str,
        recipe: str,
        input_files: dict[str, str],
        parameters: dict[str, Any],
    ) -> dict[str, Any]:
        """Bind source file hashes, parameters and identity, freeze plan.json."""
        _validate_identifier(job_id, "job_id")
        if recipe not in REGISTERED_RECIPES:
            raise ValueError(f"Recipe '{recipe}' is not registered; must be one of {REGISTERED_RECIPES}")
        if not isinstance(input_files, dict):
            raise ValueError("input_files must be a mapping of label to project-relative file path")

        # Re-encode parameters to test canonical serializability without NaN/inf
        try:
            canonical_json_dumps(parameters)
        except Exception as e:
            raise ValueError(f"Invalid parameters: cannot serialize to canonical JSON: {e}")

        # Bind inputs and calculate hashes
        bound_inputs: dict[str, dict[str, str]] = {}
        root_res = self.project_root.resolve()
        for label, rel_path in sorted(input_files.items()):
            if not isinstance(label, str) or not label:
                raise ValueError(f"Invalid input label: {label}")
            fpath = self._resolve_safe_path(rel_path, must_exist=True, must_be_file=True)
            norm_rel = fpath.relative_to(root_res).as_posix()
            sha = stream_sha256(fpath)
            bound_inputs[label] = {"path": norm_rel, "sha256": sha}

        plan = {
            "job_id": job_id,
            "recipe": recipe,
            "input_files": bound_inputs,
            "parameters": parameters,
        }
        plan_bytes = canonical_json_bytes(plan)
        plan_sha256 = hashlib.sha256(plan_bytes).hexdigest()

        job_dir = self._job_dir(job_id)
        plan_path = self._plan_path(job_id)
        meta_path = self._job_meta_path(job_id)

        if plan_path.exists():
            # Idempotency check: same ID + identical plan is idempotent; altered plan rejected
            existing_plan_bytes = plan_path.read_bytes()
            existing_plan_sha = hashlib.sha256(existing_plan_bytes).hexdigest()
            if existing_plan_sha != plan_sha256:
                raise ValueError(f"Job {job_id} already exists with altered plan")
            existing_meta = json.loads(meta_path.read_text(encoding="utf-8")) if meta_path.exists() else {}
            return {
                "job_id": job_id,
                "recipe": recipe,
                "plan": json.loads(existing_plan_bytes.decode("utf-8")),
                "plan_sha256": existing_plan_sha,
                "state": existing_meta.get("state", "PREPARED"),
            }

        # New job: write frozen plan.json with exclusive create
        job_dir.mkdir(parents=True, exist_ok=True)
        write_atomic_json(plan_path, plan, exclusive=True)

        meta = {
            "job_id": job_id,
            "recipe": recipe,
            "plan_sha256": plan_sha256,
            "state": "PREPARED",
            "created_at": time.time(),
            "updated_at": time.time(),
        }
        write_atomic_json(meta_path, meta, exclusive=False)

        return {
            "job_id": job_id,
            "recipe": recipe,
            "plan": plan,
            "plan_sha256": plan_sha256,
            "state": "PREPARED",
        }

    def submit_intent(self, job_id: str, plan_sha256: str) -> dict[str, Any]:
        """Recheck hashes and frozen plan; acquire lock on first PREPARED submission, return existing without replay."""
        _validate_identifier(job_id, "job_id")
        meta_path = self._job_meta_path(job_id)
        plan_path = self._plan_path(job_id)
        if not meta_path.exists() or not plan_path.exists():
            raise FileNotFoundError(f"Job {job_id} has not been prepared")

        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        frozen_plan_bytes = plan_path.read_bytes()
        actual_plan_sha = hashlib.sha256(frozen_plan_bytes).hexdigest()
        if actual_plan_sha != plan_sha256:
            raise ValueError(f"Plan sha256 mismatch for job {job_id}: expected {plan_sha256}, got {actual_plan_sha}")

        frozen_plan = json.loads(frozen_plan_bytes.decode("utf-8"))
        # Recheck input file hashes on disk
        for label, info in frozen_plan.get("input_files", {}).items():
            fpath = self._resolve_safe_path(info["path"], must_exist=True, must_be_file=True)
            current_sha = stream_sha256(fpath)
            if current_sha != info["sha256"]:
                raise ValueError(f"Input file '{info['path']}' for label '{label}' modified since preparation")

        current_state = meta.get("state")
        if current_state != "PREPARED":
            # Any later submission returns existing job without launch replay
            return {
                "job_id": job_id,
                "plan_sha256": plan_sha256,
                "state": current_state,
                "launch_granted": False,
                **{k: v for k, v in meta.items() if k not in ("job_id", "plan_sha256", "state")},
            }

        # First PREPARED submission: acquire shared .arcgis.lock exclusively
        self.runs_dir.mkdir(parents=True, exist_ok=True)
        flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_BINARY", 0)
        try:
            fd = os.open(self.lock_path, flags)
        except FileExistsError:
            owner_str = ""
            try:
                owner_str = self.lock_path.read_text(encoding="utf-8")
            except Exception:
                pass
            raise RuntimeError(f"ArcGIS lock held by another owner: {owner_str}")
        except OSError as e:
            raise RuntimeError(f"Failed to acquire ArcGIS lock: {e}")

        lock_content = canonical_json_bytes({
            "job_id": job_id,
            "plan_sha256": plan_sha256,
            "acquired_at": time.time(),
        })
        with open(fd, "wb", closefd=True) as f:
            f.write(lock_content)
            f.flush()
            os.fsync(f.fileno())

        # Persist LAUNCHING intent
        meta["state"] = "LAUNCHING"
        meta["launch_intent_at"] = time.time()
        meta["updated_at"] = time.time()
        write_atomic_json(meta_path, meta, exclusive=False)

        return {
            "job_id": job_id,
            "plan_sha256": plan_sha256,
            "state": "LAUNCHING",
            "launch_granted": True,
            **{k: v for k, v in meta.items() if k not in ("job_id", "plan_sha256", "state")},
        }

    def mark_running(self, job_id: str, pid: int) -> dict[str, Any]:
        """Transition only LAUNCHING -> RUNNING; retain plan hash and PID."""
        _validate_identifier(job_id, "job_id")
        meta_path = self._job_meta_path(job_id)
        if not meta_path.exists():
            raise FileNotFoundError(f"Job {job_id} not found")

        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        if meta.get("state") != "LAUNCHING":
            raise ValueError(f"Cannot mark running: job {job_id} is in state {meta.get('state')}, not LAUNCHING")

        meta["state"] = "RUNNING"
        meta["pid"] = pid
        meta["running_at"] = time.time()
        meta["updated_at"] = time.time()
        write_atomic_json(meta_path, meta, exclusive=False)

        return {
            "job_id": job_id,
            "plan_sha256": meta.get("plan_sha256"),
            "state": "RUNNING",
            "pid": pid,
            **{k: v for k, v in meta.items() if k not in ("job_id", "plan_sha256", "state", "pid")},
        }

    def request_cancel(self, job_id: str) -> dict[str, Any]:
        """PREPARED->CANCELLED; RUNNING/LAUNCHING->CANCEL_REQUESTED with cancel.request; terminal unchanged."""
        _validate_identifier(job_id, "job_id")
        meta_path = self._job_meta_path(job_id)
        if not meta_path.exists():
            raise FileNotFoundError(f"Job {job_id} not found")

        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        current_state = meta.get("state")

        if current_state == "PREPARED":
            meta["state"] = "CANCELLED"
            meta["cancelled_at"] = time.time()
            meta["updated_at"] = time.time()
            write_atomic_json(meta_path, meta, exclusive=False)
        elif current_state in ("LAUNCHING", "RUNNING"):
            meta["state"] = "CANCEL_REQUESTED"
            meta["cancel_requested_at"] = time.time()
            meta["updated_at"] = time.time()
            write_atomic_json(meta_path, meta, exclusive=False)
            cancel_req_path = self._job_dir(job_id) / "cancel.request"
            write_atomic_json(cancel_req_path, {
                "job_id": job_id,
                "requested_at": time.time(),
            }, exclusive=False)
        # Terminal states (SUCCEEDED, CANCELLED, FAILED) and UNKNOWN remain unchanged

        return {
            "job_id": job_id,
            "plan_sha256": meta.get("plan_sha256"),
            "state": meta.get("state"),
            **{k: v for k, v in meta.items() if k not in ("job_id", "plan_sha256", "state")},
        }

    def reconcile(self, job_id: str, process_alive: bool, receipt_path: str | None = None) -> dict[str, Any]:
        """Reconcile job state from receipt and process status; manage terminal transitions and lock release."""
        _validate_identifier(job_id, "job_id")
        meta_path = self._job_meta_path(job_id)
        if not meta_path.exists():
            raise FileNotFoundError(f"Job {job_id} not found")

        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        current_state = meta.get("state")
        plan_sha256 = meta.get("plan_sha256")

        if current_state == "PREPARED":
            return meta

        if current_state == "SUCCEEDED":
            # Recheck accepted artifact hashes; drift must not retain false success
            artifacts = meta.get("artifact_sha256", {})
            drift = False
            for art_rel, exp_sha in artifacts.items():
                try:
                    art_p = self._resolve_safe_path(art_rel, must_exist=True, must_be_file=True)
                    if stream_sha256(art_p) != exp_sha:
                        drift = True
                        break
                except Exception:
                    drift = True
                    break
            if drift:
                meta["state"] = "FAILED"
                meta["error"] = "Artifact drift detected on terminal-success reconciliation"
                meta["updated_at"] = time.time()
                write_atomic_json(meta_path, meta, exclusive=False)
            return meta

        if current_state in ("FAILED", "CANCELLED"):
            return meta

        # Inspect receipt if provided
        receipt_obj: dict[str, Any] | None = None
        if receipt_path is not None:
            try:
                rpath = self._resolve_safe_path(receipt_path, must_exist=True, must_be_file=True)
                rdata = json.loads(rpath.read_text(encoding="utf-8"))
                if rdata.get("job_id") == job_id and rdata.get("plan_sha256") == plan_sha256:
                    receipt_obj = rdata
            except Exception:
                receipt_obj = None

        if receipt_obj is not None:
            rcpt_state = str(receipt_obj.get("state", "")).lower()
            if rcpt_state == "completed":
                verif_status = str(receipt_obj.get("verification_status", ""))
                artifacts = receipt_obj.get("artifact_sha256")
                if verif_status.startswith("PASS") and isinstance(artifacts, dict) and artifacts:
                    all_match = True
                    root_res = self.project_root.resolve()
                    normalized_artifacts: dict[str, str] = {}
                    for art_rel, exp_sha in artifacts.items():
                        try:
                            art_p = self._resolve_safe_path(art_rel, must_exist=True, must_be_file=True)
                            if stream_sha256(art_p) != exp_sha:
                                all_match = False
                                break
                            norm_key = art_p.relative_to(root_res).as_posix()
                            normalized_artifacts[norm_key] = exp_sha
                        except Exception:
                            all_match = False
                            break
                    if all_match:
                        meta["state"] = "SUCCEEDED"
                        meta["artifact_sha256"] = normalized_artifacts
                        meta["verification_status"] = verif_status
                        meta["completed_at"] = time.time()
                        meta["updated_at"] = time.time()
                        write_atomic_json(meta_path, meta, exclusive=False)
                        self._release_arcgis_lock(job_id, plan_sha256)
                        return meta
            elif rcpt_state == "failed":
                meta["state"] = "FAILED"
                meta["error"] = receipt_obj.get("error", "Job failed according to receipt")
                meta["updated_at"] = time.time()
                write_atomic_json(meta_path, meta, exclusive=False)
                self._release_arcgis_lock(job_id, plan_sha256)
                return meta
            elif rcpt_state == "cancelled":
                meta["state"] = "CANCELLED"
                meta["updated_at"] = time.time()
                write_atomic_json(meta_path, meta, exclusive=False)
                self._release_arcgis_lock(job_id, plan_sha256)
                return meta

        # No terminal receipt accepted
        if process_alive:
            return meta
        else:
            meta["state"] = "UNKNOWN_REQUIRES_RECONCILIATION"
            meta["updated_at"] = time.time()
            write_atomic_json(meta_path, meta, exclusive=False)
            return meta

    def publish_pair(
        self,
        release_id: str,
        artifact_paths: list[str],
        verification_path: str,
        expected_current_sha256: str | None = None,
    ) -> dict[str, Any]:
        """Publish immutable release manifest and CAS-update current.json under publication lock."""
        _validate_identifier(release_id, "release_id")
        if not artifact_paths:
            raise ValueError("artifact_paths cannot be empty")

        verif_p = self._resolve_safe_path(verification_path, must_exist=True, must_be_file=True)
        verif_data = json.loads(verif_p.read_text(encoding="utf-8"))
        v_status = str(verif_data.get("status") or verif_data.get("verification_status") or "")
        if not v_status.startswith("PASS"):
            raise ValueError(f"Verification status '{v_status}' does not begin with PASS")

        verif_artifacts = verif_data.get("artifact_sha256")
        if not isinstance(verif_artifacts, dict):
            raise ValueError("Verification file missing 'artifact_sha256' mapping")

        root_res = self.project_root.resolve()
        resolved_artifacts: dict[str, str] = {}
        for art_rel in artifact_paths:
            art_p = self._resolve_safe_path(art_rel, must_exist=True, must_be_file=True)
            actual_sha = stream_sha256(art_p)
            norm_key = art_p.relative_to(root_res).as_posix()

            # Check coverage in verification_artifacts
            matched_key = None
            for k in (norm_key, str(art_rel), Path(art_rel).as_posix()):
                if k in verif_artifacts:
                    matched_key = k
                    break
            if matched_key is None:
                raise ValueError(f"Artifact {norm_key} not covered in verification artifact_sha256")
            if verif_artifacts[matched_key] != actual_sha:
                raise ValueError(f"Hash mismatch for artifact {norm_key}: current {actual_sha} != {verif_artifacts[matched_key]}")

            resolved_artifacts[norm_key] = actual_sha

        verif_sha = stream_sha256(verif_p)
        verif_rel = verif_p.relative_to(root_res).as_posix()

        manifest = {
            "release_id": release_id,
            "artifacts": resolved_artifacts,
            "verification": {
                "path": verif_rel,
                "sha256": verif_sha,
                "status": v_status,
            },
            "created_at": time.time(),
        }

        rel_dir = self._owned_path(self.releases_dir / release_id)
        manifest_path = rel_dir / "manifest.json"

        with self._publication_lock():
            # CAS check against current.json
            current_path = self.current_pointer_path
            if current_path.exists():
                prior_bytes = current_path.read_bytes()
                actual_prior_sha = hashlib.sha256(prior_bytes).hexdigest()
            else:
                actual_prior_sha = None

            if actual_prior_sha != expected_current_sha256:
                raise ValueError(
                    f"CAS mismatch on publish_pair: expected {expected_current_sha256}, actual {actual_prior_sha}"
                )

            # Write immutable release manifest with exclusive create
            rel_dir.mkdir(parents=True, exist_ok=True)
            write_atomic_json(manifest_path, manifest, exclusive=True)
            manifest_sha = hashlib.sha256(canonical_json_bytes(manifest)).hexdigest()

            pointer_data = {
                "release_id": release_id,
                "manifest_sha256": manifest_sha,
                "updated_at": time.time(),
            }
            write_atomic_json(current_path, pointer_data, exclusive=False)
            new_current_sha = hashlib.sha256(current_path.read_bytes()).hexdigest()

        return {
            "release_id": release_id,
            "manifest": manifest,
            "manifest_sha256": manifest_sha,
            "current_sha256": new_current_sha,
        }

    def restore(self, release_id: str, expected_current_sha256: str) -> dict[str, Any]:
        """Revalidate old release and restore current.json pointer without modifying models or observations."""
        _validate_identifier(release_id, "release_id")
        manifest_path = self._owned_path(self.releases_dir / release_id) / "manifest.json"
        if not manifest_path.exists():
            raise FileNotFoundError(f"Release manifest not found for {release_id}")

        manifest_bytes = manifest_path.read_bytes()
        manifest = json.loads(manifest_bytes.decode("utf-8"))

        # Revalidate verification file
        verif_info = manifest.get("verification", {})
        verif_p = self._resolve_safe_path(verif_info.get("path", ""), must_exist=True, must_be_file=True)
        if stream_sha256(verif_p) != verif_info.get("sha256"):
            raise ValueError("Verification file hash changed since release")
        v_data = json.loads(verif_p.read_text(encoding="utf-8"))
        v_status = str(v_data.get("status") or v_data.get("verification_status") or "")
        if not v_status.startswith("PASS"):
            raise ValueError(f"Verification status '{v_status}' does not begin with PASS")

        # Revalidate artifacts
        for art_rel, exp_sha in manifest.get("artifacts", {}).items():
            art_p = self._resolve_safe_path(art_rel, must_exist=True, must_be_file=True)
            if stream_sha256(art_p) != exp_sha:
                raise ValueError(f"Artifact {art_rel} hash changed since release")

        manifest_sha = hashlib.sha256(manifest_bytes).hexdigest()

        with self._publication_lock():
            current_path = self.current_pointer_path
            if current_path.exists():
                prior_bytes = current_path.read_bytes()
                actual_prior_sha = hashlib.sha256(prior_bytes).hexdigest()
            else:
                actual_prior_sha = None

            if actual_prior_sha != expected_current_sha256:
                raise ValueError(
                    f"CAS mismatch on restore: expected {expected_current_sha256}, actual {actual_prior_sha}"
                )

            pointer_data = {
                "release_id": release_id,
                "manifest_sha256": manifest_sha,
                "restored_at": time.time(),
            }
            write_atomic_json(current_path, pointer_data, exclusive=False)
            new_current_sha = hashlib.sha256(current_path.read_bytes()).hexdigest()

        return {
            "release_id": release_id,
            "manifest": manifest,
            "manifest_sha256": manifest_sha,
            "current_sha256": new_current_sha,
        }
