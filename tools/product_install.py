"""Standard-library-only product local installer, updater, diagnostic doctor, and remover.

Operates entirely offline without external packages, global registry/PATH mutations,
or dependencies on developer checkout / venv paths.
"""
from __future__ import annotations

import argparse
import datetime
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
import uuid


GENERATED_CONFIG_FILES = [
    "runtime.local.json",
    "installed_manifest.json",
    "mcp.json",
    ".mcp.json",
    "dsh.cordis.patch.yml",
    "codex.config.toml",
    ".codex/config.toml.snippet",
]


def _publish_directory(source: Path, target: Path) -> None:
    """Retry a short Windows sharing conflict while the destination is still absent."""
    for delay in (0.05, 0.1, 0.2, 0.4, None):
        try:
            os.replace(source, target)
            return
        except PermissionError as error:
            if (delay is None or os.name != "nt" or getattr(error, "winerror", None) not in (5, 32)
                    or not source.is_dir() or target.exists() or target.is_symlink()):
                raise
            time.sleep(delay)


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(65536):
            h.update(chunk)
    return h.hexdigest()


def _validate_relative_path(rel: str, root: Path, label: str = "Path") -> str:
    if not isinstance(rel, str) or not rel.strip():
        raise ValueError(f"{label} must be a non-empty string: {rel!r}")
    norm = rel.replace("\\", "/").strip()
    if norm.startswith("/") or norm.startswith("\\") or (len(norm) > 1 and norm[1] == ":") or (":" in norm):
        raise ValueError(f"Absolute paths or alternate streams forbidden in {label}: {rel}")
    parts = norm.split("/")
    if any(p in ("..", ".") or not p for p in parts):
        raise ValueError(f"Path traversal ('..') forbidden in {label}: {rel}")
    resolved_root = root.resolve()
    resolved_path = (root / norm).resolve()
    if resolved_path == resolved_root:
        raise PermissionError(f"{label} resolves to root boundary itself: {rel}")
    try:
        resolved_path.relative_to(resolved_root)
    except ValueError:
        raise PermissionError(f"{label} escapes root boundary: {rel} ({resolved_path} outside {resolved_root})")
    curr = root / norm
    while curr != root and curr != curr.parent:
        if curr.is_symlink() or os.path.islink(curr):
            raise PermissionError(f"Symlinks and junction parents are rejected in {label}: {rel}")
        curr = curr.parent
    return norm


def _assert_boundary(path: Path, boundary: Path, label: str = "Path") -> None:
    p_res = path.resolve()
    b_res = boundary.resolve()
    if p_res == b_res:
        raise PermissionError(f"{label} {p_res} is boundary itself {b_res}")
    try:
        p_res.relative_to(b_res)
    except ValueError:
        raise PermissionError(f"{label} {p_res} escapes boundary {b_res}")


def _safe_rmtree(dir_path: Path, boundary: Path) -> None:
    if not dir_path.exists():
        return
    p_res = dir_path.resolve()
    b_res = boundary.resolve()
    if p_res == b_res:
        raise PermissionError(f"Refusing recursive removal: target {p_res} is boundary directory itself")
    try:
        p_res.relative_to(b_res)
    except ValueError:
        raise PermissionError(f"Refusing recursive removal: {p_res} is not inside boundary {b_res}")
    if dir_path.is_symlink() or os.path.islink(dir_path):
        raise PermissionError(f"Refusing recursive removal on symlink or junction: {dir_path}")
    curr = dir_path.parent
    while curr != boundary and curr != curr.parent:
        if curr.is_symlink() or os.path.islink(curr):
            raise PermissionError(f"Refusing recursive removal under symlink/junction parent: {curr}")
        curr = curr.parent
    shutil.rmtree(dir_path)


def _escape_toml_path(p: Path) -> str:
    # Return POSIX forward-slash path which is valid in TOML on Windows
    return p.resolve().as_posix()


