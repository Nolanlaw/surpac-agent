"""Reject accidental host input; this check is not an OS security sandbox."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re


def windows_machine_identity() -> dict:
    if os.name != "nt":
        raise ValueError("An isolated Windows worker is required for native GUI input")
    import winreg
    access = winreg.KEY_READ | winreg.KEY_WOW64_64KEY
    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Cryptography", 0, access) as key:
        machine_guid = str(winreg.QueryValueEx(key, "MachineGuid")[0]).strip().lower()
    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DESCRIPTION\System\BIOS", 0, access) as key:
        product = str(winreg.QueryValueEx(key, "SystemProductName")[0])
        vendor = str(winreg.QueryValueEx(key, "SystemManufacturer")[0])
    if not machine_guid:
        raise ValueError("Windows machine identity is unavailable; no GUI input sent")
    return dict(machine_id=hashlib.sha256(machine_guid.encode("utf8")).hexdigest(),
        product=product, vendor=vendor)


def require_isolated_gui(root: Path, probe=windows_machine_identity) -> dict:
    path = Path(root) / "execution.local.json"
    if not path.is_file():
        raise ValueError("ISOLATED_EXECUTOR_REQUIRED: host mouse/keyboard input is disabled. Prepare and connect the isolated Windows worker; never fall back to the host desktop")
    config = json.loads(path.read_text(encoding="utf8"))
    if config.get("schema") != "surpac-execution/v1" or config.get("role") != "isolated_worker":
        raise ValueError("ISOLATED_EXECUTOR_REQUIRED: this installation is not configured as an isolated worker")
    controller = config.get("controller_machine_id", "")
    epoch = config.get("worker_epoch", "")
    if not re.fullmatch(r"[0-9a-f]{64}", controller) or not re.fullmatch(r"[0-9a-f]{32}", epoch):
        raise ValueError("Isolated worker identity is incomplete; run the supported worker preparation")
    actual = probe()
    if actual["machine_id"] == controller:
        raise ValueError("HOST_INPUT_REFUSED: worker configuration was opened on the controller computer; no input sent")
    platform = (actual["product"] + " " + actual["vendor"]).lower()
    if not any(marker in platform for marker in ("virtual machine", "virtualbox", "vmware", "qemu", "kvm", "hvm")):
        raise ValueError("Isolated virtual-machine platform could not be identified; no host input fallback")
    return dict(mode="isolated_guest_desktop", worker_epoch=epoch,
        worker_machine_id=actual["machine_id"], shares_host_mouse=False,
        shares_host_keyboard_and_focus=False, guest_desktop_shared_with_other_clients=True,
        limits="Identifies the configured VM boundary, not completion of concurrent-input acceptance. Provider setup/reconnect can affect host focus; do not reconnect silently.")
