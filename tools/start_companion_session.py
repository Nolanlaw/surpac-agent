"""Start one owned Surpac work copy; never change install/global defaults."""
import argparse
from dataclasses import asdict
import hashlib
import json
import os
from pathlib import Path
import shutil
import sys
import time

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT / "src"))
from surpac_bridge.native import SURPAC_EXE, identifier
from surpac_bridge.session import discover_sessions
from surpac_bridge.session_commands import read_native_string, write_native_string
from surpac_bridge.runtime import isolate_native_config
from surpac_bridge.native_process import launch_surpac


def source_copy(artifact):
    """Resolve a real project STR before creating any launch side effects."""
    relative = Path(artifact)
    if (relative.is_absolute() or not relative.parts or ".." in relative.parts
            or relative.parts[0] not in {"runs", "deliverables"}
            or relative.suffix.lower() != ".str"):
        raise ValueError("Choose an ASCII STR copy under this project's runs/ or deliverables/")
    path = (PROJECT / relative).resolve(strict=True)
    if not any(path.is_relative_to(PROJECT.resolve() / name) for name in ("runs", "deliverables")):
        raise ValueError("STR resolves outside the project copy directories")
    if not path.is_file() or path.stat().st_size > 32 * 1024 * 1024:
        raise ValueError("Expected one project ASCII STR of at most 32 MiB")
    rows = read_native_string(path)
    if not rows:
        raise ValueError("STR contains no valid points; choose an exported ASCII STR")
    return path, hashlib.sha256(path.read_bytes()).hexdigest(), len(rows)


