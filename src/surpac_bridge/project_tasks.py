"""Finite, project-local composition of registered workbench actions."""
from __future__ import annotations

import datetime
import hashlib
import json
import os
from pathlib import Path

from .workbench_jobs import canonical_json_bytes, write_atomic_json


_IDENTIFIER_CHARS = frozenset("abcdefghijklmnopqrstuvwxyz0123456789-")
_FAILURE_STATUSES = frozenset(
    {"FAILED", "ERROR", "REJECTED", "CANCELLED", "CANCELED"}
)
_SUCCESS_STATUSES = frozenset(
    {"SUCCEEDED", "SUCCESS", "COMPLETED", "COMPLETE", "DONE"}
)
_UNKNOWN_STATUSES = frozenset(
    {
        "UNKNOWN",
        "UNKNOWN_REQUIRES_RECONCILIATION",
        "TIMEOUT",
        "TIMED_OUT",
        "INDETERMINATE",
    }
)


def _now() -> str:
    return datetime.datetime.now(datetime.timezone.utc).isoformat().replace(
        "+00:00", "Z"
    )


def _canonical_copy(value):
    """Return a JSON-only detached value, rejecting NaN, infinities and objects."""
    return json.loads(canonical_json_bytes(value).decode("utf-8"))


def _sha256(value) -> str:
    return hashlib.sha256(canonical_json_bytes(value)).hexdigest()


def _validate_identifier(value, name: str) -> str:
    if (
        not isinstance(value, str)
        or not value
        or len(value) > 80
        or value[0] not in _IDENTIFIER_CHARS - {"-"}
        or any(character not in _IDENTIFIER_CHARS for character in value)
    ):
        raise ValueError(
            f"Invalid {name}: use 1-80 lowercase letters, digits or hyphens"
        )
    return value


def _validate_version(value) -> str:
    if (
        not isinstance(value, str)
        or not value
        or len(value) > 80
        or value[0] not in _IDENTIFIER_CHARS - {"-"}
        or any(character not in _IDENTIFIER_CHARS for character in value)
    ):
        raise ValueError(
            "Invalid version: use 1-80 lowercase letters, digits or hyphens"
        )
    return value


class _WriterLock:
    """Short, cross-process exclusive lock released by the OS on process exit."""

    def __init__(self, path: Path):
        self.path = path
        self.fd = None
        self.lock_module = None

    def __enter__(self):
        self.fd = os.open(
            self.path,
            os.O_CREAT | os.O_RDWR | getattr(os, "O_BINARY", 0),
            0o600,
        )
        try:
            if os.fstat(self.fd).st_size == 0:
                os.write(self.fd, b"\0")
            os.lseek(self.fd, 0, os.SEEK_SET)
            if os.name == "nt":
                self.lock_module = __import__("msvcrt")
                self.lock_module.locking(
                    self.fd, self.lock_module.LK_NBLCK, 1
                )
            else:
                self.lock_module = __import__("fcntl")
                self.lock_module.flock(
                    self.fd,
                    self.lock_module.LOCK_EX | self.lock_module.LOCK_NB,
                )
        except OSError as error:
            os.close(self.fd)
            self.fd = None
            raise RuntimeError("Another project task writer is active") from error
        except BaseException:
            os.close(self.fd)
            self.fd = None
            raise
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        if self.fd is None:
            return False
        try:
            os.lseek(self.fd, 0, os.SEEK_SET)
            if os.name == "nt":
                self.lock_module.locking(
                    self.fd, self.lock_module.LK_UNLCK, 1
                )
            else:
                self.lock_module.flock(self.fd, self.lock_module.LOCK_UN)
        finally:
            os.close(self.fd)
            self.fd = None
        return False


