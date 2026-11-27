"""Build the private Windows runtime from pinned official artifacts only.

Run with a Windows x64 CPython 3.13 build interpreter. No global install,
Surpac files, licences, local bindings or optional winapp payload are copied.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import struct
import subprocess
import sys
import urllib.request
import zipfile

VERSION = "3.13.17"
URL = f"https://www.python.org/ftp/python/{VERSION}/python-{VERSION}-embed-amd64.zip"
SHA256 = "9e35319bffedab8b36ad44d8f377cb4f1733bcec257a0b6d04d94f01486ddb38"
MINIMUM_RELEASE_SQLITE = (3, 51, 3)


def verify_runtime_sqlite_version(version_info):
    """Enforce the forward SQLite floor for the embedded release runtime."""
    if (not isinstance(version_info, (tuple, list)) or len(version_info) != 3
            or any(type(part) is not int or part < 0 for part in version_info)):
        raise RuntimeError("Embedded runtime did not report a valid SQLite version")
    version = ".".join(map(str, version_info))
    if tuple(version_info) < MINIMUM_RELEASE_SQLITE:
        minimum = ".".join(map(str, MINIMUM_RELEASE_SQLITE))
        raise RuntimeError(f"Embedded SQLite {version} fails the WAL-reset release gate. Use SQLite {minimum}+.")
    return version


def prepare(output):
    if os.name != "nt" or struct.calcsize("P") != 8 or sys.version_info[:2] != (3, 13):
        raise RuntimeError("Build with Windows x64 CPython 3.13; no implicit cross-platform fallback")
    root = Path(__file__).resolve().parents[1]
    output = Path(output).resolve()
    output.mkdir(parents=True, exist_ok=False)
    downloads = output.parent / "downloads"
    downloads.mkdir(exist_ok=True)
    archive = downloads / f"python-{VERSION}-embed-amd64.zip"
    if not archive.exists():
        with urllib.request.urlopen(URL, timeout=60) as response:
            raw = response.read(20 * 1024 * 1024 + 1)
        if len(raw) > 20 * 1024 * 1024:
            raise ValueError("Embedded runtime exceeds expected size")
        if hashlib.sha256(raw).hexdigest() != SHA256:
            raise ValueError("Official embedded runtime SHA256 mismatch")
        archive.write_bytes(raw)
    if hashlib.sha256(archive.read_bytes()).hexdigest() != SHA256:
        raise ValueError("Cached embedded runtime changed")
    with zipfile.ZipFile(archive) as source:
        for name in source.namelist():
            path = PurePosixPath(name)
            if path.is_absolute() or ".." in path.parts or "\\" in name or ":" in name:
                raise ValueError("Unexpected archive path")
        source.extractall(output)
    site = output / "Lib/site-packages"
    site.mkdir(parents=True)
    command = [sys.executable, "-m", "pip", "--isolated", "install", "--only-binary=:all:",
        "--no-deps", "--require-hashes", "--no-compile", "--no-warn-script-location",
        "--index-url", "https://pypi.org/simple", "--target", str(site),
        "-r", str(root / "requirements-release.lock.txt")]
    proc = subprocess.run(command, capture_output=True, text=True, encoding="utf8", timeout=600)
    (output.parent / "pip-install.log").write_text(proc.stdout + "\n" + proc.stderr, encoding="utf8")
    if proc.returncode:
        raise RuntimeError("Pinned wheel installation failed; see pip-install.log")
    (output / "python313._pth").write_text(
        "python313.zip\n.\nLib/site-packages\nLib/site-packages/win32\n"
        "Lib/site-packages/win32/lib\nLib/site-packages/Pythonwin\n"
        "Lib/site-packages/pywin32_system32\n../src\n../tools\n..\n", encoding="utf8")
    probe = subprocess.run([str(output / "python.exe"), "-X", "utf8", "-B", "-c",
        "import json,sqlite3,sys,mcp,numpy,scipy,openpyxl,pykrige,shapely,win32api,cryptography,opentelemetry.sdk.trace; "
        "from shapely import geos_version_string; "
        "print(json.dumps(dict(python=sys.version, shapely=shapely.__version__, geos=geos_version_string, "
        "sqlite_version_info=sqlite3.sqlite_version_info)))"],
        capture_output=True, text=True, encoding="utf8", timeout=25)
    if probe.returncode:
        raise RuntimeError("Private runtime import probe failed: " + probe.stderr[-3000:])
    try:
        observed = json.loads(probe.stdout)
        version = verify_runtime_sqlite_version(observed["sqlite_version_info"])
        probe_summary = observed["python"] + "\n" + observed["shapely"] + " " + observed["geos"]
    except (ValueError, KeyError, TypeError) as issue:
        raise RuntimeError("Embedded runtime probe did not report its dependencies") from issue
    report = dict(state="PRIVATE_RUNTIME_IMPORTS_VERIFIED", python_url=URL,
        python_sha256=SHA256, requirements_sha256=hashlib.sha256(
            (root / "requirements-release.lock.txt").read_bytes()).hexdigest(),
        probe=probe_summary, sqlite_version=version, sqlite_wal_safe=True,
        global_install=False, surpac_bundled=False,
        optional_winapp_bundled=False, native_execution_verified=False)
    (output.parent / "runtime-build.json").write_text(json.dumps(report, indent=2), encoding="utf8")
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True)
    print(json.dumps(prepare(parser.parse_args().output)))
