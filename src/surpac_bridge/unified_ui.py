"""One semantic observation and action contract for owned Surpac windows."""
from __future__ import annotations

import json
from pathlib import Path
from subprocess import TimeoutExpired
import time
from uuid import uuid4

from .commit_boundary import atomic_write_json, interprocess_lock
from .diagnostics import EffectState, EnvelopeLevel, OperationRejected, make_diagnostic
from .digital_twin import SessionTwinStore, checked_session_id
from .java_control_service import JavaControlService
from .module_uia import ModuleControlService
from .native_dialog_service import NativeDialogService


BACKENDS = ("win32", "uia", "jab")
OBSERVATION_AGE = 120
HISTORY = 8
LEVEL = EnvelopeLevel.L3_SUPERVISED_UI
BACKEND_ERRORS = (OSError, ValueError, RuntimeError, TimeoutExpired)


def _hwnd(window):
    return window.get("window_id", window.get("hwnd"))


def _context(window):
    return [_hwnd(window), str(window.get("process_generation", window.get("process_start_time", "")))]


def _node_view(backend, raw):
    if backend == "win32":
        buttons = {button["hwnd"] for button in raw.get("buttons", []) if button.get("enabled")}
        return [
            (node["hwnd"], node.get("control_id"), {
                "name": node.get("text") or "", "role": node.get("type", "control"),
                "allowed_actions": ["invoke"] if node["hwnd"] in buttons else [],
            }) for node in raw.get("controls", [])
        ]
    controls = []
    for node in raw.get("nodes", []):
        actions = list(node.get("allowed_actions", ()))
        state = node.get("states") or ""
        enabled = node.get("enabled", not state or "enabled" in state)
        if not enabled:
            actions = []
        elif not actions:
            if node.get("action"):
                actions.append("invoke")
            if node.get("text") and "editable" in state:
                actions.append("set_text")
            if backend == "uia" and node.get("text"):
                actions.append("set_text")
            if backend == "jab" and node.get("selection_options"):
                actions.append("select")
            if node.get("path") == [] and node.get("role") in {"frame", "dialog"}:
                actions.append("close_window")
        control = dict(name=node.get("name") or "", role=node.get("role") or "control",
                       allowed_actions=sorted(set(actions)))
        for key in ("action_names", "selection_options", "value"):
            if key in node and node[key] not in (None, [], ""):
                control[key] = node[key]
        controls.append((node.get("runtime_id") or node["node_id"], node["node_id"], control))
    return controls


