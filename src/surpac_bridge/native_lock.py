"""One on-disk writer lock shared by historical jobs and session commands.

This coordinates our own writers; it does not lock Surpac's human interface.
Uncertain operations retain their lock until their owner reconciles them.
"""
from __future__ import annotations

import json
from pathlib import Path


def acquire_native_lock(project: Path, owner: dict) -> dict:
    if not isinstance(owner.get("run_id"), str) or not owner["run_id"]:
        raise ValueError("Native lock requires a run_id")
    path = Path(project) / "runs/.native.lock"
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        stream = path.open("x", encoding="utf-8")
    except FileExistsError as error:
        try:
            current = json.loads(path.read_text(encoding='utf8'))
        except (OSError, ValueError):
            raise FileExistsError('Native writer state is busy or uncertain; preserve and reconcile its existing owner before a new operation') from error
        if not isinstance(current,dict):
            raise FileExistsError('Native writer record is not a valid owner map; preserve and reconcile it before another operation') from error
        if isinstance(current.get('run_id'), str) and current['run_id'].startswith('gui-'):
            raise FileExistsError('NATIVE_CONTROL_LEASE_ACTIVE: finish the current form/function, call surpac_controls_observe, '
                                  'then surpac_controls_end with session_id and that final observation_id before native readback or saving. '
                                  'The existing lease is preserved; do not replay the native function.') from error
        raise FileExistsError('Native writer is busy; reconcile the existing job before another native operation. The existing lock is preserved.') from error
    with stream:
        json.dump(owner, stream, ensure_ascii=True, allow_nan=False)
        stream.flush()
    return dict(owner)


def release_native_lock(project: Path, run_id: str, token: str | None = None) -> bool:
    path = Path(project) / "runs/.native.lock"
    if not path.exists():
        return False
    try:
        owner = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise ValueError("Native lock cannot be read; preserve it for reconciliation") from error
    if owner.get("run_id") != run_id or (token is not None and owner.get("token") != token):
        return False
    path.unlink()
    return True