def _load_bundle_manifest(bundle_dir: Path) -> dict:
    manifest_path = bundle_dir / "bundle_manifest.json"
    if not manifest_path.is_file():
        manifest_path = bundle_dir / "manifest.json"
    if not manifest_path.is_file():
        raise FileNotFoundError(f"Bundle manifest not found in {bundle_dir}")
    data = json.loads(manifest_path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or "files" not in data:
        raise ValueError(f"Invalid bundle manifest structure in {manifest_path}")
    return data


def verify_bundle_integrity(bundle_dir: Path, manifest: dict) -> None:
    if not isinstance(manifest, dict):
        raise ValueError("Bundle manifest must be a dictionary")
    files_list = manifest.get("files")
    if not isinstance(files_list, list) or not files_list:
        raise ValueError("Bundle manifest must contain a non-empty 'files' list")

    seen_case: set[str] = set()
    declared_bundle_paths: set[str] = set()

    for entry in files_list:
        if not isinstance(entry, dict) or "path" not in entry or "sha256" not in entry:
            raise ValueError(f"Invalid entry in bundle manifest: {entry!r}")
        raw_path = entry["path"]
        norm_path = _validate_relative_path(raw_path, bundle_dir, label="Bundle file")

        folded = norm_path.casefold()
        if folded in seen_case:
            raise ValueError(f"Duplicate or case collision in bundle manifest: {norm_path}")
        seen_case.add(folded)

        expected_sha = entry["sha256"]
        if not isinstance(expected_sha, str) or len(expected_sha) != 64 or not all(c in "0123456789abcdefABCDEF" for c in expected_sha):
            raise ValueError(f"Invalid SHA-256 digest in bundle manifest for {norm_path}: {expected_sha!r}")

        fpath = bundle_dir / norm_path
        if not fpath.is_file():
            raise ValueError(f"Bundle corrupted: missing declared file: {norm_path}")
        if "size_bytes" in entry:
            exp_size = entry["size_bytes"]
            if not isinstance(exp_size, int) or exp_size < 0:
                raise ValueError(f"Invalid size_bytes for {norm_path}: {exp_size!r}")
            if fpath.stat().st_size != exp_size:
                raise ValueError(f"Bundle tampered: size mismatch for {norm_path} (expected {exp_size}, got {fpath.stat().st_size})")

        actual_sha = sha256_file(fpath)
        if actual_sha.lower() != expected_sha.lower():
            raise ValueError(f"Bundle tampered: SHA-256 mismatch for {norm_path} (expected {expected_sha}, got {actual_sha})")

        declared_bundle_paths.add(norm_path)

    # Check for undeclared added files on disk
    for p in bundle_dir.rglob("*"):
        if p.is_file():
            disk_rel = p.relative_to(bundle_dir).as_posix()
            if disk_rel in ("bundle_manifest.json", "manifest.json"):
                continue
            if disk_rel not in declared_bundle_paths:
                raise ValueError(f"Bundle corrupted: undeclared file found in bundle: {disk_rel}")


def _validate_installed_manifest(target_dir: Path, manifest_data: dict) -> list[dict]:
    if not isinstance(manifest_data, dict):
        raise ValueError("installed_manifest.json must be a JSON dictionary")
    if manifest_data.get("schema") != "surpac-installed/v1":
        raise ValueError(f"Invalid installed manifest schema: {manifest_data.get('schema')!r}")

    files = manifest_data.get("files")
    if not isinstance(files, list) or not files:
        raise ValueError("installed_manifest.json must contain a non-empty 'files' list")

    file_count = manifest_data.get("file_count")
    if not isinstance(file_count, int) or file_count <= 0 or file_count != len(files):
        raise ValueError(f"installed_manifest.json file_count mismatch: expected {len(files)}, got {file_count}")

    seen_case: set[str] = set()
    validated_files: list[dict] = []

    for entry in files:
        if not isinstance(entry, dict) or "path" not in entry or "sha256" not in entry:
            raise ValueError(f"Invalid entry in installed manifest: {entry!r}")
        raw_path = entry["path"]
        norm_path = _validate_relative_path(raw_path, target_dir, label="Installed file")

        folded = norm_path.casefold()
        if folded in seen_case:
            raise ValueError(f"Duplicate or case collision in installed manifest: {norm_path}")
        seen_case.add(folded)

        sha = entry["sha256"]
        if not isinstance(sha, str) or len(sha) != 64 or not all(c in "0123456789abcdefABCDEF" for c in sha):
            raise ValueError(f"Invalid SHA-256 digest in installed manifest for {norm_path}: {sha!r}")

        validated_files.append({
            "path": norm_path,
            "sha256": sha.lower(),
            "size_bytes": entry.get("size_bytes", 0),
            "origin": entry.get("origin", "application"),
        })
    return validated_files


def _generate_target_configs(dest_dir: Path, final_target_dir: Path, python_exe: Path, mcp_server_script: Path) -> None:
    # 1. Target-local stdio mcp.json & .mcp.json written to dest_dir with final_target_dir paths
    mcp_config = {
        "$schema": "https://agent-plugins.org/schemas/1.0.0/mcp.schema.json",
        "mcpServers": {
            "surpac-agent": {
                "type": "stdio",
                "command": str(python_exe),
                "args": ["-X", "utf8", "-B", str(mcp_server_script)],
                "cwd": str(final_target_dir)
            }
        }
    }
    mcp_text = json.dumps(mcp_config, indent=2, ensure_ascii=False) + "\n"
    (dest_dir / "mcp.json").write_text(mcp_text, encoding="utf-8")
    (dest_dir / ".mcp.json").write_text(mcp_text, encoding="utf-8")

    # If plugin manifests exist in target subfolders, update them too
    for plugin_rel in ("plugins/surpac-agent/mcp.json", ".codex-plugin/.mcp.json"):
        p = dest_dir / plugin_rel
        if p.parent.exists():
            p.write_text(mcp_text, encoding="utf-8")

    # 2. DSH Cordis patch overlay (JSON is valid YAML)
    dsh_overlay = [{
        "insert": [{
            "id": "mcp-surpac-agent",
            "name": "@deepseek-ai/dsh-mcp-client",
            "config": {
                "serverName": "surpac",
                "transport": "stdio",
                "command": str(python_exe),
                "args": ["-X", "utf8", "-B", str(mcp_server_script)],
                "cwd": str(final_target_dir),
                "env": {"PYTHONIOENCODING": "utf-8"},
                "toolCallTimeoutMs": 120000,
                "failOnStartupError": True,
            },
        }]
    }]
    dsh_text = json.dumps(dsh_overlay, indent=2, ensure_ascii=False) + "\n"
    (dest_dir / "dsh.cordis.patch.yml").write_text(dsh_text, encoding="utf-8")

    # 3. Project Codex TOML snippet
    codex_toml = (
        f"# Project-local Codex MCP server configuration\n"
        f"[mcp_servers.surpac]\n"
        f"command = \"{_escape_toml_path(python_exe)}\"\n"
        f"args = [\"-X\", \"utf8\", \"-B\", \"{_escape_toml_path(mcp_server_script)}\"]\n"
        f"cwd = \"{_escape_toml_path(final_target_dir)}\"\n"
    )
    (dest_dir / "codex.config.toml").write_text(codex_toml, encoding="utf-8")
    dot_codex = dest_dir / ".codex"
    dot_codex.mkdir(parents=True, exist_ok=True)
    (dot_codex / "config.toml.snippet").write_text(codex_toml, encoding="utf-8")


def install(
    bundle: str | Path,
    target: str | Path,
    surpac_executable: str | Path,
) -> dict:
    bundle_dir = Path(bundle).resolve()
    if not bundle_dir.is_dir():
        raise FileNotFoundError(f"Bundle directory does not exist: {bundle_dir}")

    target_dir = Path(target).resolve()
    if target_dir.exists():
        raise FileExistsError(
            f"Installation target already exists: {target_dir}. "
            "Installation requires a NEW destination directory to prevent overwrites."
        )

    surpac_path = Path(surpac_executable)
    if not surpac_path.is_absolute() or surpac_path.name.casefold() != "surpac2.exe":
        raise ValueError("surpac_executable must be an absolute path ending in surpac2.exe")
    abs_surpac = surpac_path.resolve()

    # Verify bundle hashes before doing anything
    bundle_manifest = _load_bundle_manifest(bundle_dir)
    verify_bundle_integrity(bundle_dir, bundle_manifest)

    app_src = bundle_dir / "application"
    rt_src = bundle_dir / "runtime"
    if not app_src.is_dir():
        raise FileNotFoundError(f"Bundle is missing 'application/' directory: {app_src}")
    if not rt_src.is_dir():
        raise FileNotFoundError(f"Bundle is missing 'runtime/' directory: {rt_src}")

    target_parent = target_dir.parent
    target_parent.mkdir(parents=True, exist_ok=True)

    while True:
        staging_dir = target_parent / f".staging_{target_dir.name}_{uuid.uuid4().hex}"
        if not staging_dir.exists():
            staging_dir.mkdir(parents=True, exist_ok=False)
            break

    try:
        # 1. Copy ONLY declared verified files
        for entry in bundle_manifest["files"]:
            rel = entry["path"]
            src_f = bundle_dir / rel
            if rel.startswith("application/"):
                app_rel = rel[len("application/"):]
                dst = staging_dir / app_rel
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src_f, dst)
            elif rel.startswith("runtime/"):
                dst = staging_dir / rel
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src_f, dst)

        # 2. Write target/runtime.local.json with surpac-runtime/v1 schema
        rt_binding = {
            "schema": "surpac-runtime/v1",
            "scientific_python": "runtime/python.exe",
            "surpac_executable": str(abs_surpac),
        }
        rt_binding_path = staging_dir / "runtime.local.json"
        rt_binding_path.write_text(
            json.dumps(rt_binding, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8"
        )

        # 3. Generate target-local configs
        py_exe = target_dir / "runtime/python.exe"
        mcp_py = target_dir / ("tools/agent_mcp.py" if (staging_dir / "tools/agent_mcp.py").is_file() else
                              "tools/isolated_mcp.py" if (staging_dir / "tools/isolated_mcp.py").is_file() else "tools/mcp_server.py")
        _generate_target_configs(staging_dir, target_dir, py_exe, mcp_py)

        # 4. Assemble final manifest entries with final bytes and deduplicate
        entries_map: dict[str, dict] = {}
        for entry in bundle_manifest["files"]:
            rel = entry["path"]
            if rel.startswith("application/"):
                app_rel = rel[len("application/"):]
                dst = staging_dir / app_rel
                if dst.is_file():
                    entries_map[app_rel] = {
                        "path": app_rel,
                        "size_bytes": dst.stat().st_size,
                        "sha256": sha256_file(dst),
                        "origin": "application",
                    }
            elif rel.startswith("runtime/"):
                dst = staging_dir / rel
                if dst.is_file():
                    entries_map[rel] = {
                        "path": rel,
                        "size_bytes": dst.stat().st_size,
                        "sha256": sha256_file(dst),
                        "origin": "runtime",
                    }

        generated_candidates = [
            "runtime.local.json",
            "mcp.json",
            ".mcp.json",
            "dsh.cordis.patch.yml",
            "codex.config.toml",
            ".codex/config.toml.snippet",
            "plugins/surpac-agent/mcp.json",
            ".codex-plugin/.mcp.json",
        ]
        for gen_rel in generated_candidates:
            dst = staging_dir / gen_rel
            if dst.is_file():
                entries_map[gen_rel] = {
                    "path": gen_rel,
                    "size_bytes": dst.stat().st_size,
                    "sha256": sha256_file(dst),
                    "origin": "generated",
                }

        installed_entries = sorted(entries_map.values(), key=lambda x: x["path"])
        now_utc = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        installed_manifest = {
            "schema": "surpac-installed/v1",
            "bundle_version": bundle_manifest.get("version", "unknown"),
            "installed_at_utc": now_utc,
            "target_dir": str(target_dir),
            "file_count": len(installed_entries),
            "files": installed_entries,
        }
        (staging_dir / "installed_manifest.json").write_text(
            json.dumps(installed_manifest, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8"
        )

        # 5. Verify boundaries before atomic commit
        _assert_boundary(staging_dir, target_parent, label="Staging directory")
        _assert_boundary(target_dir, target_parent, label="Target directory")

        _publish_directory(staging_dir, target_dir)

    except Exception:
        if staging_dir.exists():
            _safe_rmtree(staging_dir, target_parent)
        raise

    return {
        "status": "INSTALLED",
        "target": str(target_dir),
        "bundle_version": bundle_manifest.get("version"),
        "files_installed": len(installed_entries),
        "scientific_python": str(target_dir / "runtime/python.exe"),
        "surpac_executable": str(abs_surpac),
    }


def doctor(root: str | Path, json_output: bool = False) -> dict:
    target_dir = Path(root).resolve()
    report: dict = {
        "target": str(target_dir),
        "exists": target_dir.is_dir(),
        "status": "UNKNOWN",
        "manifest": {},
        "tampered_files": [],
        "missing_files": [],
        "bindings": {},
        "interpreter": {},
        "surpac": {},
        "access_driver": {},
    }

    if not target_dir.is_dir():
        report["status"] = "UNHEALTHY"
        report["error"] = f"Target directory does not exist: {target_dir}"
        return report

    manifest_path = target_dir / "installed_manifest.json"
    if not manifest_path.is_file():
        report["status"] = "UNHEALTHY"
        report["error"] = "Target is not a valid installation (missing installed_manifest.json)"
        return report

    try:
        manifest_data = json.loads(manifest_path.read_text(encoding="utf-8"))
    except Exception as e:
        report["status"] = "UNHEALTHY"
        report["error"] = f"installed_manifest.json corrupted: {e}"
        return report

    try:
        validated_entries = _validate_installed_manifest(target_dir, manifest_data)
    except Exception as e:
        report["status"] = "UNHEALTHY"
        report["error"] = f"installed_manifest.json invalid schema: {e}"
        return report

    report["manifest"] = {
        "bundle_version": manifest_data.get("bundle_version"),
        "file_count": manifest_data.get("file_count"),
    }

    # 1. Verify all owned file hashes
    verified_count = 0
    for entry in validated_entries:
        rel = entry["path"]
        exp_sha = entry["sha256"]
        fpath = target_dir / rel
        if not fpath.is_file():
            report["missing_files"].append(rel)
        else:
            actual_sha = sha256_file(fpath)
            if actual_sha.lower() != exp_sha.lower():
                report["tampered_files"].append({
                    "path": rel,
                    "expected_sha256": exp_sha,
                    "actual_sha256": actual_sha,
                })
            else:
                verified_count += 1
    report["manifest"]["verified_files"] = verified_count

    # 2. Check runtime bindings
    rt_binding_path = target_dir / "runtime.local.json"
    if not rt_binding_path.is_file():
        report["bindings"]["status"] = "MISSING"
    else:
        try:
            rt_data = json.loads(rt_binding_path.read_text(encoding="utf-8"))
            if rt_data.get("schema") != "surpac-runtime/v1":
                report["bindings"]["status"] = "INVALID_SCHEMA"
            else:
                report["bindings"]["status"] = "VALID"
                report["bindings"]["scientific_python"] = rt_data.get("scientific_python")
                report["bindings"]["surpac_executable"] = rt_data.get("surpac_executable")
        except Exception as e:
            report["bindings"]["status"] = "CORRUPTED"
            report["bindings"]["error"] = str(e)

    # 3. Check private interpreter and package imports
    py_exe = target_dir / "runtime/python.exe"
    if not py_exe.is_file():
        report["interpreter"]["status"] = "MISSING"
        report["interpreter"]["path"] = str(py_exe)
    else:
        report["interpreter"]["path"] = str(py_exe)
        # On Windows, verify PE executable magic before attempting process launch
        is_executable = True
        if sys.platform == "win32":
            try:
                with open(py_exe, "rb") as f:
                    is_executable = (f.read(2) == b"MZ")
            except OSError:
                is_executable = False

        if not is_executable:
            report["interpreter"]["status"] = "INVALID_BINARY"
            report["interpreter"]["imports"] = "FAIL"
            report["interpreter"]["stderr"] = "runtime/python.exe is not a valid Windows executable binary"
        else:
            # Exercise the private numerical payload, including the GEOS wheel.
            code = "import mcp, numpy, scipy, openpyxl, pykrige, shapely; from shapely import geos_version_string; print('IMPORTS_OK')"
            try:
                proc = subprocess.run(
                    [str(py_exe), "-X", "utf8", "-B", "-c", code],
                    capture_output=True,
                    text=True,
                    timeout=15,
                )
                if proc.returncode == 0 and "IMPORTS_OK" in proc.stdout:
                    report["interpreter"]["imports"] = "PASS"
                else:
                    report["interpreter"]["imports"] = "FAIL"
                    report["interpreter"]["stderr"] = proc.stderr.strip()
            except Exception as e:
                report["interpreter"]["imports"] = "ERROR"
                report["interpreter"]["error"] = str(e)

    # 4. Check Surpac executable (report missing without claiming licensed module)
    configured_surpac = report["bindings"].get("surpac_executable")
    if configured_surpac:
        surpac_p = Path(configured_surpac)
        if surpac_p.is_file():
            report["surpac"] = {
                "status": "FOUND",
                "path": str(surpac_p),
                "note": "Executable present; Dassault GEOVIA license managed externally",
            }
        else:
            report["surpac"] = {
                "status": "MISSING",
                "path": str(surpac_p),
                "note": "Surpac executable path configured but file does not exist on disk",
            }
    else:
        report["surpac"] = {
            "status": "UNCONFIGURED",
            "note": "No surpac_executable configured in runtime.local.json",
        }

    # 5. Check Microsoft Access / ODBC Driver on Windows
    if sys.platform == "win32":
        try:
            import winreg
            key = winreg.OpenKey(
                winreg.HKEY_LOCAL_MACHINE,
                r"SOFTWARE\ODBC\ODBCINST.INI\ODBC Drivers",
                0,
                winreg.KEY_READ,
            )
            drivers: list[str] = []
            i = 0
            while True:
                try:
                    name, _, _ = winreg.EnumValue(key, i)
                    drivers.append(name)
                    i += 1
                except OSError:
                    break
            winreg.CloseKey(key)
            access_found = any("Access" in d for d in drivers)
            report["access_driver"] = {
                "status": "FOUND" if access_found else "MISSING",
                "access_driver_present": access_found,
                "note": "Microsoft Access ODBC driver required for Surpac MDB database connection",
            }
        except Exception as e:
            report["access_driver"] = {
                "status": "CHECK_FAILED",
                "error": str(e),
                "note": "Could not query ODBC registry key",
            }
    else:
        report["access_driver"] = {
            "status": "NOT_APPLICABLE",
            "note": "Non-Windows platform",
        }

    # Overall health determination
    has_tampered = bool(report["tampered_files"])
    has_missing = bool(report["missing_files"])
    bindings_ok = report["bindings"].get("status") == "VALID"
    imports_ok = report["interpreter"].get("imports") == "PASS"

    if has_tampered or has_missing or not bindings_ok:
        report["status"] = "UNHEALTHY"
    elif not imports_ok:
        report["status"] = "WARNING_INTERPRETER"
    elif report["surpac"].get("status") != "FOUND" or report["access_driver"].get("status") == "MISSING":
        report["status"] = "HEALTHY_WITH_EXTERNAL_PREREQUISITES"
    else:
        report["status"] = "HEALTHY"

    return report


def update(
    bundle: str | Path,
    root: str | Path,
) -> dict:
    bundle_dir = Path(bundle).resolve()
    target_dir = Path(root).resolve()

    if not bundle_dir.is_dir():
        raise FileNotFoundError(f"Bundle directory does not exist: {bundle_dir}")
    if not target_dir.is_dir():
        raise FileNotFoundError(f"Target installation directory does not exist: {target_dir}")

    # 1. Verify bundle integrity first before touching target
    bundle_manifest = _load_bundle_manifest(bundle_dir)
    verify_bundle_integrity(bundle_dir, bundle_manifest)

    # 2. Check current target integrity and refuse if owned code was modified
    manifest_path = target_dir / "installed_manifest.json"
    if not manifest_path.is_file():
        raise ValueError(f"Cannot update: target is missing installed_manifest.json ({target_dir})")

    old_manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    validated_old_files = _validate_installed_manifest(target_dir, old_manifest)
    for entry in validated_old_files:
        rel = entry["path"]
        exp_sha = entry["sha256"]
        p = target_dir / rel
        if not p.is_file():
            raise ValueError(f"Refusing update: owned file is missing: {rel}")
        actual_sha = sha256_file(p)
        if actual_sha.lower() != exp_sha.lower():
            raise ValueError(
                f"Refusing update: owned file has been modified by user: {rel} "
                f"(expected {exp_sha}, got {actual_sha}). Revert edits before updating."
            )

    # 3. Detect collisions with unowned customer files before mutation
    incoming_files: dict[str, Path] = {}
    incoming_hashes: dict[str, str] = {}
    for entry in bundle_manifest["files"]:
        rel = entry["path"]
        if rel.startswith("application/"):
            target_rel = rel[len("application/"):]
            incoming_files[target_rel] = bundle_dir / rel
            incoming_hashes[target_rel] = entry["sha256"]
        elif rel.startswith("runtime/"):
            incoming_files[rel] = bundle_dir / rel
            incoming_hashes[rel] = entry["sha256"]

    old_owned_paths = {entry["path"] for entry in validated_old_files}
    for target_rel in incoming_files:
        dest = target_dir / target_rel
        if dest.exists() and target_rel not in old_owned_paths:
            raise FileExistsError(
                f"Collision detected: new release would overwrite unowned customer file: {target_rel}"
            )

    # 4. Back up only owned files that can change, plus generated configs.
    # Bundle and installed hashes were verified above. Unchanged runtime files
    # need neither a write nor a duplicate backup during an application update.
    while True:
        backup_dir = target_dir / f".update_backup_{uuid.uuid4().hex}"
        if not backup_dir.exists():
            backup_dir.mkdir(parents=True, exist_ok=False)
            break

    files_to_backup = {
        entry["path"] for entry in validated_old_files
        if incoming_hashes.get(entry["path"]) != entry["sha256"]
    } | {
        "installed_manifest.json",
        "runtime.local.json",
        "mcp.json",
        ".mcp.json",
        "dsh.cordis.patch.yml",
        "codex.config.toml",
        ".codex/config.toml.snippet",
        "plugins/surpac-agent/mcp.json",
        ".codex-plugin/.mcp.json",
    }

    created_paths: list[str] = []
    try:
        for rel in files_to_backup:
            src_file = target_dir / rel
            if src_file.is_file():
                dst_file = backup_dir / rel
                dst_file.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src_file, dst_file)

        # Back up existing runtime.local.json to preserve user configured surpac_executable
        rt_binding_path = target_dir / "runtime.local.json"
        saved_surpac_exe = None
        if rt_binding_path.is_file():
            try:
                old_rt = json.loads(rt_binding_path.read_text(encoding="utf-8"))
                saved_surpac_exe = old_rt.get("surpac_executable")
            except Exception:
                pass

        # 5. Apply incoming files from new bundle
        for target_rel, src_path in incoming_files.items():
            dst = target_dir / target_rel
            existed = dst.exists()
            # A running Windows interpreter locks its executable/DLLs. Identical
            # verified bytes need no write, including during a same-runtime update.
            if dst.is_file() and sha256_file(dst) == sha256_file(src_path):
                continue
            dst.parent.mkdir(parents=True, exist_ok=True)
            if not existed:
                created_paths.append(target_rel)
            shutil.copy2(src_path, dst)

        generated_candidates = [
            "runtime.local.json",
            "mcp.json",
            ".mcp.json",
            "dsh.cordis.patch.yml",
            "codex.config.toml",
            ".codex/config.toml.snippet",
            "plugins/surpac-agent/mcp.json",
            ".codex-plugin/.mcp.json",
        ]

        # Remove old owned files that no longer exist in new bundle
        for old_rel in old_owned_paths:
            if old_rel not in incoming_files and old_rel not in generated_candidates:
                p = target_dir / old_rel
                if p.is_file():
                    p.unlink()

        # Preserve or rewrite runtime.local.json
        if saved_surpac_exe:
            rt_data = {
                "schema": "surpac-runtime/v1",
                "scientific_python": "runtime/python.exe",
                "surpac_executable": saved_surpac_exe,
            }
            rt_binding_path.write_text(
                json.dumps(rt_data, indent=2, ensure_ascii=False) + "\n",
                encoding="utf-8"
            )

        # Regenerate target configs
        py_exe = target_dir / "runtime/python.exe"
        mcp_py = target_dir / ("tools/agent_mcp.py" if (target_dir / "tools/agent_mcp.py").is_file() else
                              "tools/isolated_mcp.py" if (target_dir / "tools/isolated_mcp.py").is_file() else "tools/mcp_server.py")
        _generate_target_configs(target_dir, target_dir, py_exe, mcp_py)

        # Assemble final updated manifest entries with final bytes and deduplicate
        entries_map: dict[str, dict] = {}
        for target_rel in incoming_files:
            dst = target_dir / target_rel
            if dst.is_file():
                origin = "runtime" if target_rel.startswith("runtime/") else "application"
                entries_map[target_rel] = {
                    "path": target_rel,
                    "size_bytes": dst.stat().st_size,
                    "sha256": sha256_file(dst),
                    "origin": origin,
                }
        for gen_rel in generated_candidates:
            dst = target_dir / gen_rel
            if dst.is_file():
                entries_map[gen_rel] = {
                    "path": gen_rel,
                    "size_bytes": dst.stat().st_size,
                    "sha256": sha256_file(dst),
                    "origin": "generated",
                }

        new_installed_entries = sorted(entries_map.values(), key=lambda x: x["path"])
        now_utc = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        new_manifest = {
            "schema": "surpac-installed/v1",
            "bundle_version": bundle_manifest.get("version", "unknown"),
            "updated_at_utc": now_utc,
            "target_dir": str(target_dir),
            "file_count": len(new_installed_entries),
            "files": new_installed_entries,
        }
        manifest_path.write_text(
            json.dumps(new_manifest, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8"
        )

        # Success! Clean up backup directory
        _safe_rmtree(backup_dir, target_dir)

    except Exception as update_err:
        # Rollback: remove proven newly created files and restore backup
        rollback_failed = False
        rollback_err = None
        for rel in created_paths:
            p = target_dir / rel
            if p.is_file():
                try:
                    p.unlink()
                except Exception:
                    pass
        if backup_dir.exists():
            for bp in backup_dir.rglob("*"):
                if bp.is_file():
                    rel = bp.relative_to(backup_dir).as_posix()
                    dst = target_dir / rel
                    try:
                        # Leave an unchanged locked file in place rather than
                        # reporting a failed rollback for bytes already restored.
                        if dst.is_file() and sha256_file(dst) == sha256_file(bp):
                            continue
                        dst.parent.mkdir(parents=True, exist_ok=True)
                        shutil.copy2(bp, dst)
                    except Exception as e:
                        rollback_failed = True
                        rollback_err = e
            if not rollback_failed:
                _safe_rmtree(backup_dir, target_dir)
            else:
                raise RuntimeError(
                    f"Update failed and rollback could not restore all files: {rollback_err}. "
                    f"Backup retained at: {backup_dir}"
                ) from update_err
        raise

    return {
        "status": "UPDATED",
        "target": str(target_dir),
        "new_version": bundle_manifest.get("version"),
        "file_count": len(new_installed_entries),
    }


def remove(root: str | Path) -> dict:
    target_dir = Path(root).resolve()
    if not target_dir.is_dir():
        raise FileNotFoundError(f"Target directory does not exist: {target_dir}")

    manifest_path = target_dir / "installed_manifest.json"
    if not manifest_path.is_file():
        raise ValueError(f"Cannot remove: installed_manifest.json not found in {target_dir}")

    manifest_data = json.loads(manifest_path.read_text(encoding="utf-8"))
    validated_files = _validate_installed_manifest(target_dir, manifest_data)

    # 1. Refuse if any owned file has been modified BEFORE any deletion
    for entry in validated_files:
        rel = entry["path"]
        exp_sha = entry["sha256"]
        p = target_dir / rel
        if p.is_file():
            actual_sha = sha256_file(p)
            if actual_sha.lower() != exp_sha.lower():
                raise ValueError(
                    f"Refusing removal: owned file has been modified: {rel}. "
                    "Preserve user edits or manually delete the directory."
                )

    # 2. Record owned parent directories
    owned_parent_dirs: set[Path] = set()
    for entry in validated_files:
        p = target_dir / entry["path"]
        curr = p.parent
        while curr != target_dir and curr.is_relative_to(target_dir):
            owned_parent_dirs.add(curr)
            curr = curr.parent

    deleted_files: list[str] = []
    locked_files: list[tuple[str, str]] = []
    remaining_entries: list[dict] = []

    # 3. Delete unchanged manifest-owned files
    for entry in validated_files:
        rel = entry["path"]
        p = target_dir / rel
        if p.is_file() or p.is_symlink():
            try:
                p.unlink()
                deleted_files.append(rel)
            except (PermissionError, OSError) as e:
                locked_files.append((rel, str(e)))
                remaining_entries.append(entry)

    # 4. Delete generated configuration files not already deleted
    for gen_rel in GENERATED_CONFIG_FILES:
        if gen_rel == "installed_manifest.json":
            continue
        p = target_dir / gen_rel
        if p.is_file() or p.is_symlink():
            try:
                p.unlink()
                if gen_rel not in deleted_files:
                    deleted_files.append(gen_rel)
            except (PermissionError, OSError) as e:
                if not any(f == gen_rel for f, _ in locked_files):
                    locked_files.append((gen_rel, str(e)))

    # 5. Handle installed_manifest.json: retain with remaining entries if locked files exist
    if locked_files:
        now_utc = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        remaining_manifest = {
            "schema": "surpac-installed/v1",
            "bundle_version": manifest_data.get("bundle_version", "unknown"),
            "installed_at_utc": manifest_data.get("installed_at_utc", now_utc),
            "target_dir": str(target_dir),
            "file_count": len(remaining_entries),
            "files": remaining_entries,
        }
        manifest_path.write_text(
            json.dumps(remaining_manifest, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8"
        )
    else:
        if manifest_path.is_file():
            try:
                manifest_path.unlink()
                deleted_files.append("installed_manifest.json")
            except (PermissionError, OSError) as e:
                locked_files.append(("installed_manifest.json", str(e)))

    # 6. Clean up now-empty OWNED parent directories bottom-up, preserving user folders
    for d in sorted(owned_parent_dirs, key=lambda x: len(x.parts), reverse=True):
        if d.is_dir():
            try:
                d.rmdir()
            except OSError:
                pass

    # Try to remove target_dir itself if empty
    try:
        target_dir.rmdir()
        target_retained = False
    except OSError:
        target_retained = True

    result = {
        "status": "REMOVED" if not locked_files else "PARTIALLY_REMOVED_LOCKED_FILES",
        "target": str(target_dir),
        "deleted_count": len(deleted_files),
        "locked_count": len(locked_files),
        "target_directory_retained": target_retained,
    }

    if locked_files:
        explanation = (
            "Notice: Some files could not be deleted because they are locked by an active process:\n"
            + "\n".join(f"  - {f} ({err})" for f, err in locked_files)
            + "\nThese files were retained. To complete removal, terminate any processes using this "
            "runtime or run removal using an external bundle."
        )
        result["locked_files_explanation"] = explanation
        print(explanation, file=sys.stderr)

    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Surpac Companion Product Local Installer")
    subparsers = parser.add_subparsers(dest="command", required=True)

    # install
    inst_parser = subparsers.add_parser("install", help="Install bundle into a new target directory")
    inst_parser.add_argument("--bundle", required=True, help="Path to unpacked bundle directory")
    inst_parser.add_argument("--target", required=True, help="NEW destination directory to install into")
    inst_parser.add_argument("--surpac-executable", required=True, help="Absolute path to installed surpac2.exe")

    # doctor
    doc_parser = subparsers.add_parser("doctor", help="Inspect and verify an installed target directory")
    doc_parser.add_argument("--root", required=True, help="Target installation root directory")
    doc_parser.add_argument("--json", action="store_true", help="Print structured JSON diagnostics")

    # update
    up_parser = subparsers.add_parser("update", help="Update target installation from a new bundle")
    up_parser.add_argument("--bundle", required=True, help="Path to new unpacked bundle directory")
    up_parser.add_argument("--root", required=True, help="Target installation root directory")

    # remove
    rm_parser = subparsers.add_parser("remove", help="Remove manifest-owned files preserving user data")
    rm_parser.add_argument("--root", required=True, help="Target installation root directory")

    args = parser.parse_args(argv)

    try:
        if args.command == "install":
            res = install(
                bundle=args.bundle,
                target=args.target,
                surpac_executable=args.surpac_executable,
            )
            print(f"[product_install] Successfully installed to {res['target']}")
            print(f"[product_install] Bundle version: {res['bundle_version']} ({res['files_installed']} files)")
            return 0

        elif args.command == "doctor":
            res = doctor(root=args.root, json_output=args.json)
            if args.json:
                print(json.dumps(res, indent=2, ensure_ascii=False))
            else:
                print(f"[product_install doctor] Status: {res['status']}")
                print(f"  Target: {res['target']}")
                print(f"  Verified files: {res['manifest'].get('verified_files', 0)} / {res['manifest'].get('file_count', 0)}")
                if res['tampered_files']:
                    print(f"  TAMPERED files: {len(res['tampered_files'])}")
                if res['missing_files']:
                    print(f"  MISSING files: {len(res['missing_files'])}")
                print(f"  Bindings: {res['bindings'].get('status')}")
                print(f"  Interpreter imports: {res['interpreter'].get('imports', 'N/A')}")
                print(f"  Surpac executable: {res['surpac'].get('status')}")
                print(f"  Access ODBC driver: {res['access_driver'].get('status')}")
            return 0 if res["status"] in ("HEALTHY", "HEALTHY_WITH_EXTERNAL_PREREQUISITES") else 1

        elif args.command == "update":
            res = update(bundle=args.bundle, root=args.root)
            print(f"[product_install] Successfully updated {res['target']} to version {res['new_version']}")
            return 0

        elif args.command == "remove":
            res = remove(root=args.root)
            print(f"[product_install] Removal complete. Deleted {res['deleted_count']} files.")
            if res['locked_count'] > 0:
                print(f"[product_install] Retained {res['locked_count']} locked files.")
            return 0

    except Exception as e:
        print(f"[product_install] ERROR: {e}", file=sys.stderr)
        return 1

    return 0


if __name__ == "__main__":
    sys.exit(main())