class ProjectTaskStore:
    """Persist and execute finite plans using only explicitly registered actions.

    The root task status describes the action sequence. Each action's original
    status remains in its receipt, so a returned RUNNING status does not claim
    the underlying native work has finished.
    """

    def __init__(self, project_root, actions):
        self.project_root = Path(project_root).resolve()
        if not self.project_root.exists() or not self.project_root.is_dir():
            raise ValueError("project_root must be an existing directory")
        if not isinstance(actions, dict):
            raise ValueError("actions must be a mapping of names to callables")
        self.actions = dict(actions)
        for name, action in self.actions.items():
            if not isinstance(name, str) or not name or not callable(action):
                raise ValueError("every registered action needs a name and callable")

        self.runs_dir = self.project_root / "runs"
        self.store_dir = self.runs_dir / "project-tasks"
        self.tasks_dir = self.store_dir / "tasks"
        self.recipes_dir = self.store_dir / "recipes"
        self.knowledge_dir = self.store_dir / "knowledge"
        self.lock_path = self.store_dir / ".writer.lock"
        for path in (
            self.runs_dir,
            self.store_dir,
            self.tasks_dir,
            self.recipes_dir,
            self.knowledge_dir,
            self.lock_path,
        ):
            self._owned_path(path)

    def _owned_path(self, path: Path) -> Path:
        """Reject redirects and any path that resolves outside the project."""
        path = Path(path)
        resolved = path.resolve()
        absolute = path.absolute()
        try:
            resolved.relative_to(self.project_root)
        except ValueError as error:
            raise ValueError(f"Path escapes project root: {path}") from error
        if resolved != absolute:
            raise ValueError(f"Path is redirected through a symlink: {path}")
        return path

    def _ensure_directory(self, path: Path) -> None:
        self._owned_path(path)
        path.mkdir(parents=True, exist_ok=True)
        self._owned_path(path)

    def _writer(self):
        self._ensure_directory(self.store_dir)
        self._owned_path(self.lock_path)
        return _WriterLock(self.lock_path)

    def _task_path(self, task_id: str) -> Path:
        _validate_identifier(task_id, "task_id")
        self._owned_path(self.tasks_dir)
        return self._owned_path(self.tasks_dir / f"{task_id}.json")

    def _recipe_path(self, recipe_id: str) -> Path:
        _validate_identifier(recipe_id, "recipe_id")
        self._owned_path(self.recipes_dir)
        return self._owned_path(self.recipes_dir / f"{recipe_id}.json")

    def _knowledge_path(self, kind: str, key: str) -> Path:
        if kind not in {"fact", "rule"}:
            raise ValueError("kind must be 'fact' or 'rule'")
        _validate_identifier(key, "knowledge key")
        directory = self.knowledge_dir / kind
        self._owned_path(directory)
        return self._owned_path(directory / f"{key}.json")

    def _read_json(self, path: Path):
        self._owned_path(path)
        if not path.is_file():
            raise FileNotFoundError(f"Stored record does not exist: {path.name}")
        return json.loads(path.read_text(encoding="utf-8"))

    def _write_json(self, path: Path, data) -> None:
        self._owned_path(path)
        self._ensure_directory(path.parent)
        self._owned_path(path)
        write_atomic_json(path, data)

    def _write_task(self, path: Path, record) -> None:
        record["updated_at"] = _now()
        self._write_json(path, record)

    def _normalize_steps(self, steps):
        if not isinstance(steps, list) or not steps:
            raise ValueError("steps must be a non-empty list")

        normalized = []
        seen = set()
        for raw_step in steps:
            if not isinstance(raw_step, dict):
                raise ValueError("each step must be a mapping")
            if set(raw_step) != {"id", "action", "arguments", "depends_on"}:
                raise ValueError(
                    "each step must contain exactly id, action, arguments and depends_on"
                )
            step_id = _validate_identifier(raw_step["id"], "step id")
            if step_id in seen:
                raise ValueError(f"Duplicate step id: {step_id}")
            seen.add(step_id)

            action_name = raw_step["action"]
            if not isinstance(action_name, str) or action_name not in self.actions:
                raise ValueError(f"Action is not registered: {action_name}")
            arguments = raw_step["arguments"]
            if not isinstance(arguments, dict):
                raise ValueError("step arguments must be a mapping")
            _canonical_copy(arguments)
            dependencies = raw_step["depends_on"]
            if not isinstance(dependencies, list):
                raise ValueError("depends_on must be a list of step ids")
            normalized_dependencies = []
            for dependency in dependencies:
                _validate_identifier(dependency, "dependency id")
                if dependency == step_id:
                    raise ValueError(f"Step cannot depend on itself: {step_id}")
                if dependency in normalized_dependencies:
                    raise ValueError(f"Duplicate dependency on step: {dependency}")
                normalized_dependencies.append(dependency)
            normalized.append(
                {
                    "id": step_id,
                    "action": action_name,
                    "arguments": _canonical_copy(arguments),
                    "depends_on": normalized_dependencies,
                }
            )

        by_id = {step["id"]: step for step in normalized}
        for step in normalized:
            for dependency in step["depends_on"]:
                if dependency not in by_id:
                    raise ValueError(
                        f"Unknown dependency '{dependency}' for step '{step['id']}'"
                    )

        ordered = []
        pending = list(normalized)
        emitted = set()
        while pending:
            ready = [
                step
                for step in pending
                if all(dependency in emitted for dependency in step["depends_on"])
            ]
            if not ready:
                raise ValueError("Step dependencies contain a cycle")
            for step in ready:
                ordered.append(step)
                emitted.add(step["id"])
                pending.remove(step)

        order_index = {step["id"]: index for index, step in enumerate(ordered)}
        for step in ordered:
            for binding_id in self._binding_ids(step["arguments"]):
                if binding_id not in step["depends_on"]:
                    raise ValueError(
                        f"Binding from '{step['id']}' must declare '{binding_id}' as a dependency"
                    )
                if order_index[binding_id] >= order_index[step["id"]]:
                    raise ValueError(
                        f"Binding target '{binding_id}' must be an earlier step"
                    )
        return ordered

    def _binding_ids(self, value):
        found = []
        if isinstance(value, dict):
            if "$step" in value:
                if set(value) != {"$step", "path"}:
                    raise ValueError("A result binding must contain only $step and path")
                target = _validate_identifier(value["$step"], "binding step id")
                path = value["path"]
                if (
                    not isinstance(path, list)
                    or not path
                    or any(
                        not isinstance(part, (str, int))
                        or isinstance(part, bool)
                        or (isinstance(part, int) and part < 0)
                        for part in path
                    )
                ):
                    raise ValueError("A result binding path must be a non-empty key list")
                found.append(target)
            else:
                for child in value.values():
                    found.extend(self._binding_ids(child))
        elif isinstance(value, list):
            for child in value:
                found.extend(self._binding_ids(child))
        return found

    def _plan_record(self, task_id: str, steps, recipe_ref=None):
        _validate_identifier(task_id, "task_id")
        normalized = self._normalize_steps(steps)
        plan = {"steps": normalized}
        if recipe_ref is not None:
            plan["recipe_ref"] = _canonical_copy(recipe_ref)
        plan_sha256 = _sha256(plan)
        now = _now()
        return {
            "schema": "project-task/v1",
            "task_id": task_id,
            "plan": plan,
            "plan_sha256": plan_sha256,
            "status": "PLANNED",
            "created_at": now,
            "updated_at": now,
            "resume_count": 0,
            "steps": [
                {
                    "id": step["id"],
                    "state": "PENDING",
                    "resolved_input": None,
                    "input_sha256": None,
                    "output": None,
                    "output_sha256": None,
                    "receipt": None,
                    "receipt_sha256": None,
                    "artifact_readback": [],
                    "error": None,
                    "started_at": None,
                    "finished_at": None,
                }
                for step in normalized
            ],
        }

    def _load_task(self, task_id: str):
        path = self._task_path(task_id)
        record = self._read_json(path)
        if not isinstance(record, dict) or record.get("schema") != "project-task/v1":
            raise ValueError("Stored project task has an invalid schema")
        if record.get("task_id") != task_id:
            raise ValueError("Stored task identity does not match its path")
        plan = record.get("plan")
        if not isinstance(plan, dict) or record.get("plan_sha256") != _sha256(plan):
            raise ValueError("Stored project task plan hash is stale or invalid")
        definitions = plan.get("steps")
        states = record.get("steps")
        if (
            not isinstance(definitions, list)
            or not isinstance(states, list)
            or [step.get("id") for step in definitions if isinstance(step, dict)]
            != [step.get("id") for step in states if isinstance(step, dict)]
            or len(definitions) != len(states)
        ):
            raise ValueError("Stored project task steps do not match its plan")
        for state in states:
            receipt = state.get("receipt")
            if receipt is not None and state.get("receipt_sha256") != _sha256(receipt):
                raise ValueError("Stored action receipt hash is invalid")
            resolved_input = state.get("resolved_input")
            if (
                resolved_input is not None
                and state.get("input_sha256") != _sha256(resolved_input)
            ):
                raise ValueError("Stored action input hash is invalid")
            output = state.get("output")
            if (
                output is not None
                and state.get("output_sha256") != _sha256(output)
            ):
                raise ValueError("Stored action output hash is invalid")
        return path, record

    def _receipt(self, record):
        return _canonical_copy(record)

    def plan(self, task_id: str, steps: list[dict]):
        """Validate and freeze a finite plan; reusing its id is idempotent."""
        record = self._plan_record(task_id, steps)
        with self._writer():
            path = self._task_path(task_id)
            if path.exists():
                _, existing = self._load_task(task_id)
                if existing.get("plan_sha256") == record["plan_sha256"]:
                    return self._receipt(existing)
                raise ValueError(
                    "task_id is already bound to a different plan; use a new task_id"
                )
            self._ensure_directory(self.tasks_dir)
            self._write_task(path, record)
            return self._receipt(record)

    def get(self, task_id: str):
        """Return the persisted receipt without changing task state."""
        _, record = self._load_task(task_id)
        return self._receipt(record)

    def _resolve_value(self, value, states_by_id):
        if isinstance(value, dict):
            if "$step" in value:
                target = value["$step"]
                if target not in states_by_id:
                    raise ValueError("Result binding target is not available")
                receipt = states_by_id[target].get("receipt")
                if not isinstance(receipt, dict):
                    raise ValueError("Result binding target has no action receipt")
                selected = receipt
                for part in value["path"]:
                    if isinstance(part, int):
                        if not isinstance(selected, list) or part >= len(selected):
                            raise ValueError("Result binding list index is unavailable")
                        selected = selected[part]
                    else:
                        if not isinstance(selected, dict) or part not in selected:
                            raise ValueError("Result binding field is unavailable")
                        selected = selected[part]
                return _canonical_copy(selected)
            return {
                key: self._resolve_value(child, states_by_id)
                for key, child in value.items()
            }
        if isinstance(value, list):
            return [self._resolve_value(child, states_by_id) for child in value]
        return value

    def _artifact_paths(self, evidence):
        artifacts = evidence.get("artifacts", [])
        if isinstance(artifacts, (str, dict)):
            artifacts = [artifacts]
        if not isinstance(artifacts, list):
            raise ValueError("Evidence artifacts must be a path or list")
        readbacks = []
        for artifact in artifacts:
            expected_hash = None
            if isinstance(artifact, dict):
                if set(artifact) - {"path", "sha256"} or "path" not in artifact:
                    raise ValueError("An artifact record needs path and optional sha256")
                artifact_path = artifact["path"]
                expected_hash = artifact.get("sha256")
            else:
                artifact_path = artifact
            if not isinstance(artifact_path, str) or not artifact_path:
                raise ValueError("Artifact paths must be non-empty project-relative strings")
            relative = Path(artifact_path)
            if relative.is_absolute() or relative.drive or ".." in relative.parts:
                raise ValueError("Artifact paths must not be absolute or traverse directories")
            path = self.project_root / relative
            self._owned_path(path)
            if not path.is_file():
                raise ValueError("Declared artifact is missing or not a regular file")
            contents = path.read_bytes()
            digest = hashlib.sha256(contents).hexdigest()
            if expected_hash is not None and expected_hash != digest:
                raise ValueError("Declared artifact hash does not match readback")
            readbacks.append(
                {
                    "path": path.relative_to(self.project_root).as_posix(),
                    "sha256": digest,
                    "size_bytes": len(contents),
                }
            )
        return readbacks

    def _mark_action_result(self, record, definition, state, raw_result):
        try:
            receipt = _canonical_copy(raw_result)
        except Exception:
            state["state"] = "UNKNOWN"
            state["error"] = {
                "code": "NON_JSON_ACTION_RESULT",
                "message": "The action may have run, but did not return a JSON receipt.",
            }
            state["finished_at"] = _now()
            return

        if not isinstance(receipt, dict):
            state["state"] = "UNKNOWN"
            state["error"] = {
                "code": "INVALID_ACTION_RESULT",
                "message": "The action may have run, but returned no mapping receipt.",
            }
            state["finished_at"] = _now()
            return

        state["receipt"] = receipt
        state["receipt_sha256"] = _sha256(receipt)
        state["output"] = receipt.get("output")
        if state["output"] is not None:
            state["output_sha256"] = _sha256(state["output"])

        status = receipt.get("status")
        if not isinstance(status, str) or not status.strip():
            state["state"] = "UNKNOWN"
            state["error"] = {
                "code": "INCOMPLETE_ACTION_RECEIPT",
                "message": "A status and non-empty evidence mapping are required.",
            }
            state["finished_at"] = _now()
            return

        normalized_status = status.strip().upper()
        if normalized_status in _FAILURE_STATUSES:
            state["state"] = "FAILED"
            state["error"] = {
                "code": "ACTION_REPORTED_FAILURE",
                "message": "The action returned a failure status.",
            }
            state["finished_at"] = _now()
            return
        if (
            normalized_status in _UNKNOWN_STATUSES
            or normalized_status not in _SUCCESS_STATUSES
        ):
            state["state"] = "UNKNOWN"
            state["error"] = {
                "code": "ACTION_REQUIRES_RECONCILIATION",
                "message": "The action returned an unknown or indeterminate status.",
            }
            state["finished_at"] = _now()
            return

        evidence = receipt.get("evidence")
        if not isinstance(evidence, dict) or not evidence:
            state["state"] = "UNKNOWN"
            state["error"] = {
                "code": "INCOMPLETE_ACTION_RECEIPT",
                "message": "A status and non-empty evidence mapping are required.",
            }
            state["finished_at"] = _now()
            return

        try:
            state["artifact_readback"] = self._artifact_paths(evidence)
        except (OSError, ValueError):
            state["state"] = "FAILED"
            state["error"] = {
                "code": "ARTIFACT_READBACK_FAILED",
                "message": "Declared project artifacts were missing or failed readback.",
            }
            state["finished_at"] = _now()
            return

        state["state"] = "COMPLETED"
        state["error"] = None
        state["finished_at"] = _now()

    def _refresh_status(self, record):
        states = [step["state"] for step in record["steps"]]
        if states and all(state == "COMPLETED" for state in states):
            record["status"] = "SUCCEEDED"
        elif "UNKNOWN" in states or "RUNNING" in states:
            record["status"] = "UNKNOWN"
        elif "FAILED" in states:
            record["status"] = "FAILED"
        else:
            record["status"] = "PARTIAL"

    def _drive(self, path, record, reconcile_running: bool):
        if reconcile_running:
            changed = False
            for state in record["steps"]:
                if state["state"] == "RUNNING":
                    state["state"] = "UNKNOWN"
                    state["error"] = {
                        "code": "INTERRUPTED_ACTION",
                        "message": "An in-flight action was not replayed; its result is unknown.",
                    }
                    state["finished_at"] = _now()
                    changed = True
            if changed:
                self._refresh_status(record)
                self._write_task(path, record)
        else:
            for state in record["steps"]:
                if state["state"] == "RUNNING":
                    state["state"] = "UNKNOWN"
                    state["error"] = {
                        "code": "INTERRUPTED_ACTION",
                        "message": "An in-flight action was not replayed; its result is unknown.",
                    }
                    state["finished_at"] = _now()

        definitions = {step["id"]: step for step in record["plan"]["steps"]}
        states_by_id = {step["id"]: step for step in record["steps"]}
        stopped = False
        for state in record["steps"]:
            if state["state"] != "PENDING":
                continue
            definition = definitions[state["id"]]
            dependencies = [states_by_id[item]["state"] for item in definition["depends_on"]]
            if any(value in {"FAILED", "UNKNOWN", "BLOCKED"} for value in dependencies):
                state["state"] = "BLOCKED"
                state["error"] = {
                    "code": "DEPENDENCY_NOT_COMPLETED",
                    "message": "A declared dependency did not complete.",
                }
                state["finished_at"] = _now()
                self._write_task(path, record)
                continue
            if any(value != "COMPLETED" for value in dependencies):
                continue
            try:
                resolved_input = self._resolve_value(
                    definition["arguments"], states_by_id
                )
                _canonical_copy(resolved_input)
            except Exception:
                state["state"] = "FAILED"
                state["error"] = {
                    "code": "INPUT_RESOLUTION_FAILED",
                    "message": "A declared prior-step result could not be bound.",
                }
                state["finished_at"] = _now()
                self._write_task(path, record)
                stopped = True
                break

            state["resolved_input"] = resolved_input
            state["input_sha256"] = _sha256(resolved_input)
            state["state"] = "RUNNING"
            state["started_at"] = _now()
            state["error"] = None
            record["status"] = "RUNNING"
            self._write_task(path, record)

            try:
                raw_result = self.actions[definition["action"]](
                    _canonical_copy(resolved_input)
                )
            except Exception as error:
                state["state"] = "UNKNOWN"
                state["error"] = {
                    "code": "ACTION_RAISED",
                    "type": type(error).__name__,
                    "message": "The action may have caused effects before failing.",
                }
                state["finished_at"] = _now()
                self._write_task(path, record)
                stopped = True
                break

            self._mark_action_result(record, definition, state, raw_result)
            self._write_task(path, record)
            if state["state"] in {"FAILED", "UNKNOWN"}:
                stopped = True
                break

        if stopped:
            completed = {
                item["id"]: item["state"] for item in record["steps"]
            }
            for state in record["steps"]:
                if state["state"] != "PENDING":
                    continue
                definition = definitions[state["id"]]
                if any(
                    completed[dependency] in {"FAILED", "UNKNOWN", "BLOCKED"}
                    for dependency in definition["depends_on"]
                ):
                    state["state"] = "BLOCKED"
                    state["error"] = {
                        "code": "DEPENDENCY_NOT_COMPLETED",
                        "message": "A declared dependency did not complete.",
                    }
                    state["finished_at"] = _now()

        self._refresh_status(record)
        self._write_task(path, record)
        return self._receipt(record)

    def submit(self, task_id: str):
        """Run a planned task once; retries return its saved receipt."""
        with self._writer():
            path, record = self._load_task(task_id)
            if record["status"] != "PLANNED":
                return self._receipt(record)
            record["status"] = "RUNNING"
            self._write_task(path, record)
            return self._drive(path, record, reconcile_running=False)

    def resume(self, task_id: str):
        """Continue untouched safe steps; never replay a running or unknown step."""
        with self._writer():
            path, record = self._load_task(task_id)
            if record["status"] == "SUCCEEDED":
                return self._receipt(record)
            record["resume_count"] = int(record.get("resume_count", 0)) + 1
            record["status"] = "RUNNING"
            self._write_task(path, record)
            return self._drive(path, record, reconcile_running=True)

    def _version_payload(self, version, steps, provenance):
        return {
            "version": version,
            "steps": steps,
            "provenance": provenance,
        }

    def save_recipe(
        self,
        recipe_id: str,
        steps: list[dict],
        *,
        version: str = "v1",
        provenance=None,
    ):
        """Save an immutable version of finite steps for reuse in this project."""
        _validate_identifier(recipe_id, "recipe_id")
        version = _validate_version(version)
        normalized = self._normalize_steps(steps)
        if not isinstance(provenance, dict) or not provenance:
            raise ValueError("recipe provenance must be a non-empty mapping")
        provenance = _canonical_copy(provenance)
        payload = self._version_payload(version, normalized, provenance)
        digest = _sha256(payload)
        with self._writer():
            path = self._recipe_path(recipe_id)
            if path.exists():
                record = self._read_json(path)
                if not isinstance(record, dict) or record.get("schema") != "project-task-recipes/v1":
                    raise ValueError("Stored recipe has an invalid schema")
            else:
                record = {
                    "schema": "project-task-recipes/v1",
                    "recipe_id": recipe_id,
                    "versions": [],
                }
            if record.get("recipe_id") != recipe_id or not isinstance(
                record.get("versions"), list
            ):
                raise ValueError("Stored recipe identity or versions are invalid")
            for saved in record["versions"]:
                if saved.get("version") == version:
                    if saved.get("sha256") == digest:
                        return _canonical_copy(saved)
                    raise ValueError(
                        "Recipe version is immutable; choose a new version"
                    )
            saved = dict(payload)
            saved["sha256"] = digest
            saved["saved_at"] = _now()
            record["versions"].append(saved)
            self._write_json(path, record)
            return _canonical_copy(saved)

    def get_recipe(self, recipe_id: str, version=None):
        """Read a saved recipe version; the latest saved version is the default."""
        path = self._recipe_path(recipe_id)
        record = self._read_json(path)
        if (
            not isinstance(record, dict)
            or record.get("schema") != "project-task-recipes/v1"
            or record.get("recipe_id") != recipe_id
            or not isinstance(record.get("versions"), list)
            or not record["versions"]
        ):
            raise ValueError("Stored recipe is invalid or has no versions")
        if version is None:
            saved = record["versions"][-1]
        else:
            version = _validate_version(version)
            saved = next(
                (item for item in record["versions"] if item.get("version") == version),
                None,
            )
            if saved is None:
                raise FileNotFoundError(f"Recipe version does not exist: {version}")
        payload = {
            "version": saved.get("version"),
            "steps": saved.get("steps"),
            "provenance": saved.get("provenance"),
        }
        if saved.get("sha256") != _sha256(payload):
            raise ValueError("Stored recipe version hash is invalid")
        return {
            "recipe_id": recipe_id,
            **_canonical_copy(saved),
        }

    def plan_recipe(
        self,
        task_id: str,
        recipe_id: str,
        *,
        version=None,
        step_arguments=None,
    ):
        """Plan a saved recipe with complete argument maps for a new batch."""
        recipe = self.get_recipe(recipe_id, version)
        steps = _canonical_copy(recipe["steps"])
        if step_arguments is not None:
            if not isinstance(step_arguments, dict):
                raise ValueError("step_arguments must map step ids to argument mappings")
            by_id = {step["id"]: step for step in steps}
            for step_id, arguments in step_arguments.items():
                _validate_identifier(step_id, "step id")
                if step_id not in by_id:
                    raise ValueError(f"Unknown recipe step: {step_id}")
                if not isinstance(arguments, dict):
                    raise ValueError("each step argument override must be a mapping")
                by_id[step_id]["arguments"] = _canonical_copy(arguments)
        recipe_ref = {
            "recipe_id": recipe_id,
            "version": recipe["version"],
            "sha256": recipe["sha256"],
        }
        record = self._plan_record(task_id, steps, recipe_ref=recipe_ref)
        with self._writer():
            path = self._task_path(task_id)
            if path.exists():
                _, existing = self._load_task(task_id)
                if existing.get("plan_sha256") == record["plan_sha256"]:
                    return self._receipt(existing)
                raise ValueError(
                    "task_id is already bound to a different plan; use a new task_id"
                )
            self._ensure_directory(self.tasks_dir)
            self._write_task(path, record)
            return self._receipt(record)

    def save_knowledge(
        self,
        kind: str,
        key: str,
        value,
        *,
        provenance,
        version: str,
    ):
        """Persist an explicitly accepted project fact or rule with provenance."""
        path = self._knowledge_path(kind, key)
        version = _validate_version(version)
        if not isinstance(provenance, dict) or not provenance:
            raise ValueError("knowledge provenance must be a non-empty mapping")
        entry = {
            "version": version,
            "state": "ACCEPTED",
            "value": _canonical_copy(value),
            "provenance": _canonical_copy(provenance),
        }
        digest = _sha256(entry)
        with self._writer():
            if path.exists():
                record = self._read_json(path)
                if (
                    not isinstance(record, dict)
                    or record.get("schema") != "project-knowledge/v1"
                    or record.get("kind") != kind
                    or record.get("key") != key
                    or not isinstance(record.get("versions"), list)
                ):
                    raise ValueError("Stored project knowledge is invalid")
            else:
                record = {
                    "schema": "project-knowledge/v1",
                    "kind": kind,
                    "key": key,
                    "versions": [],
                }
            for saved in record["versions"]:
                if saved.get("version") == version:
                    if saved.get("sha256") == digest:
                        return _canonical_copy(saved)
                    raise ValueError(
                        "Knowledge version is immutable; choose a new version"
                    )
            saved = dict(entry)
            saved["sha256"] = digest
            saved["saved_at"] = _now()
            record["versions"].append(saved)
            self._write_json(path, record)
            return _canonical_copy(saved)

    def get_knowledge(self, kind: str, key: str):
        """Read accepted facts/rules and their immutable project-local versions."""
        path = self._knowledge_path(kind, key)
        record = self._read_json(path)
        if (
            not isinstance(record, dict)
            or record.get("schema") != "project-knowledge/v1"
            or record.get("kind") != kind
            or record.get("key") != key
            or not isinstance(record.get("versions"), list)
        ):
            raise ValueError("Stored project knowledge is invalid")
        for saved in record["versions"]:
            payload = {
                "version": saved.get("version"),
                "state": saved.get("state"),
                "value": saved.get("value"),
                "provenance": saved.get("provenance"),
            }
            if (
                saved.get("state") != "ACCEPTED"
                or saved.get("sha256") != _sha256(payload)
            ):
                raise ValueError("Stored project knowledge version hash is invalid")
        return _canonical_copy(record)
