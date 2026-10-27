"""Standard-library-only application bundle builder.

Packages application sources and runtime into a self-contained bundle
ready for offline installation without developer source or venv dependencies.
"""
from __future__ import annotations

import argparse
import datetime
import fnmatch
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sys
import time
import uuid
import zipfile


FORBIDDEN_NAME_PATTERNS = [
    "runtime.local.json",
    "executor.local.json",
    "execution.local.json",
    "bootstrap.request.json",
    "isolated",
    "runs",
    "binding.local.json",
    "*binding*",
    "*.pyc",
    "*.pyo",
    "*.log",
    "*.tmp",
    "*.bak",
    "__pycache__",
    ".pytest_cache",
    ".git*",
    ".venv*",
    "node_modules",
    "*.str",
    "*.dtm",
    "surpac2.exe",
    "*.zip",
]


SEMVER_REGEX = re.compile(
    r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)"
    r"(?:-((?:0|[1-9]\d*|\d*[a-zA-Z-][0-9a-zA-Z-]*)(?:\.(?:0|[1-9]\d*|\d*[a-zA-Z-][0-9a-zA-Z-]*))*))?"
    r"(?:\+([0-9a-zA-Z-]+(?:\.[0-9a-zA-Z-]+)*))?$"
)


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


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def is_forbidden(rel_path: str) -> bool:
    norm = rel_path.replace("\\", "/")
    parts = norm.split("/")
    for part in parts:
        for pat in FORBIDDEN_NAME_PATTERNS:
            if fnmatch.fnmatch(part.casefold(), pat.casefold()):
                return True
    return False


def _assert_within_root(path: Path, root: Path, label: str = "Path") -> None:
    resolved_path = path.resolve()
    resolved_root = root.resolve()
    if resolved_path == resolved_root:
        raise PermissionError(f"{label} resolves to root boundary itself: {resolved_path}")
    try:
        resolved_path.relative_to(resolved_root)
    except ValueError:
        raise PermissionError(f"{label} escapes root boundary: {resolved_path} outside {resolved_root}")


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


def parse_manifest(manifest_path: Path) -> list[str]:
    data = json.loads(manifest_path.read_text(encoding="utf-8"))
    if isinstance(data, list):
        raw_list = data
    elif isinstance(data, dict):
        raw_list = data.get("files", [])
    else:
        raise ValueError("Source manifest must be a JSON array or object with 'files' key")

    files: list[str] = []
    for item in raw_list:
        if isinstance(item, str):
            files.append(item)
        elif isinstance(item, dict) and "path" in item:
            files.append(item["path"])
        else:
            raise ValueError(f"Invalid entry in source manifest: {item!r}")
    return files