def start(run_id, artifact=None, *, java_accessibility=False):
    identifier(run_id)
    env = os.environ.copy()
    env["SURPAC2_PICTURE"] = "msw/window0"
    if java_accessibility:
        flag = "-Djavax.accessibility.assistive_technologies=com.sun.java.accessibility.AccessBridge"
        existing = env.get("JAVA_TOOL_OPTIONS", "")
        if "javax.accessibility.assistive_technologies" in existing and flag not in existing.split():
            raise ValueError("Existing child Java accessibility configuration differs; do not overwrite it")
        env["JAVA_TOOL_OPTIONS"] = existing if flag in existing.split() else (existing + " " + flag).strip()
    run = PROJECT / "runs" / run_id
    if not run.resolve().is_relative_to(PROJECT.resolve() / "runs"):
        raise ValueError("Launch directory resolves outside the project's runs directory")
    source = source_copy(artifact) if artifact is not None else None
    if run.exists():
        if source is not None and (run / "binding.json").is_file():
            binding = json.loads((run / "binding.json").read_text(encoding="utf8"))
            if (binding.get("source_artifact") == artifact and binding.get("source_sha256") == source[1]
                    and binding.get("owned") is True and any(
                        asdict(identity) == binding["identity"] for identity in discover_sessions())):
                if java_accessibility and not json.loads((run / "owned_launch.json").read_text(encoding="utf8")).get("java_accessibility_enabled"):
                    raise ValueError("This live copy was not enabled for Java controls; preserve it and request a genuinely new work copy")
                return dict(binding, reused_live_session=True)
        raise ValueError(f"Launch {run_id} already reserved or ended; inspect its binding/owned_launch.json. "
                         "Reconnect the verified live identity; use a new run_id only for a genuinely new launch")
    executable_sha256 = hashlib.sha256(SURPAC_EXE.read_bytes()).hexdigest()
    run.mkdir()
    native_defaults = isolate_native_config(run / "defaults-display.ssi", PROJECT)
    if source is None:
        rows = [dict(string_id=1, segment_index=0, point_index=i, x=x, y=y, z=z,
                     d1="解释候选", d2="fixture", d3="")
                for i, (x, y, z) in enumerate([(0, 0, 0), (10, 5, 3), (20, 4, 6), (30, 9, 4), (40, 7, 8)])]
        write_native_string(run / "input1.str", rows)
    else:
        shutil.copyfile(source[0], run / "input1.str")
        if hashlib.sha256((run / "input1.str").read_bytes()).hexdigest() != source[1]:
            raise ValueError("Source changed during copying; no Surpac process was started")
    macro = '''SclCreateSwa swa sp_companion_base
$swa SclSwaOpenFile input1.str
set vp [SclViewport getActive]
$vp SclSetActiveLayer $swa
$swa SclGetStrings strings
$strings SclDraw
SclViewport zoomAll $vp
set f [open bootstrap.tsv w]
fconfigure $f -encoding utf-8 -translation lf
puts $f "pid\\t[pid]"
puts $f "cwd\\t[pwd]"
puts $f "tcl\\t[info patchlevel]"
close $f
'''
    (run / "bootstrap.tcl").write_text(macro, encoding="ascii")
    with (run / "stdout.log").open("xb") as out, (run / "stderr.log").open("xb") as err:
        child = launch_surpac([str(SURPAC_EXE), "-trans", native_defaults['startup_translate'], "-defaults", "defaults-display.ssi", "bootstrap.tcl"],
            root=PROJECT, cwd=run, env=env, stdout=out, stderr=err)
    launch = dict(pid=child.pid, executable=str(SURPAC_EXE), executable_sha256=executable_sha256,
                  native_defaults=native_defaults, cwd=str(run), owned=True,
                  execution_desktop=getattr(child, 'desktop_name', 'isolated_guest_desktop'),
                  scope="synthetic interpretation fixture, no original data" if source is None else "real project STR work copy",
                  source_artifact=artifact, source_sha256=None if source is None else source[1],
                  licence_entitlement_verified=False, java_accessibility_enabled=bool(java_accessibility))
    (run / "owned_launch.json").write_text(json.dumps(launch, indent=2), encoding="utf8")
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        if child.poll() is not None:
            raise RuntimeError(f"Owned Surpac exited {child.returncode}; inspect {run}")
        if (run / "bootstrap.tsv").exists():
            sessions = [s for s in discover_sessions() if s.pid == child.pid]
            if len(sessions) == 1:
                identity = sessions[0]
                alias = "sp-" + hashlib.sha256(identity.session_id.encode()).hexdigest()[:24]
                binding = dict(session_id=alias, identity=asdict(identity), owned=True,
                               cwd=str(run), fixture=str((run / "input1.str").relative_to(PROJECT)),
                               working_input_name="input1.str")
                if source is not None:
                    binding.update(source_artifact=artifact, source_sha256=source[1],
                                   source_point_count=source[2], source_preserved=(
                                       hashlib.sha256(source[0].read_bytes()).hexdigest() == source[1]))
                    binding.pop("fixture")
                root = PROJECT / "runs/surpac-session" / alias
                root.mkdir(parents=True)
                (root / "binding.json").write_text(json.dumps(binding, indent=2), encoding="utf8")
                (run / "binding.json").write_text(json.dumps(binding, indent=2), encoding="utf8")
                if str(launch['execution_desktop']).startswith('SurpacNative_'):
                    # Reuse the guarded USER32 helper in a separate desktop-bound
                    # process. No Java bridge, host focus or physical input needed.
                    from surpac_bridge.java_control_service import JavaControlService
                    binding['native_window_layout'] = JavaControlService(PROJECT)._call(alias, 'prepare')
                    (root / "binding.json").write_text(json.dumps(binding, indent=2), encoding="utf8")
                    (run / "binding.json").write_text(json.dumps(binding, indent=2), encoding="utf8")
                return binding
        time.sleep(0.25)
    raise TimeoutError(f"Owned session {child.pid} bootstrap not ready; reconcile {run}, never relaunch blindly")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("run_id")
    parser.add_argument("--artifact", help="Real ASCII STR copy under project runs/ or deliverables/")
    args = parser.parse_args()
    print(json.dumps(start(args.run_id, args.artifact), ensure_ascii=False))
