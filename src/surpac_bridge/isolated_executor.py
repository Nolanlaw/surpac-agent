"""Project-private preparation and inspect-only readiness.

Only the explicit connect_during_setup entry may adopt/reconnect a desktop.
Ordinary status/working calls never start, reconnect, repair or close one.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path, PureWindowsPath
import re
import shutil
import subprocess
from uuid import uuid4
from xml.sax.saxutils import escape

from .execution_environment import windows_machine_identity, require_isolated_gui


def digest(path: Path) -> str:
    value = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            value.update(block)
    return value.hexdigest()


def write_new(path: Path, value: dict):
    with path.open("x", encoding="utf8") as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2, allow_nan=False)


def inside(root: Path, relative: str) -> Path:
    normalized = relative.replace("\\", "/")
    if not normalized or ":" in normalized or normalized.startswith("/") or any(
            part in ("", ".", "..") for part in normalized.split("/")):
        raise ValueError("Invalid project-relative path")
    target = root / normalized
    if not target.resolve().is_relative_to(root.resolve()):
        raise ValueError("Path resolves outside this installation")
    return target


def load_controller(root: Path) -> dict:
    root = root.resolve()
    config = json.loads((root / "executor.local.json").read_text(encoding="utf8"))
    if config.get("schema") != "surpac-controller/v1" or config.get("provider") != "winapp-sandbox":
        raise ValueError("Unsupported isolated execution configuration")
    worker = inside(root, config["worker_directory"])
    if worker != root / "isolated" / "worker":
        raise ValueError("Only the installation-owned isolated/worker copy may be shared")
    guest = PureWindowsPath(config["guest_root"])
    if str(guest) != r"C:\SurpacAgent":
        raise ValueError("Unexpected guest mapping")
    provider = inside(root, config["provider_executable"])
    if config["provider_executable"] != "tools/vendor/winapp/winapp.exe":
        raise ValueError("Only the bundled execution provider may be used")
    if digest(provider) != config["provider_sha256"]:
        raise ValueError("Pinned execution provider changed; reinstall the verified bundle")
    config.update(worker=worker, provider_path=provider)
    return config


def provider_environment(root: Path) -> dict:
    env = os.environ.copy()
    env.update(WINAPP_CLI_TELEMETRY_OPTOUT="1",
               WINAPP_CLI_CACHE_DIRECTORY=str(root.resolve() / "isolated" / "provider-cache"),
               WINAPP_TARGET_STATE_ROOT=str(root.resolve() / "isolated" / "provider-state"))
    return env


def snapshot(root: Path, config: dict, runner=subprocess.run) -> dict:
    # v0.7.1 snapshot is explicitly inspect-only, unlike target exec/push/pull.
    result = runner([str(config["provider_path"]), "target", "snapshot", "sandbox", "--json"],
        cwd=root, env=provider_environment(root), capture_output=True, text=True,
        encoding="utf8", timeout=25, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if result.returncode:
        raise ValueError("ISOLATED_NOT_READY: " + (result.stderr or result.stdout)[-2000:])
    return json.loads(result.stdout)


def validate_ready(config: dict, observed: dict) -> dict:
    # The signed v0.7.1 executable serializes its C# properties as camelCase.
    desktop = observed.get("desktop") or {}
    if not (observed.get("running") is True and observed.get("attached") is True
            and desktop.get("effectiveInputReady") is True
            and desktop.get("effectiveCaptureReady") is True):
        raise ValueError("ISOLATED_NOT_READY: open and prepare the dedicated Sandbox during setup; no automatic startup, reconnect, or host fallback")
    marker = json.loads((config["worker"] / "execution.local.json").read_text(encoding="utf8"))
    if (marker.get("schema") != "surpac-execution/v1"
            or marker.get("request_id") != config["request_id"]
            or marker.get("controller_machine_id") != config["controller_machine_id"]
            or marker.get("role") != "isolated_worker"
            or not re.fullmatch(r"[0-9a-f]{64}", marker.get("worker_machine_id", ""))
            or marker.get("worker_machine_id") == config["controller_machine_id"]):
        raise ValueError("Isolated worker has not completed this installation's guest bootstrap")
    epoch = (observed.get("executionTarget") or {}).get("epoch")
    if not epoch or not re.fullmatch(r"[0-9a-f]{32}", marker.get("worker_epoch", "")):
        raise ValueError("Execution generation is unavailable; no command submitted")
    return dict(provider_epoch=epoch, worker_epoch=marker["worker_epoch"],
                worker_machine_id=marker.get("worker_machine_id"))


def execution_status(root: Path, *, runner=subprocess.run) -> dict:
    result = dict(schema="surpac-executor-status/v1", version="0.3.5", mode="isolated_controller",
        host_input_enabled=False, automatic_start_or_reconnect=False,
        live_guest_surpac_acceptance="NOT_VERIFIED", state="NOT_PREPARED")
    if not (root / "executor.local.json").is_file():
        result["next"] = "Run tools/prepare_isolated.py on this installation to prepare copies; open Sandbox only during explicit setup after reboot."
        return result
    try:
        config = load_controller(root)
        observed = snapshot(root, config, runner)
        result.update(state="NOT_READY", snapshot=observed)
        result.update(validate_ready(config, observed), state="READY_FOR_CONNECTION")
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as error:
        result.update(state="NOT_READY", reason=str(error))
    return result


def _sandbox_cli_path() -> str:
    local = Path(os.environ.get("LOCALAPPDATA", ""))
    path = local / "Microsoft/WindowsApps/wsb.exe"
    if not local.is_absolute() or not path.is_file():
        raise ValueError("Windows Sandbox CLI is unavailable; no connection attempted")
    return str(path)


def connect_during_setup(root: Path, runner=subprocess.run, *, expected_sandbox_id: str | None = None) -> dict:
    """Explicit operator setup; unlike normal tools this may reconnect the client."""
    if expected_sandbox_id is not None:
        if not re.fullmatch(r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}", expected_sandbox_id):
            raise ValueError("Use the exact Windows Sandbox instance ID returned during explicit setup")
        expected_sandbox_id = expected_sandbox_id.lower()
    config = load_controller(root)
    marker = json.loads((config["worker"] / "execution.local.json").read_text(encoding="utf8"))
    if marker.get("request_id") != config["request_id"] or marker.get("worker_machine_id") == config["controller_machine_id"]:
        raise ValueError("Open this installation's SurpacAgent.wsb and let its guest bootstrap finish first")
    observed = snapshot(root, config, runner)
    if expected_sandbox_id is not None:
        # Inspect-only provider state may still refer to the previous generation
        # before its first adoption of an already-running headless instance.
        # An explicit ID plus the sole live OS instance authorizes that setup;
        # it never authorizes a new VM or an unrelated existing desktop.
        wsb = _sandbox_cli_path()
        listed = runner([wsb, "list", "--raw"], capture_output=True, text=True,
            encoding="utf8", timeout=25, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        if listed.returncode:
            raise ValueError("Cannot verify the requested Windows Sandbox instance; no connection attempted")
        instances = json.loads(listed.stdout).get("WindowsSandboxEnvironments", [])
        if [str(item.get("Id", "")).lower() for item in instances] != [expected_sandbox_id]:
            raise ValueError("Setup requires exactly the requested live Sandbox instance; no connection attempted")
    elif observed.get("running") is not True or (observed.get("desktop") or {}).get("rendered") is not True:
        raise ValueError("No running dedicated Sandbox desktop was observed; setup will not start an arbitrary default Sandbox. "
            "For an explicitly created instance, use connect_isolated.py --sandbox-id with its exact ID")
    guest = PureWindowsPath(config["guest_root"])
    command = [str(config["provider_path"]), "target", "exec", "sandbox", "--cwd", str(guest), "--json", "--",
        str(guest / "runtime" / "python.exe"), "-X", "utf8", "-B", str(guest / "tools" / "guest_bootstrap.py")]
    completed = runner(command, cwd=root, env=provider_environment(root), capture_output=True,
        text=True, encoding="utf8", timeout=120, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if completed.returncode:
        raise ValueError("Explicit guest setup failed: " + (completed.stderr or completed.stdout)[-2000:])
    return execution_status(root, runner=runner)


def prepare(root: Path, surpac_root: Path, probe=windows_machine_identity) -> dict:
    """Copy only manifest-owned files and emit a .wsb; do not open it."""
    root, surpac_root = root.resolve(strict=True), surpac_root.resolve(strict=True)
    exe = surpac_root / "x64" / "bin" / "surpac2.exe"
    if not exe.is_file():
        raise ValueError("Select the existing Surpac 2020 installation root containing x64/bin/surpac2.exe")
    manifest = json.loads((root / "installed_manifest.json").read_text(encoding="utf8"))
    entries = manifest["files"]
    if not isinstance(entries, list) or not entries or manifest["file_count"] != len(entries):
        raise ValueError("Invalid installed manifest")
    if (root / "executor.local.json").exists() or (root / "isolated").exists():
        raise ValueError("Preparation already exists or is unfinished; preserve it rather than overwrite worker results")
    controller = probe()["machine_id"]
    provider = root / "tools" / "vendor" / "winapp" / "winapp.exe"
    listed = {entry["path"]: entry for entry in entries}
    provider_rel = provider.relative_to(root).as_posix()
    if provider_rel not in listed or digest(provider) != listed[provider_rel]["sha256"]:
        raise ValueError("Pinned provider is absent or differs from installed manifest")
    parent = root / "isolated"
    worker = parent / "worker"
    worker.mkdir(parents=True, exist_ok=False)
    copied = []
    for entry in entries:
        relative = entry["path"]
        if entry.get("origin") == "generated" or relative.startswith((".codex", "plugins/", "tools/vendor/")):
            continue
        source, target = inside(root, relative), inside(worker, relative)
        if digest(source) != entry["sha256"]:
            raise ValueError("Installed source changed before worker copy: " + relative)
        target.parent.mkdir(parents=True, exist_ok=True)
        with source.open("rb") as inp, target.open("xb") as out:
            shutil.copyfileobj(inp, out)
        if digest(target) != entry["sha256"] or digest(source) != entry["sha256"]:
            raise ValueError("Source changed while preparing: " + relative)
        copied.append(relative)
    request = dict(schema="surpac-bootstrap/v1", request_id=uuid4().hex,
                   controller_machine_id=controller, guest_root=r"C:\SurpacAgent")
    write_new(worker / "bootstrap.request.json", request)
    write_new(parent / "preparation.json", dict(request, copied_files=copied,
        surpac_source_read_only=str(surpac_root), originals_preserved=True, launched=False))
    config = dict(schema="surpac-controller/v1", provider="winapp-sandbox",
        worker_directory="isolated/worker", guest_root=r"C:\SurpacAgent",
        provider_executable=provider_rel, provider_sha256=digest(provider),
        request_id=request["request_id"], controller_machine_id=controller)
    xml = f'''<Configuration>
  <VGpu>Enable</VGpu><Networking>Enable</Networking><MemoryInMB>6144</MemoryInMB>
  <ClipboardRedirection>Disable</ClipboardRedirection><AudioInput>Disable</AudioInput>
  <VideoInput>Disable</VideoInput><PrinterRedirection>Disable</PrinterRedirection>
  <MappedFolders>
    <MappedFolder><HostFolder>{escape(str(worker))}</HostFolder><SandboxFolder>C:\\SurpacAgent</SandboxFolder><ReadOnly>false</ReadOnly></MappedFolder>
    <MappedFolder><HostFolder>{escape(str(surpac_root))}</HostFolder><SandboxFolder>C:\\SurpacNative</SandboxFolder><ReadOnly>true</ReadOnly></MappedFolder>
  </MappedFolders>
  <LogonCommand><Command>C:\\SurpacAgent\\runtime\\python.exe -X utf8 -B C:\\SurpacAgent\\tools\\guest_bootstrap.py</Command></LogonCommand>
</Configuration>
'''
    (parent / "SurpacAgent.wsb").write_text(xml, encoding="utf8")
    write_new(root / "executor.local.json", config)
    return dict(state="PREPARED_NOT_STARTED", worker=str(worker), wsb=str(parent / "SurpacAgent.wsb"),
        copied_file_count=len(copied), host_input_enabled=False, launched=False,
        next="After reboot, perform explicit Sandbox setup, then inspect status. Opening/reconnecting the Sandbox can briefly affect focus; ordinary tasks never request that setup.")


def bootstrap(root: Path, probe=windows_machine_identity) -> dict:
    request = json.loads((root / "bootstrap.request.json").read_text(encoding="utf8"))
    if request.get("schema") != "surpac-bootstrap/v1" or str(root) != request["guest_root"]:
        raise ValueError("Guest bootstrap must run from the configured C:\\SurpacAgent mapping")
    config = dict(schema="surpac-execution/v1", role="isolated_worker",
        controller_machine_id=request["controller_machine_id"], request_id=request["request_id"],
        worker_epoch=uuid4().hex, worker_machine_id=probe()["machine_id"])
    # Validate the same boundary before writing any guest runtime bindings.
    if config["worker_machine_id"] == config["controller_machine_id"]:
        raise ValueError("Bootstrap was invoked on the host; no configuration written")
    platform = (probe()["product"] + " " + probe()["vendor"]).lower()
    if not any(x in platform for x in ("virtual machine", "virtualbox", "vmware", "qemu", "kvm", "hvm")):
        raise ValueError("Bootstrap requires an isolated virtual machine")
    exe = Path(r"C:\SurpacNative\x64\bin\surpac2.exe")
    if not exe.is_file():
        raise ValueError("Read-only Surpac application mapping is unavailable")
    # A new guest generation replaces only generated bindings, never run evidence.
    (root / "runtime.local.json").write_text(json.dumps(dict(schema="surpac-runtime/v1",
        surpac_executable=str(exe), scientific_python=str(root / "runtime" / "python.exe")), indent=2), encoding="utf8")
    (root / "execution.local.json").write_text(json.dumps(config, indent=2), encoding="utf8")
    return require_isolated_gui(root, probe)