def build_bundle(
    source_root: str | Path,
    source_manifest: str | Path,
    runtime_dir: str | Path,
    output_dir: str | Path,
    version: str,
    create_zip: bool = False,
    zip_path: str | Path | None = None,
) -> dict:
    src_root = Path(source_root).resolve()
    if not src_root.is_dir():
        raise FileNotFoundError(f"Source root does not exist: {src_root}")

    man_path = Path(source_manifest).resolve()
    if not man_path.is_file():
        raise FileNotFoundError(f"Source manifest does not exist: {man_path}")

    rt_dir = Path(runtime_dir).resolve()
    if not rt_dir.is_dir():
        raise FileNotFoundError(f"Runtime directory does not exist: {rt_dir}")

    out_dir = Path(output_dir).resolve()
    if out_dir.exists():
        try:
            if any(out_dir.iterdir()):
                raise FileExistsError(f"Output directory exists and is not empty: {out_dir}")
        except PermissionError:
            raise FileExistsError(f"Output directory exists: {out_dir}")

    if not SEMVER_REGEX.match(version):
        raise ValueError(f"Version must be a strict Semantic Version string (e.g. 1.0.0, 0.2.9): {version!r}")

    out_parent = out_dir.parent
    out_parent.mkdir(parents=True, exist_ok=True)

    final_zip: Path | None = None
    if create_zip or zip_path is not None:
        final_zip = Path(zip_path).resolve() if zip_path else (out_parent / f"surpac-companion-{version}-bundle.zip")
        if final_zip.exists():
            raise FileExistsError(f"Output ZIP archive already exists: {final_zip}")
        try:
            final_zip.relative_to(out_dir)
            raise ValueError(f"ZIP destination cannot be inside output bundle directory: {final_zip}")
        except ValueError as e:
            if "cannot be inside" in str(e):
                raise

    manifest_entries = parse_manifest(man_path)
    if not manifest_entries:
        raise ValueError("Source manifest is empty; nothing to bundle")

    # Validate application source files
    seen_case_app: set[str] = set()
    app_files_to_copy: list[tuple[str, Path]] = []
    for rel in manifest_entries:
        # Reject traversal
        norm_rel = rel.replace("\\", "/").strip()
        if not norm_rel:
            raise ValueError("Empty path in manifest")
        if norm_rel.startswith("/") or norm_rel.startswith("\\") or (len(norm_rel) > 1 and norm_rel[1] == ":") or (":" in norm_rel):
            raise ValueError(f"Absolute paths or alternate streams forbidden in source manifest: {rel}")
        parts = norm_rel.split("/")
        if any(p in ("..", ".") or not p for p in parts):
            raise ValueError(f"Path traversal ('..') forbidden in source manifest: {rel}")

        folded = norm_rel.casefold()
        if folded in seen_case_app:
            raise ValueError(f"Duplicate or case collision in source manifest: {rel}")
        seen_case_app.add(folded)

        if is_forbidden(norm_rel):
            raise ValueError(f"Forbidden private, log, or data file in manifest: {rel}")

        full_src = (src_root / norm_rel)
        if full_src.is_symlink() or os.path.islink(full_src):
            raise ValueError(f"Symlinks are rejected: {rel}")
        if not full_src.is_file():
            raise FileNotFoundError(f"Manifest source file not found: {rel}")

        _assert_within_root(full_src, src_root, label="Source file")
        app_files_to_copy.append((norm_rel, full_src))

    # Validate runtime files
    seen_case_rt: set[str] = set()
    runtime_files_to_copy: list[tuple[str, Path]] = []
    for rt_path in sorted(rt_dir.rglob("*")):
        if rt_path.is_dir():
            continue
        if rt_path.is_symlink() or os.path.islink(rt_path):
            raise ValueError(f"Symlinks are rejected in runtime: {rt_path}")
        rel_rt = rt_path.relative_to(rt_dir).as_posix()
        if is_forbidden(rel_rt) and not re.fullmatch(r'python[0-9]{2,3}\.zip',rel_rt):
            continue
        folded = rel_rt.casefold()
        if folded in seen_case_rt:
            raise ValueError(f"Duplicate or case collision in runtime files: {rel_rt}")
        seen_case_rt.add(folded)
        _assert_within_root(rt_path, rt_dir, label="Runtime file")
        runtime_files_to_copy.append((rel_rt, rt_path))

    if not runtime_files_to_copy:
        raise ValueError(f"Supplied runtime directory has no usable files: {rt_dir}")

    # Create bundle in exclusive same-parent staging directory without deleting collisions
    while True:
        staging_dir = out_parent / f".staging_bundle_{out_dir.name}_{uuid.uuid4().hex}"
        if not staging_dir.exists():
            staging_dir.mkdir(parents=True, exist_ok=False)
            break

    try:
        app_dest_root = staging_dir / "application"
        rt_dest_root = staging_dir / "runtime"
        app_dest_root.mkdir(parents=True, exist_ok=False)
        rt_dest_root.mkdir(parents=True, exist_ok=False)

        files_manifest_entries: list[dict] = []

        # Copy application files
        for rel, src_file in app_files_to_copy:
            dst_file = app_dest_root / rel
            dst_file.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src_file, dst_file)
            f_sha = sha256_file(dst_file)
            f_size = dst_file.stat().st_size
            bundle_rel = f"application/{rel}"
            files_manifest_entries.append({
                "path": bundle_rel,
                "size_bytes": f_size,
                "sha256": f_sha,
            })

        # Copy runtime files
        for rel, src_file in runtime_files_to_copy:
            dst_file = rt_dest_root / rel
            dst_file.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src_file, dst_file)
            f_sha = sha256_file(dst_file)
            f_size = dst_file.stat().st_size
            bundle_rel = f"runtime/{rel}"
            files_manifest_entries.append({
                "path": bundle_rel,
                "size_bytes": f_size,
                "sha256": f_sha,
            })

        # Write Install.ps1 bootstrap
        install_ps1_content = (
            "# Surpac Companion Bundle Bootstrap Installer\n"
            "[CmdletBinding()]\n"
            "param(\n"
            "    [Parameter(ValueFromRemainingArguments = $true)]\n"
            "    [string[]]$ForwardArgs\n"
            ")\n"
            "$ErrorActionPreference = 'Stop'\n"
            "$BundleDir = $PSScriptRoot\n"
            "$PythonExe = Join-Path $BundleDir 'runtime\\python.exe'\n"
            "$InstallPy = Join-Path $BundleDir 'application\\tools\\product_install.py'\n"
            "if (-not (Test-Path -LiteralPath $PythonExe)) {\n"
            "    Write-Error \"Bundled Python runtime not found at: $PythonExe\"\n"
            "    exit 1\n"
            "}\n"
            "if (-not (Test-Path -LiteralPath $InstallPy)) {\n"
            "    Write-Error \"Bundled product installer not found at: $InstallPy\"\n"
            "    exit 1\n"
            "}\n"
            "& $PythonExe -X utf8 -B $InstallPy install --bundle $BundleDir @ForwardArgs\n"
            "exit $LASTEXITCODE\n"
        )
        install_ps1_path = staging_dir / "Install.ps1"
        install_ps1_path.write_text(install_ps1_content, encoding="utf-8")
        files_manifest_entries.append({
            "path": "Install.ps1",
            "size_bytes": install_ps1_path.stat().st_size,
            "sha256": sha256_file(install_ps1_path),
        })

        files_manifest_entries.sort(key=lambda x: x["path"])

        bundle_manifest = {
            "schema": "surpac-bundle/v1",
            "name": "surpac-companion",
            "version": version,
            "built_at_utc": "2026-01-01T00:00:00Z",
            "file_count": len(files_manifest_entries),
            "files": files_manifest_entries,
        }
        manifest_dest = staging_dir / "bundle_manifest.json"
        manifest_dest.write_text(
            json.dumps(bundle_manifest, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8"
        )

        _assert_within_root(staging_dir, out_parent, label="Staging bundle")
        _assert_within_root(out_dir, out_parent, label="Output bundle")

        # Commit bundle
        _publish_directory(staging_dir, out_dir)

    except Exception:
        if staging_dir.exists():
            _safe_rmtree(staging_dir, out_parent)
        raise

    result = {
        "status": "BUILT",
        "output_dir": str(out_dir),
        "version": version,
        "file_count": len(files_manifest_entries),
        "manifest_path": str(out_dir / "bundle_manifest.json"),
    }

    # Optional deterministic ZIP outside manifest
    if final_zip is not None:
        final_zip.parent.mkdir(parents=True, exist_ok=True)
        _build_deterministic_zip(out_dir, final_zip)
        result["zip_path"] = str(final_zip)
        result["zip_sha256"] = sha256_file(final_zip)

    return result


def _build_deterministic_zip(bundle_dir: Path, zip_dest: Path) -> None:
    fixed_dt = (2026, 1, 1, 0, 0, 0)
    files_to_pack: list[tuple[str, Path]] = []
    for p in bundle_dir.rglob("*"):
        if p.is_file():
            rel = p.relative_to(bundle_dir).as_posix()
            files_to_pack.append((rel, p))
    files_to_pack.sort(key=lambda x: x[0])

    while True:
        temp_zip = zip_dest.parent / f".tmp_{zip_dest.name}_{uuid.uuid4().hex}"
        if not temp_zip.exists():
            break

    try:
        with zipfile.ZipFile(temp_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for rel, src in files_to_pack:
                zinfo = zipfile.ZipInfo(rel, date_time=fixed_dt)
                zinfo.compress_type = zipfile.ZIP_DEFLATED
                # Standard file permission 0o644
                zinfo.external_attr = 0o644 << 16
                with open(src, "rb") as sf:
                    zf.writestr(zinfo, sf.read())
        os.replace(temp_zip, zip_dest)
    except Exception:
        if temp_zip.exists():
            temp_zip.unlink()
        raise


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Surpac Companion Application Bundle Builder")
    parser.add_argument("--source-root", required=True, help="Root directory containing application source")
    parser.add_argument("--source-manifest", required=True, help="JSON manifest with relative paths to copy")
    parser.add_argument("--runtime-dir", required=True, help="Directory containing Python runtime to bundle")
    parser.add_argument("--output-dir", required=True, help="Destination directory for built bundle")
    parser.add_argument("--version", required=True, help="Semantic version string (e.g. 0.2.9)")
    parser.add_argument("--zip", action="store_true", help="Create deterministic ZIP archive of bundle")
    parser.add_argument("--zip-path", default=None, help="Explicit destination path for ZIP archive")

    args = parser.parse_args(argv)
    try:
        res = build_bundle(
            source_root=args.source_root,
            source_manifest=args.source_manifest,
            runtime_dir=args.runtime_dir,
            output_dir=args.output_dir,
            version=args.version,
            create_zip=args.zip,
            zip_path=args.zip_path,
        )
        print(f"[build_product_bundle] Succeeded: version {res['version']} -> {res['output_dir']}")
        print(f"[build_product_bundle] Packaged {res['file_count']} files.")
        if "zip_path" in res:
            print(f"[build_product_bundle] ZIP archive: {res['zip_path']} (SHA256: {res['zip_sha256']})")
        return 0
    except Exception as e:
        print(f"[build_product_bundle] ERROR: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