class UnifiedUIService:
    def __init__(self, project_root, *, java_service=None, dialog_service=None,
                 module_service=None, twin_store=None):
        root = Path(project_root).resolve()
        self.backends = dict(jab=java_service or JavaControlService(root),
                             win32=dialog_service or NativeDialogService(root),
                             uia=module_service or ModuleControlService(root))
        self.directory = root / "runs" / "ui-observations"
        self.twins = twin_store or SessionTwinStore(root)

    def _path(self, session_id):
        session_id = checked_session_id(session_id)
        self.directory.mkdir(parents=True, exist_ok=True)
        return self.directory / (session_id + ".json")

    @staticmethod
    def _load(path):
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return dict(revision=0, history=[], lease=None, lease_epoch=0, current=None)

    def _route(self, session_id, backend, window_id=None):
        if backend not in {"auto", *BACKENDS}:
            raise OperationRejected("SURPAC_E422_UI_BACKEND", "Choose auto, jab, win32 or uia.")
        for candidate in BACKENDS if backend == "auto" else (backend,):
            windows = self.backends[candidate].probe(session_id)
            matches = [window for window in windows if window_id is None or _hwnd(window) == window_id]
            if not matches:
                continue
            if candidate == "jab" and window_id is None:
                for window_class in ("SunAwtWindow", "SunAwtDialog", "SunAwtFrame"):
                    preferred = [window for window in matches if window.get("class") == window_class]
                    if preferred:
                        matches = preferred
                        break
            return candidate, matches, windows
        raise OperationRejected("SURPAC_E404_UI_WINDOW", "No supported observed window matched this session.")

    @staticmethod
    def _diag(code, cause, *, effect=EffectState.REJECTED_BEFORE_NATIVE, ok=False, evidence_ref=None):
        return make_diagnostic(code, cause, envelope_level=LEVEL, effect_state=effect,
                               ok=ok, evidence_ref=evidence_ref, safe_to_retry=False,
                               remediation_steps=["Observe the current owned window before acting."] if not ok else ())

    def _stale(self, session_id):
        return self._diag("SURPAC_E301_STALE_OBSERVATION", "The observation expired, was consumed or changed context.",
                          evidence_ref=f"surpac://sessions/{session_id}/twin")

    def _observe_backend(self, session_id, backend, window_id, query=None):
        service = self.backends[backend]
        if backend == "win32":
            return service.observe(session_id, dialog_id=window_id, limit=200)
        return service.observe(session_id, window_id=window_id, query=query)

    @staticmethod
    def _observe_frames(twin, backend, window, windows, raw, lease_epoch):
        frames = [{"hwnd": _hwnd(item), "title": item.get("title", ""),
                   "class": item.get("class", item.get("class_name", ""))} for item in windows]
        values = {"open_frames": frames, "active_lease_epoch": lease_epoch}
        if "active_module" in raw:
            values["active_module"] = raw["active_module"]
        elif backend == "uia":
            title = window.get("title")
            if title:
                values["active_module"] = title
        elif backend == "jab" and len(windows) == 1 and window.get("class") == "SunAwtFrame":
            # The sole Java frame reports its title. Do not infer a closed WPF module.
            if "active_module" not in raw:
                twin.invalidate("window_switch", fields=("active_module",))
        twin.observe_snapshot(values, source=f"{backend}:owned-window")

    def observe(self, session_id, *, backend="auto", query=None, base_revision=None, window_id=None):
        path = self._path(session_id)
        with interprocess_lock(path.with_suffix(".lock")):
            state = self._load(path)
            try:
                target, matches, windows = self._route(session_id, backend, window_id)
                if len(matches) != 1:
                    return dict(self._diag("SURPAC_E302_WINDOW_SELECTION", "Select an observed window HWND."),
                                backend=target, windows=matches)
                window = matches[0]
                context = _context(window)
                previous = state["current"]
                if state["lease"] == "win32" and target != "win32":
                    if self.backends["win32"].probe(session_id):
                        raise OperationRejected("SURPAC_E302_WINDOW_SELECTION", "Finish the active native dialog first.")
                    self.backends["win32"].end(session_id)
                    state["lease"] = None
                lease = self.backends[target].begin(session_id)
                if lease.get("state", "ACTIVE") != "ACTIVE":
                    raise OperationRejected("SURPAC_E303_UI_UNAVAILABLE", "An owned UI lease could not be established.")
                if not lease.get("reused") or state["lease"] is None:
                    state["lease_epoch"] += 1
                # Win32 may borrow the existing shared Java lease.
                if target != "win32" or lease.get("channel") == "native-dialogs" or state["lease"] is None:
                    state["lease"] = target
                atomic_write_json(path, state)
                raw = self._observe_backend(session_id, target, context[0], query)
                if not raw.get("observation_id"):
                    return self._stale(session_id)
                selected = raw.get("dialog") or {"window_id": raw.get("window_id", context[0])}
                if _hwnd(selected) != context[0]:
                    return self._stale(session_id)
            except OperationRejected as issue:
                return self._diag(issue.code, issue.cause)
            except BACKEND_ERRORS:
                with self.twins.update(session_id) as twin:
                    twin.invalidate("timeout")
                return self._diag("SURPAC_E303_UI_UNAVAILABLE", "The owned window or its semantic backend could not be observed.")

            revision = state["revision"] + 1
            same_context = bool(previous and previous["backend"] == target and previous["context"] == context
                                and previous.get("lease_epoch") == state["lease_epoch"])
            prior_refs = {
                json.dumps(binding["node_identity"], sort_keys=True): ref
                for ref, binding in previous["bindings"].items()
            } if same_context else {}
            next_ref = previous["next_ref"] if same_context else 1
            nodes, bindings = {}, {}
            for identity, node_id, node in _node_view(target, raw):
                if query and query.casefold() not in (node["name"] + " " + node["role"]).casefold():
                    continue
                ref = prior_refs.get(json.dumps(identity, sort_keys=True))
                if ref is None:
                    ref = f"e{next_ref}"
                    next_ref += 1
                nodes[ref] = dict(node, ref=ref)
                bindings[ref] = dict(backend=target, process_generation=context[1], window_hwnd=context[0],
                                     observation_revision=revision, node_identity=identity, node_id=node_id,
                                     allowed_actions=node["allowed_actions"])
            clock = time.time()
            entry = dict(revision=revision, backend=target, context=context, query=query,
                         lease_epoch=state["lease_epoch"], observed_at=clock, nodes=nodes)
            current = dict(entry, bindings=bindings, next_ref=next_ref, consumed=False,
                           observation_id=raw["observation_id"], routing=backend, window_id=window_id)
            history = state["history"] if same_context else []
            base = next((old for old in history if old["revision"] == base_revision
                         and old["query"] == query and clock - old["observed_at"] <= OBSERVATION_AGE), None)
            state.update(revision=revision, history=[*history, entry][-HISTORY:], current=current)
            atomic_write_json(path, state)
            with self.twins.update(session_id) as twin:
                if previous and previous["context"][1] != context[1]:
                    twin.invalidate("reconnect")
                elif previous and not same_context:
                    twin.invalidate("window_switch")
                self._observe_frames(twin, target, window, windows, raw, state["lease_epoch"])
            reply = dict(self._diag("SURPAC_OK", "Observed owned window.", effect=EffectState.COMMITTED, ok=True),
                         observation_revision=revision, backend=target, window=window, windows=windows,
                         truncated=bool(raw.get("truncated")) or
                         raw.get("total_controls", 0) > raw.get("returned_controls", 0))
            if base is None:
                return dict(reply, mode="full", nodes=list(nodes.values()))
            old_nodes = base["nodes"]
            return dict(reply, mode="delta", added=[value for ref, value in nodes.items() if ref not in old_nodes],
                        changed=[value for ref, value in nodes.items() if ref in old_nodes and value != old_nodes[ref]],
                        removed=[ref for ref in old_nodes if ref not in nodes])

    def act(self, session_id, ref, action, observation_revision, *, value=None):
        path = self._path(session_id)
        with interprocess_lock(path.with_suffix(".lock")):
            state = self._load(path)
            current = state["current"]
            if (current is None or current["consumed"] or current["revision"] != observation_revision
                or type(observation_revision) is not int
                or not 0 <= time.time() - current["observed_at"] <= OBSERVATION_AGE):
                return self._stale(session_id)
            binding = current["bindings"].get(ref)
            if binding is None or action not in binding["allowed_actions"]:
                return self._diag("SURPAC_E304_ACTION_NOT_ALLOWED", "Use an allowed action on an observed ref.")
            try:
                target, matches, _ = self._route(session_id, current["routing"], current["window_id"])
                if target != current["backend"] or len(matches) != 1 or _context(matches[0]) != current["context"]:
                    raise ValueError("Window context changed.")
            except BACKEND_ERRORS:
                current["consumed"] = True
                atomic_write_json(path, state)
                with self.twins.update(session_id) as twin:
                    twin.invalidate("window_switch")
                return self._stale(session_id)
            values = self._action_args(target, current["nodes"][ref], action, value)
            if values is None:
                return self._diag("SURPAC_E304_ACTION_NOT_ALLOWED", "The action value is not in the observed control contract.")
            current["consumed"] = True
            atomic_write_json(path, state)
            command_id = uuid4().hex
            service = self.backends[target]
            try:
                if target == "win32":
                    response = service.act(session_id, current["observation_id"], binding["node_id"], command_id)
                else:
                    response = service.act(session_id, current["observation_id"], binding["node_id"],
                                           command_id, action, **values)
            except BACKEND_ERRORS:
                response = {"state": "UNKNOWN", "command_id": command_id}
            native_state = response.get("state")
            native_receipt = response.get("receipt") or {}
            if native_state in {"STALE_OBSERVATION", "REJECTED_BEFORE_ACTION", "REFUSED_BEFORE_INPUT"} or (
                native_state == "FAILED" and native_receipt.get("state") == "STALE"
            ):
                return self._stale(session_id)
            with self.twins.update(session_id) as twin:
                twin.invalidate("cross_backend_write")
            if native_state in {"SUCCEEDED", "VALUE_REVIEW_REQUIRED", "CLOSE_REQUESTED", "CANCEL_REQUESTED"}:
                envelope = self._diag("SURPAC_I_UI_ACTION_DELIVERED", "Semantic action was delivered. Observe its effect.",
                                      effect=EffectState.VERIFIED_PARTIAL, ok=True)
            else:
                envelope = self._diag("SURPAC_E202_OUTCOME_UNKNOWN", "Observe and reconcile the original UI command.",
                                      effect=EffectState.OUTCOME_UNKNOWN)
            return dict(envelope, command=command_id, backend=target, receipt=response)

    @staticmethod
    def _action_args(backend, node, action, value):
        if action == "set_text":
            return {"text": value} if isinstance(value, str) and len(value) <= 4096 else None
        if action == "select":
            if isinstance(value, dict) and set(value) == {"index", "label"} and type(value["index"]) is int and isinstance(value["label"], str):
                if any(option["index"] == value["index"] and option["name"] == value["label"]
                       for option in node.get("selection_options", [])):
                    return {"selection_index": value["index"], "selection_label": value["label"]}
            return None
        if action == "invoke" and backend != "win32":
            names = node.get("action_names", [])
            if value is None:
                return {"action_name": names[0]} if len(names) == 1 else ({} if not names else None)
            return {"action_name": value} if value in names else None
        return {} if value is None else None

    def capture(self, session_id, *, backend="auto", window_id=None):
        path = self._path(session_id)
        with interprocess_lock(path.with_suffix(".lock")):
            try:
                target, matches, _ = self._route(session_id, backend, window_id)
                if len(matches) != 1:
                    return dict(self._diag("SURPAC_E302_WINDOW_SELECTION", "Select an observed window HWND."),
                                backend=target, windows=matches)
                pixels = self.backends[target].capture(session_id, _hwnd(matches[0]))
            except OperationRejected as issue:
                return self._diag(issue.code, issue.cause)
            except BACKEND_ERRORS:
                return self._diag("SURPAC_E303_UI_UNAVAILABLE", "The owned window could not be captured.")
            return dict(self._diag("SURPAC_OK", "Captured the owned window.", effect=EffectState.COMMITTED, ok=True),
                        backend=target, capture=pixels)

    def release(self, session_id, *, observation_revision=None):
        path = self._path(session_id)
        with interprocess_lock(path.with_suffix(".lock")):
            state = self._load(path)
            current = state["current"]
            if observation_revision is not None and (
                not current or current["revision"] != observation_revision or current["consumed"]
                or type(observation_revision) is not int
                or not 0 <= time.time() - current["observed_at"] <= OBSERVATION_AGE
            ):
                return self._stale(session_id)
            target = state["lease"]
            if target is None:
                return self._diag("SURPAC_OK", "No unified UI lease is active.", effect=EffectState.COMMITTED, ok=True)
            try:
                dialogs = self.backends["win32"].probe(session_id)
                if dialogs:
                    raise OperationRejected("SURPAC_E305_UI_RELEASE_BLOCKED", "Finish the observed native dialog first.")
                modules = self.backends["uia"].probe(session_id)
                windows = self.backends[target].probe(session_id)
                final_id = None
                if target != "win32" and windows:
                    matches = [window for window in windows if current and _context(window) == current["context"]]
                    if len(matches or windows) != 1:
                        raise OperationRejected("SURPAC_E302_WINDOW_SELECTION", "Observe the exact idle window before release.")
                    final_id = self._observe_backend(session_id, target, _hwnd((matches or windows)[0])).get("observation_id")
                reply = self.backends[target].end(session_id, final_id)
            except OperationRejected as issue:
                return self._diag(issue.code, issue.cause)
            except BACKEND_ERRORS:
                return self._diag("SURPAC_E305_UI_RELEASE_BLOCKED", "An idle owned context could not be verified for release.")
            state.update(lease=None, current=None, history=[])
            atomic_write_json(path, state)
            with self.twins.update(session_id) as twin:
                twin.invalidate("lease_release")
                frames = modules or windows
                facts = dict(open_frames=frames, active_lease_epoch=None)
                if len(modules) == 1 and modules[0].get("title"):
                    facts["active_module"] = modules[0]["title"]
                else:
                    twin.invalidate("window_switch", fields=("active_module",))
                twin.observe_snapshot(facts, source="owned-window:release")
                blocker = twin.preflight_check("geometry_read")
            return dict(self._diag("SURPAC_OK", "Released the coordinated UI lease.", effect=EffectState.COMMITTED, ok=True),
                        receipt=reply, geometry_preflight=blocker)
