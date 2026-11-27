"""A revisioned projection of observed native session facts."""
from __future__ import annotations

from contextlib import contextmanager
from copy import deepcopy
import json
from pathlib import Path
import re

from .commit_boundary import atomic_write_json, interprocess_lock
from .diagnostics import make_diagnostic, utc_now


SESSION_FIELDS = (
    "active_module", "open_frames", "connected_db", "active_layer", "loaded_layers_digests",
    "active_plane", "viewport_framing", "active_lease_epoch", "pending_operation",
)
INVALIDATIONS = {
    "timeout": ("active_module", "open_frames", "connected_db", "active_layer",
                "loaded_layers_digests", "active_plane", "viewport_framing", "pending_operation"),
    "reconnect": SESSION_FIELDS,
    "window_switch": ("active_module", "open_frames", "active_plane", "viewport_framing"),
    "cross_backend_write": ("active_module", "open_frames", "connected_db", "active_layer",
                            "loaded_layers_digests", "active_plane", "viewport_framing", "pending_operation"),
    "lease_release": ("active_lease_epoch", "active_layer", "loaded_layers_digests",
                      "active_plane", "viewport_framing"),
}
GEOMETRY_ACTIONS = frozenset({"geometry_read", "geometry_query", "geometry_edit", "native_save", "geometry_save"})
BLOCKING_MODULES = ("variogram", "dynamic shells", "stope optimiser", "stope optimizer", "block report")


def checked_session_id(session_id):
    if not isinstance(session_id, str) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,100}", session_id):
        raise ValueError("Use an exact project session ID.")
    return session_id


def context_is_blocking(module):
    return isinstance(module, str) and any(name in module.casefold() for name in BLOCKING_MODULES)


class SurpacSessionDigitalTwin:
    def __init__(self, session_id=None):
        self.session_id = session_id
        self.revision = 0
        self.generation = 0
        self.baseline_revision = 0
        self.fields = {
            field: dict(value=None, observed_at=None, source=None, generation=0, revision=0,
                        certainty="UNKNOWN") for field in SESSION_FIELDS
        }

    def observe_field(self, field, value, *, source, generation=None, observed_at=None):
        return self.observe_snapshot({field: value}, source=source, generation=generation,
                                     observed_at=observed_at)

    def observe_snapshot(self, values, *, source, generation=None, observed_at=None):
        if not source or not values or set(values) - set(self.fields):
            raise ValueError("Observe known fields with a named source.")
        if generation is not None:
            if type(generation) is not int or generation < self.generation:
                raise ValueError("Observation belongs to a stale session generation.")
            if generation != self.generation:
                self.invalidate("reconnect", generation=generation)
        self.revision += 1
        observed_at = observed_at or utc_now()
        for field, value in values.items():
            self.fields[field] = dict(value=deepcopy(value), observed_at=observed_at, source=source,
                                      generation=self.generation, revision=self.revision, certainty="CONFIRMED")
        return self.revision

    def invalidate(self, reason, fields=None, *, generation=None):
        targets = tuple(fields) if fields is not None else INVALIDATIONS.get(reason, SESSION_FIELDS)
        if set(targets) - set(self.fields):
            raise ValueError("Unknown twin field.")
        if reason == "reconnect":
            if generation is not None and (type(generation) is not int or generation <= self.generation):
                raise ValueError("Reconnect must advance the session generation.")
            self.generation = self.generation + 1 if generation is None else generation
            targets = SESSION_FIELDS
        elif generation is not None:
            raise ValueError("Only a reconnect may advance the session generation.")
        if not targets:
            return self.revision
        self.revision += 1
        if reason == "reconnect":
            self.baseline_revision = self.revision
        for name in targets:
            field = self.fields[name]
            if reason == "reconnect":
                field.update(value=None, observed_at=None, source=None, generation=self.generation)
            field.update(revision=self.revision, invalidated_by=reason,
                         certainty="UNKNOWN" if field["observed_at"] is None else "STALE")
        return self.revision

    def delta(self, since_revision=None):
        delta = type(since_revision) is int and self.baseline_revision <= since_revision <= self.revision
        return dict(session_id=self.session_id, generation=self.generation, revision=self.revision,
                    mode="delta" if delta else "full", fields=deepcopy({
                        key: val for key, val in self.fields.items()
                        if not delta or val["revision"] > since_revision
                    }))

    def preflight_check(self, action_kind):
        if action_kind not in GEOMETRY_ACTIONS:
            return None
        active = self.fields["active_module"]
        frames = self.fields["open_frames"]
        module = active["value"] if active["certainty"] == "CONFIRMED" else None
        revision = active["revision"]
        if not context_is_blocking(module) and frames["certainty"] == "CONFIRMED":
            module = next((frame["title"] for frame in frames["value"] or []
                           if context_is_blocking(frame.get("title"))), None)
            revision = frames["revision"]
        if context_is_blocking(module):
            return make_diagnostic(
                "SURPAC_E204_MODULE_CONTEXT_ACTIVE",
                f"Observed module {module} blocks {action_kind}.",
                evidence_ref=f"surpac://sessions/{self.session_id}/twin#revision={revision}",
                remediation_steps=["Finish or exit the observed module and observe the native session again."],
            )
        return None


class SessionTwinStore:
    def __init__(self, project_root):
        self.directory = Path(project_root).resolve() / "runs" / "session-twins"

    def _path(self, session_id):
        return self.directory / (checked_session_id(session_id) + ".json")

    def get(self, session_id):
        path = self._path(session_id)
        twin = SurpacSessionDigitalTwin(session_id)
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return twin
        twin.generation = record["generation"]
        twin.revision = record["revision"]
        twin.baseline_revision = record["baseline_revision"]
        twin.fields = record["fields"]
        return twin

    @contextmanager
    def update(self, session_id):
        path = self._path(session_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        with interprocess_lock(path.with_suffix(".lock")):
            twin = self.get(session_id)
            revision = twin.revision
            yield twin
            if twin.revision != revision:
                atomic_write_json(path, dict(twin.delta(), baseline_revision=twin.baseline_revision))
