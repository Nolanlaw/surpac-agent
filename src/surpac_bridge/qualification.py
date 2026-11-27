"""Read-only installation evidence and offline qualification for Surpac Agent."""

from __future__ import annotations

import asyncio
from contextlib import closing, suppress
from datetime import datetime, timezone
from hashlib import sha256
import importlib
import json
import locale
import os
from pathlib import Path
import platform
import re
import socket
import sqlite3
import sys
from tempfile import TemporaryDirectory

from . import PRODUCT_BUILD
from .file_fingerprints import FileFingerprintCache
from .isolated_executor import inside, load_controller
from .sidecar_blockmodel import INTERNAL_LAYOUT, MDL_PROBE, MDL_V4_MAGIC
from .sqlite_guard import require_wal_safe_sqlite, sqlite_wal_safety_report


BASELINE_SPEC = "docs/surpac-baseline-2020.json"
BASELINE_SCHEMA = "surpac-installation-baseline/v1"
NATIVE_EXE = "x64/bin/surpac2.exe"
FORMS_DIR = "share/resource/forms"
SYSDEFAULTS = "share/etc/sysdefaults.ssi"
CERTIFIED_BASELINE = "CERTIFIED_BASELINE"
DIFF_REQUIRED = "COMPATIBILITY_DIFF_REQUIRED"
PQ_PENDING = "AWAITING_HUMAN_EXPERT_TRIAL"
CORE_TOOL_COUNT = 20
CORE_BYTE_LIMIT = 22_000
LEGACY_TOOL_COUNT = 110
_FORMAL_EVIDENCE = (
    "docs/formal/surpac_commit_protocol.tla",
    "docs/formal/surpac_commit_protocol.cfg",
    "docs/formal/surpac_full_protocol.tla",
    "docs/formal/surpac_full_protocol.cfg",
    "docs/SURPAC_BENCH_V1.md",
)


def _read_json(path: Path):
    raw = path.read_bytes()
    return json.loads(raw.decode("utf-8")), sha256(raw).hexdigest()


def _manifest(root: Path):
    document, digest = _read_json(root / "release_manifest.json")
    if not isinstance(document, dict) or document.get("schema") != "surpac-source-manifest/v1":
        raise ValueError("Expected a surpac-source-manifest/v1 document.")
    files = document.get("files")
    if (not isinstance(files, list) or not files
            or any(not isinstance(name, str) or "\\" in name for name in files)
            or len({name.casefold() for name in files}) != len(files)):
        raise ValueError("Manifest must list unique project-relative POSIX file paths.")
    missing = [name for name in files if not inside(root, name).is_file()]
    declared = set(files)
    undeclared = sorted(path.relative_to(root).as_posix() for path in root.glob("src/surpac_bridge/*.py")
                        if path.is_file() and path.relative_to(root).as_posix() not in declared)
    return dict(status="FAIL" if missing else "PASS", sha256=digest, sha256_scope="manifest_bytes",
                declared_count=len(files), present_count=len(files) - len(missing), missing_files=missing,
                undeclared_bridge_modules=undeclared)


def _vendor_errata(root: Path):
    document, digest = _read_json(root / "data/vendor_errata_2020.json")
    if not isinstance(document, dict) or document.get("surpac_release") != "2020":
        raise ValueError("Expected the Surpac 2020 vendor errata catalog.")
    entries = document.get("entries")
    if not isinstance(entries, list) or not entries:
        raise ValueError("Vendor errata must include entries.")
    ids = set()
    rule_count = 0
    for entry in entries:
        entry_id, evidence, rules = entry["id"], entry["evidence"], entry["rules"]
        if (not isinstance(entry_id, str) or not entry_id.strip() or entry_id in ids
                or not isinstance(evidence, str) or not inside(root, evidence.partition("#")[0]).is_file()
                or not isinstance(rules, list) or not rules):
            raise ValueError("Vendor errata need unique IDs, existing source references and nonempty rules.")
        ids.add(entry_id)
        for rule in rules:
            if (rule["severity"] not in {"BLOCK", "WARN"} or not isinstance(rule["names"], list)
                    or not rule["names"] or not all(isinstance(name, str) and name.strip() for name in rule["names"])
                    or not all(isinstance(rule.get(key), str) and rule[key].strip() for key in ("impact", "alternative"))):
                raise ValueError(f"Invalid vendor errata rule in {entry_id}.")
        rule_count += len(rules)
    return dict(status="PASS", sha256=digest, surpac_release="2020", entry_count=len(entries), rule_count=rule_count)


def _python_runtime():
    missing = []
    for name in ("tkinter", "mcp", "pydantic", "numpy", "shapely"):
        try:
            importlib.import_module(name)
        except (ImportError, OSError):
            missing.append(name)
    supported = sys.version_info >= (3, 12)
    return dict(status="PASS" if supported and not missing else "FAIL", version=platform.python_version(),
                executable=sys.executable, minimum="3.12", missing_dependencies=missing)


def _sqlite_runtime():
    report = sqlite_wal_safety_report()
    with closing(sqlite3.connect(":memory:")) as connection:
        sql_version = connection.execute("SELECT sqlite_version()").fetchone()[0]
    try:
        require_wal_safe_sqlite()
    except RuntimeError:
        gate_allows = False
    else:
        gate_allows = True
    consistent = report["version"] == sql_version and gate_allows == report["safe_for_multi_connection_wal"]
    report.update(status=("PASS" if gate_allows else "WARN") if consistent else "FAIL",
                  sql_version=sql_version, multi_connection_wal_gate_allows=gate_allows)
    return report


def _unicode_paths():
    sample_directory = "矿业 Prüfung_日本語 ° µ [空间 #]"
    sample_name = "样本 données ° µ 01.txt"
    payload = "矿区 / géologie / рудник / 地質 / 36° / 5 µm\n"
    code_pages = dict(locale_encoding=locale.getencoding(), filesystem_encoding=sys.getfilesystemencoding(),
                      stdout_encoding=sys.stdout.encoding, python_utf8_mode=bool(sys.flags.utf8_mode))
    if os.name == "nt":
        from ctypes import windll

        kernel = windll.kernel32
        code_pages.update(windows_ansi=kernel.GetACP(), windows_oem=kernel.GetOEMCP(),
                          console_input=kernel.GetConsoleCP() or None,
                          console_output=kernel.GetConsoleOutputCP() or None)
    with TemporaryDirectory(prefix="surpac-iq-") as scratch:
        directory = Path(scratch) / sample_directory
        directory.mkdir()
        path = directory / sample_name
        path.write_text(payload, encoding="utf-8", newline="\n")
        verified = (path.read_text(encoding="utf-8") == payload and path.read_bytes() == payload.encode("utf-8")
                    and [item.name for item in directory.iterdir()] == [sample_name]
                    and directory.name in os.listdir(scratch))
    return dict(status="PASS" if verified else "FAIL", round_trip=verified,
                sample_directory=sample_directory, sample_filename=sample_name, code_pages=code_pages)


def _isolated_configuration(root: Path):
    relative = "executor.local.json"
    try:
        if not inside(root, relative).is_file():
            return dict(status="SKIPPED", state="NOT_CONFIGURED")
        config = load_controller(root)
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return dict(status="WARN", state="INVALID_CONFIGURATION")
    return dict(status="PASS", state="CONFIG_VALIDATED", provider=config["provider"], guest_runtime="NOT_PROBED")


def _rctl_listener():
    """Exercise the Windows RCTL ownership inspector against a socket owned by this process."""
    if os.name != "nt":
        return dict(status="SKIPPED", state="WINDOWS_INSPECTOR_UNAVAILABLE", evidence="OWNED_LISTENER_SELF_TEST")
    from .session import inspect_listener_security

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        port = listener.getsockname()[1]
        actual = inspect_listener_security(port, os.getpid())
        wrong_owner = inspect_listener_security(port, 0)
    passed = (actual["status"] == "LOOPBACK_ONLY" and actual["owner_matches"]
              and wrong_owner["status"] == "LISTENER_OWNER_UNVERIFIED")
    return dict(status="PASS" if passed else "FAIL", evidence="OWNED_LISTENER_SELF_TEST",
                listener=actual, wrong_owner_status=wrong_owner["status"])


def _file_version(path: Path):
    """Read the PE fixed file-version resource without executing the image."""
    if os.name != "nt":
        return None
    import ctypes
    from ctypes import wintypes

    version = ctypes.WinDLL("version")
    size_of = version.GetFileVersionInfoSizeW
    size_of.argtypes = (wintypes.LPCWSTR, ctypes.POINTER(wintypes.DWORD))
    size_of.restype = wintypes.DWORD
    read = version.GetFileVersionInfoW
    read.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID)
    read.restype = wintypes.BOOL
    query = version.VerQueryValueW
    query.argtypes = (wintypes.LPCVOID, wintypes.LPCWSTR, ctypes.POINTER(wintypes.LPVOID),
                      ctypes.POINTER(wintypes.UINT))
    query.restype = wintypes.BOOL

    size = size_of(str(path), None)
    if not size:
        return None
    buffer = ctypes.create_string_buffer(size)
    fixed, length = wintypes.LPVOID(), wintypes.UINT()
    if not read(str(path), 0, size, buffer) or not query(buffer, "\\", ctypes.byref(fixed), ctypes.byref(length)):
        return None
    if length.value < 13 * ctypes.sizeof(wintypes.DWORD):
        return None
    fields = ctypes.cast(fixed, ctypes.POINTER(wintypes.DWORD))
    if fields[0] != 0xFEEF04BD:
        return None
    high, low = fields[2], fields[3]
    return ".".join(str(part) for part in (high >> 16, high & 0xFFFF, low >> 16, low & 0xFFFF))


def _installation_executable(root: Path, fingerprints: FileFingerprintCache):
    exe = inside(root, NATIVE_EXE)
    if not exe.is_file():
        raise FileNotFoundError(NATIVE_EXE)
    size, digest = fingerprints.read(exe)
    version = _file_version(exe)
    if fingerprints.read(exe) != (size, digest):
        raise OSError("Executable changed while reading its version.")
    return dict(path=NATIVE_EXE, bytes=size, sha256=digest, file_version=version)


def _local_installation(surpac_root):
    root = Path(surpac_root) if surpac_root is not None else Path("E:/Surpac") if os.name == "nt" else None
    if root is None:
        return dict(status="SKIPPED", state="INSTALLATION_NOT_CONFIGURED")
    try:
        details = _installation_executable(root.resolve(), FileFingerprintCache())
    except (OSError, ValueError):
        return dict(status="WARN", state="INSTALLATION_EXECUTABLE_UNAVAILABLE", root=str(root))
    return dict(status="PASS" if details["file_version"] else "WARN", root=str(root.resolve()),
                state="FINGERPRINTED" if details["file_version"] else "VERSION_UNAVAILABLE",
                evidence="READ_ONLY_FILE_METADATA", executable=details)


def _utc_now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _check(function, *args):
    try:
        return function(*args)
    except (ImportError, OSError, RuntimeError, ValueError, KeyError, TypeError, AttributeError) as issue:
        return dict(status="FAIL", error_type=type(issue).__name__, message=str(issue))


def _qualification(phase, checks, warnings=()):
    failed = [name for name, result in checks.items() if result["status"] == "FAIL"]
    return dict(schema="surpac-qualification/v1", phase=phase, status="FAIL" if failed else "PASS",
                observed_at_utc=_utc_now(), product_build=PRODUCT_BUILD, checks=checks,
                failures=failed, warnings=list(warnings))


def run_iq(project_root, *, surpac_root=None):
    """Inspect one source or product tree and return JSON-serializable IQ evidence."""
    root = Path(project_root).resolve()
    checks = dict(python=_check(_python_runtime), sqlite_guard=_check(_sqlite_runtime),
                  release_manifest=_check(_manifest, root), vendor_errata=_check(_vendor_errata, root),
                  unicode_paths=_check(_unicode_paths), surpac_installation=_check(_local_installation, surpac_root),
                  rctl_listener=_check(_rctl_listener), isolated_executor=_check(_isolated_configuration, root))
    warnings = []
    if checks["sqlite_guard"]["status"] == "WARN":
        version = checks["sqlite_guard"]["version"]
        warnings.append(dict(code="SQLITE_MULTI_CONNECTION_WAL_BLOCKED",
                             message=f"SQLite {version} is blocked for multi-connection WAL by the runtime gate."))
    undeclared = checks["release_manifest"].get("undeclared_bridge_modules", [])
    if undeclared:
        warnings.append(dict(code="UNDECLARED_BRIDGE_MODULES", files=undeclared,
                             message="Bridge modules are present outside the source manifest."))
    for key in ("surpac_installation", "isolated_executor"):
        if checks[key]["status"] == "WARN":
            state = checks[key]["state"]
            warnings.append(dict(code=state, message=f"{key.replace('_', ' ').capitalize()} reports {state}."))
    return _qualification("IQ", checks, warnings)


def _mcp_bytes(value):
    # This is the SurpacBench compact catalog measurement, excluding JSON-RPC framing.
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")


def _tool_catalog(tools):
    return [tool.model_dump(mode="json", exclude_none=True) for tool in tools]


def _core_metrics(first, second):
    serialized = _mcp_bytes(first)
    count = len(first)
    outputs = sum(isinstance(tool.get("outputSchema"), dict) for tool in first)
    same = serialized == _mcp_bytes(second)
    passed = (count == len({tool["name"] for tool in first}) == outputs == CORE_TOOL_COUNT
              and len(serialized) <= CORE_BYTE_LIMIT and same)
    return dict(status="PASS" if passed else "FAIL", tool_count=count, compact_bytes=len(serialized),
                byte_limit=CORE_BYTE_LIMIT, output_schema_count=outputs, repeat_bytes_identical=same,
                catalog_sha256=sha256(serialized).hexdigest())


def _legacy_metrics(catalog):
    from .surpac_bench import LEGACY_NAMES_SHA, LEGACY_SCHEMAS_SHA

    ordered = sorted(catalog, key=lambda tool: tool["name"])
    names = [tool["name"] for tool in ordered]
    schemas = [[tool["name"], tool["inputSchema"]] for tool in ordered]
    names_sha, schemas_sha = (sha256(_mcp_bytes(items)).hexdigest() for items in (names, schemas))
    passed = (len(names) == len(set(names)) == LEGACY_TOOL_COUNT
              and (names_sha, schemas_sha) == (LEGACY_NAMES_SHA, LEGACY_SCHEMAS_SHA))
    return dict(status="PASS" if passed else "FAIL", tool_count=len(names),
                compact_bytes=len(_mcp_bytes(catalog)), names_sha256=names_sha, schemas_sha256=schemas_sha)


async def _stdio_legacy(root: Path, work: Path):
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    params = StdioServerParameters(command=sys.executable, cwd=work,
        args=["-X", "utf8", "-B", str(root / "tools" / "agent_mcp.py"), "--profile", "legacy"])
    async with asyncio.timeout(30), stdio_client(params) as (receive, send), ClientSession(receive, send) as client:
        initialized = await client.initialize()
        report = _legacy_metrics(_tool_catalog((await client.list_tools()).tools))
    report["list_changed"] = initialized.capabilities.tools.listChanged
    if report["list_changed"] is not False:
        report["status"] = "FAIL"
    report["transport"] = "stdio"
    return report


async def _loopback_http(work: Path, core_bytes: bytes):
    import httpx
    from mcp.types import LATEST_PROTOCOL_VERSION
    import uvicorn
    from tools.agent_mcp import AgentMCP

    host = "127.0.0.1"
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.bind((host, 0))
        port = listener.getsockname()[1]
        agent = AgentMCP(work, profile="core", host=host, port=port)
        config = uvicorn.Config(agent.streamable_http_app(), host=host, port=port, log_config=None,
                                log_level="error", access_log=False, lifespan="on", ws="none")
        server = uvicorn.Server(config)
        serving = asyncio.create_task(server.serve(sockets=[listener]))
        try:
            async with asyncio.timeout(10):
                while not server.started:
                    if serving.done():
                        await serving
                        raise RuntimeError("Loopback server exited before accepting requests.")
                    await asyncio.sleep(0.01)
            origin = f"http://{host}:{port}"
            headers = {"Accept": "application/json, text/event-stream",
                       "MCP-Protocol-Version": LATEST_PROTOCOL_VERSION}
            initialize = dict(jsonrpc="2.0", id=1, method="initialize", params=dict(
                protocolVersion=LATEST_PROTOCOL_VERSION, capabilities={},
                clientInfo=dict(name="surpac-doctor", version="1")))
            list_tools = dict(jsonrpc="2.0", id=2, method="tools/list")
            async with (httpx.AsyncClient(base_url=origin, headers=headers, trust_env=False) as first,
                        httpx.AsyncClient(base_url=origin, headers=headers, trust_env=False) as second):
                initialized = await first.post("/mcp", json=initialize)
                a = await first.post("/mcp", json=list_tools)
                b = await second.post("/mcp", json=list_tools, headers={"Origin": origin})
                denied = await second.post("/mcp", json=list_tools, headers={"Origin": "https://outside.invalid"})
            list_statuses = [a.status_code, b.status_code]
            # Match full wire payloads using the same RPC id on independent clients.
            same = a.content == b.content
            matches_core = (list_statuses == [200, 200]
                            and _mcp_bytes(a.json()["result"]["tools"]) == core_bytes)
            session_header = any("mcp-session-id" in response.headers for response in (initialized, a, b))
            passed = (initialized.status_code == 200 and matches_core and same
                      and not session_header and denied.status_code == 403)
            return dict(status="PASS" if passed else "FAIL", transport="streamable-http", bind_host=host,
                        initialize_status=initialized.status_code, list_statuses=list_statuses,
                        invalid_origin_status=denied.status_code, session_header_present=session_header,
                        wire_bytes_identical=same, matches_core_catalog=matches_core)
        finally:
            server.should_exit = True
            try:
                await asyncio.wait_for(serving, timeout=5)
            except asyncio.TimeoutError:
                with suppress(asyncio.CancelledError):
                    await serving
                raise


def _formal_evidence(root: Path):
    cache = FileFingerprintCache()
    observed, missing = {}, []
    for name in _FORMAL_EVIDENCE:
        path = inside(root, name)
        if not path.is_file() or path.stat().st_size == 0:
            missing.append(name)
        else:
            _, observed[name] = cache.read(path)
    return dict(status="FAIL" if missing else "PASS", evidence="FILES_AND_DIGESTS_ONLY",
                tlc="NOT_RUN_BY_DOCTOR", sha256=observed, missing_files=missing)


async def _bench(work: Path):
    from .surpac_bench import verify_suite

    report = await verify_suite(work)
    overall, tracks = report["overall"], report["tracks"]
    expected = dict(protocol=30, engineering=60, adversarial_recovery=30)
    passed = (report["version"] == "1.0" and overall["total"] == overall["passed"] == 120
              and not overall["failed"] and {key: score["passed"] for key, score in tracks.items()} == expected)
    return dict(status="PASS" if passed else "FAIL", version=report["version"], mode=report["mode"],
                seed=report["seed"], evidence="LIVE_OFFLINE_FIXTURES", overall=overall, tracks=tracks,
                adversarial_failure_one_sided_95_upper=report["adversarial_failure_one_sided_95_upper"],
                failed_cases=[case["case_id"] for case in report["cases"] if not case["passed"]])


async def _check_async(function, *args):
    try:
        return await function(*args)
    except (ImportError, OSError, RuntimeError, ValueError, KeyError, TypeError, ExceptionGroup) as issue:
        return dict(status="FAIL", error_type=type(issue).__name__, message=str(issue))


async def _operational_checks(root: Path, include_bench: bool):
    async def core_catalog(work):
        from tools.agent_mcp import AgentMCP

        agent = AgentMCP(work, profile="core")
        return _tool_catalog(await agent.list_tools()), _tool_catalog(await agent.list_tools())

    checks = dict(formal_artifacts=_check(_formal_evidence, root))
    with TemporaryDirectory(prefix="surpac-oq-") as scratch:
        work = Path(scratch) / "矿业 OQ ° µ [测试]"
        work.mkdir()
        try:
            first, second = await core_catalog(work)
            checks["core"] = _core_metrics(first, second)
        except (ImportError, OSError, RuntimeError, ValueError, KeyError, TypeError) as issue:
            checks["core"] = dict(status="FAIL", error_type=type(issue).__name__, message=str(issue))
            checks["streamable_http"] = dict(status="SKIPPED", reason="CORE_CATALOG_UNAVAILABLE")
        else:
            checks["streamable_http"] = await _check_async(_loopback_http, work, _mcp_bytes(first))
        checks["legacy"] = await _check_async(_stdio_legacy, root, work)
        checks["surpac_bench"] = (await _check_async(_bench, work) if include_bench else
                                  dict(status="SKIPPED", reason="OMITTED_BY_REQUEST"))
    return checks


def run_oq(project_root, *, include_bench=True):
    """Run the real MCP entry points and optional deterministic fixtures without native GUI."""
    root = Path(project_root).resolve()
    return _qualification("OQ", asyncio.run(_operational_checks(root, include_bench)))


def _mdl_registration():
    return dict(adapter=MDL_PROBE, public_header=MDL_V4_MAGIC.splitlines()[1].decode("ascii"),
                identified_internal_header=INTERNAL_LAYOUT, block_record_layout="UNREGISTERED")


def _hash_string(value):
    return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value) is not None


def _validate_baseline(spec):
    if not isinstance(spec, dict) or spec.get("schema") != BASELINE_SCHEMA:
        raise ValueError("Expected a surpac-installation-baseline/v1 specification.")
    executable, forms = spec.get("executable"), spec.get("forms")
    if (not isinstance(executable, dict) or executable.get("path") != NATIVE_EXE
            or type(executable.get("bytes")) is not int or executable["bytes"] <= 0
            or not _hash_string(executable.get("sha256")) or executable.get("file_version") != "7.2.22022.0"
            or not isinstance(forms, dict) or not forms
            or any(not name or "/" in name or "\\" in name or ":" in name or not name.lower().endswith(".tcl")
                   or not _hash_string(digest) for name, digest in forms.items())
            or len({name.casefold() for name in forms}) != len(forms)
            or not _hash_string(spec.get("sysdefaults_sha256")) or not isinstance(spec.get("mdl_registration"), dict)
            or set(spec["mdl_registration"]) != set(_mdl_registration())
            or not all(isinstance(value, str) and value for value in spec["mdl_registration"].values())):
        raise ValueError("The baseline must pin the 2020 executable, Tcl form inventory, sysdefaults and MDL registration.")


def _installation_forms(root: Path, cache: FileFingerprintCache):
    directory = inside(root, FORMS_DIR)
    forms = {}
    for path in sorted(directory.iterdir()):
        if path.suffix.lower() != ".tcl":
            continue
        try:
            resolved = inside(root, f"{FORMS_DIR}/{path.name}").resolve(strict=True)
            if resolved.is_dir():
                continue
            if not resolved.is_file():
                raise OSError("Not a regular Tcl file.")
            _, forms[path.name] = cache.read(resolved)
        except (OSError, ValueError):
            forms[path.name] = None
    return forms


def diff_surpac_installation(baseline_spec, target_surpac_root):
    """Compare pinned installation evidence. A difference always requires requalification."""
    _validate_baseline(baseline_spec)
    root = Path(target_surpac_root).resolve()
    cache = FileFingerprintCache()
    evidence_gaps = []
    try:
        executable = _installation_executable(root, cache)
    except (OSError, ValueError):
        executable = None
        evidence_gaps.append(NATIVE_EXE)
    if executable is not None and executable["file_version"] is None:
        evidence_gaps.append(f"{NATIVE_EXE} version resource")
    try:
        observed_forms = _installation_forms(root, cache)
    except (OSError, ValueError):
        observed_forms = None
        evidence_gaps.append(FORMS_DIR)
    try:
        defaults_path = inside(root, SYSDEFAULTS)
        if not defaults_path.is_file():
            raise FileNotFoundError(SYSDEFAULTS)
        _, sysdefaults = cache.read(defaults_path)
    except (OSError, ValueError):
        sysdefaults = None
        evidence_gaps.append(SYSDEFAULTS)

    baseline_forms = baseline_spec["forms"]
    forms = dict(path=FORMS_DIR, baseline_count=len(baseline_forms), target_count=None,
                 added=[], removed=[], modified=[], unreadable=[])
    if observed_forms is not None:
        common = baseline_forms.keys() & observed_forms.keys()
        forms.update(target_count=len(observed_forms), added=sorted(observed_forms.keys() - baseline_forms.keys()),
                     removed=sorted(baseline_forms.keys() - observed_forms.keys()),
                     modified=sorted(name for name in common if observed_forms[name] is not None
                                     and baseline_forms[name] != observed_forms[name]),
                     unreadable=sorted(name for name, digest in observed_forms.items() if digest is None))
    expected_exe = baseline_spec["executable"]
    exe_changes = [key for key in ("bytes", "sha256", "file_version")
                   if executable is None or expected_exe[key] != executable[key]]
    config_changed = sysdefaults != baseline_spec["sysdefaults_sha256"]
    registration = _mdl_registration()
    registration_changed = registration != baseline_spec["mdl_registration"]
    recheck = []
    if exe_changes:
        recheck.extend(["RCTL_SESSION_HANDSHAKE_AND_LOOPBACK", "NATIVE_SAVE_REOPEN_AND_RECEIPTS",
                        "VERSION_BOUND_VENDOR_ERRATA"])
    if observed_forms is None or any(forms[key] for key in ("added", "removed", "modified", "unreadable")):
        recheck.append("FORM_COMPILER_TIERS_AND_COMMAND_ASSOCIATIONS")
    if config_changed:
        recheck.append("SYSDEFAULTS_COMMAND_CATALOG_AND_PARAMETER_BINDINGS")
    if exe_changes or config_changed or registration_changed:
        recheck.append("MDL_HEADER_PROBE_AND_NATIVE_CSV_READBACK")
    matched = not recheck and not evidence_gaps
    return dict(schema="surpac-installation-diff/v1", status=CERTIFIED_BASELINE if matched else DIFF_REQUIRED,
                evidence="READ_ONLY_INSTALLATION_FINGERPRINTS", target_root=str(root),
                executable=dict(baseline=expected_exe, target=executable, changed_fields=exe_changes),
                forms=forms, sysdefaults=dict(path=SYSDEFAULTS, baseline_sha256=baseline_spec["sysdefaults_sha256"],
                                             target_sha256=sysdefaults, changed=config_changed),
                mdl_layout=dict(baseline=baseline_spec["mdl_registration"], registration=registration,
                                status="REVALIDATION_REQUIRED" if exe_changes or config_changed or registration_changed
                                else "BASELINE_HEADER_ONLY", registration_changed=registration_changed),
                evidence_gaps=evidence_gaps, requalification_required=recheck)


_ALCOA = {
    "Attributable": "Link each original event to one coded participant, reviewer, analyst or system identity.",
    "Legible": "Preserve UTF-8 logs and human-readable exports with units, coordinate basis and field definitions.",
    "Contemporaneous": "Record start, stop, review and amendment timestamps in UTC at the event.",
    "Original": "Retain the earliest raw observations, native outputs and independent reopen evidence.",
    "Accurate": "Compare with independently determined reference values and document units, tolerances and deviations.",
    "Complete": "Retain failed attempts, timeouts, exclusions, corrections and missing-value reasons.",
    "Consistent": "Use versioned case IDs, an ordered audit trail and the frozen definitions for both arms.",
    "Enduring": "Keep originals, amendments and signed decisions in controlled retention with verified backups.",
    "Available": "Give authorized reviewers read access to the retained evidence through the retention period.",
    "Traceable": "Join each observation to its input, build, period, artifact SHA-256, review and decision.",
}
_PQ_STANDARDS = (
    ("JORC 2012", "CURRENT_CODE_REFERENCE", "https://www.jorc.org/library/",
     "Record material assumptions, data quality, classification evidence, relevant Table 1 criteria and Competent Person review."),
    ("JORC 2026", "PROVISIONAL_REVIEW_REFERENCE", "https://www.jorc.org/code-update/",
     "Track the Code review and identify the approved edition applicable when the trial is commissioned."),
    ("GB/T 17766-2020", "CURRENT_CLASSIFICATION_REFERENCE",
     "https://openstd.samr.gov.cn/bzgk/std/newGbInfo?hcno=3F98C03DE9AB232432B3732A491983E7",
     "Record the classification basis for resources and reserves and the modifying factors supporting any conversion."),
)
_PQ_TASKS = (
    ("PQ-01", "Drillhole QA/QC and compositing", "Retain interval, gap and support checks and compare length-weighted grades."),
    ("PQ-02", "Resource estimation and classification",
     "Retain domain and density evidence, compare grade and tonnage, and review resource and reserve classification separately."),
    ("PQ-03", "Triangulated solid and quantity report",
     "Inspect topology and unit evidence, save and reopen the native copy, and compare signed volume."),
    ("PQ-04", "Survey adjustment and deliverable",
     "Compare adjusted XYZ, uncertainty and residuals under the same fixed controls and coordinate basis."),
    ("PQ-05", "Interchange and consumption",
     "Check paired geometry identity, coordinate evidence, SHA-256 of reopened results and the consumer receipt."),
)


def _pq_protocol(project_root):
    manifest = _manifest(project_root)
    if manifest["status"] != "PASS":
        raise ValueError("Resolve missing release manifest files before binding a PQ protocol to this source tree.")
    return dict(schema="surpac-pq-protocol/v1", status=PQ_PENDING, issued_at_utc=_utc_now(),
        product_build=PRODUCT_BUILD, release_manifest_sha256=manifest["sha256"],
        trial_design=dict(
            cohorts=["novice_mining_engineer", "experienced_mining_engineer"],
            arms=["native_surpac_with_agent", "native_surpac_manual_control"],
            allocation=("Use a cohort-stratified, balanced randomized AB/BA crossover with distinct "
                        "matched case variants, the same software and inputs, and equivalent training. "
                        "An independent coordinator holds the sequence and identity key."),
            blinding=("Remove arm, participant, cohort and order indicators from comparable outcome exports. "
                      "Independent assessors and the outcome analyst remain masked until the data and analysis are locked. "
                      "Operators know their workflow. The coordinator records blinding breaks."),
            pre_registration=("Freeze cohort experience criteria, sample size justification, case input and independent "
                              "reference SHA-256 values, accuracy tolerances by unit, review rubric, missing-data rules, "
                              "and the analysis and acceptance criteria before allocation."),
            analysis=("Compare paired elapsed and active time, absolute and signed numerical deviations, and "
                      "material review findings by cohort and arm. Analyze period, order and carryover, and "
                      "include failed or incomplete runs using the preregistered rules."),
            endpoint_reporting=("Report raw units and denominators, effect estimates and intervals for both cohorts. "
                                "Retain raw run and review records with each reported number.")),
        reference_standards=[dict(name=name, applicability=status, source=url, trial_record=record)
                             for name, status, url, record in _PQ_STANDARDS],
        data_integrity=dict(framework="ALCOA++", controls=dict(_ALCOA),
            source="https://www.ema.europa.eu/bg/media/57985"),
        tasks=[dict(id=identifier, subject=subject, review=review, cohorts="both",
                    variants=[dict(id=f"{identifier}-{label}", input_sha256=None, independent_reference_sha256=None)
                              for label in ("A", "B")])
               for identifier, subject, review in _PQ_TASKS],
        records=dict(
            effort=dict.fromkeys(("run_id", "case_variant", "participant_code", "cohort", "masked_arm",
                                  "period", "start_utc", "end_utc", "elapsed_minutes", "active_minutes",
                                  "outcome", "missing_or_failure_reason", "raw_record_sha256")),
            numerical_deviation=dict.fromkeys(("run_id", "artifact_sha256", "metric", "coordinate_basis", "unit",
                                               "reference", "observed", "signed_delta", "absolute_delta", "tolerance")),
            blinded_review=dict.fromkeys(("masked_output_id", "reviewer_code", "review_at_utc",
                                          "criterion", "severity", "finding", "evidence_sha256", "disposition")),
            amendment=dict.fromkeys(("record_id", "prior_sha256", "corrected_sha256", "author_code",
                                     "amended_at_utc", "reason"))),
        sign_off=dict(
            coordinator=dict.fromkeys(("name", "role", "signature", "date_utc")),
            blinded_reviewer=dict.fromkeys(("name", "role", "signature", "date_utc")),
            competent_person=dict.fromkeys(("name", "organization", "professional_membership",
                "relevant_experience", "applicable_code_edition", "evidence_sha256", "declaration",
                "decision", "signature", "date_utc"))),
        trial_results=None)


def _pq_markdown(protocol):
    design = protocol["trial_design"]
    lines = ["# Surpac Agent performance qualification protocol", "",
             f"**{PQ_PENDING}**", "",
             f"Issued UTC {protocol['issued_at_utc']} for build `{protocol['product_build']}`.",
             f"Source manifest SHA-256 `{protocol['release_manifest_sha256']}`.", "",
             "## Trial design", "", "Cohorts: novice and experienced mining engineers.",
             "Arms: native Surpac with the Agent and native Surpac with the manual control workflow.", "",
             *(design[key] for key in ("allocation", "blinding", "pre_registration", "analysis", "endpoint_reporting")),
             "", "## Matched cases for both cohorts", "",
             "| Case pair | Task | Required review |", "| --- | --- | --- |",
             *(f"| {case['variants'][0]['id']} / {case['variants'][1]['id']} | {case['subject']} | {case['review']} |"
               for case in protocol["tasks"]), "",
             "## Reporting references", "",
             *(f"- {item['trial_record']} [{item['name']} · {item['applicability']}]({item['source']})"
               for item in protocol["reference_standards"]), "",
             "## ALCOA++ records", "",
             *(f"- **{key}** — {value}" for key, value in protocol["data_integrity"]["controls"].items()),
             "", f"[EMA data integrity principles]({protocol['data_integrity']['source']}).", "",
             "## Blank record sheets", "",
             "Use the frozen JSON field definitions to capture every run, deviation, review and amendment."]
    for name, fields in protocol["records"].items():
        lines.extend(["", f"### {name.replace('_', ' ').capitalize()}", "",
                      "| Field | Entry |", "| --- | --- |", *(f"| {field} | |" for field in fields)])
    lines.extend(["", "## Pending signatures", "",
                  "| Role | Name | Signature | Date (UTC) |", "| --- | --- | --- | --- |",
                  "| Independent coordinator | | | |", "| Blinded reviewer | | | |", "| Competent Person | | | |", "",
                  "Record the Competent Person's organization, professional membership, relevant experience, "
                  "applicable code edition, declaration, decision and evidence SHA-256 with the signature.", "",
                  "Verify both protocol files against `SHA256SUMS`. Retain a controlled copy of the seal and the "
                  "original protocol alongside later signed trial records.", ""])
    return "\n".join(lines)


def build_pq_protocol_bundle(project_root, output_dir):
    """Write a sealed, unsigned human trial protocol. Existing evidence is preserved."""
    protocol = _pq_protocol(Path(project_root).resolve())
    bodies = {
        "protocol.json": (json.dumps(protocol, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode("utf-8"),
        "protocol.md": _pq_markdown(protocol).encode("utf-8"),
    }
    fingerprints = {name: sha256(body).hexdigest() for name, body in bodies.items()}
    bodies["SHA256SUMS"] = "".join(f"{digest}  {name}\n" for name, digest in fingerprints.items()).encode("ascii")
    output = Path(output_dir).resolve()
    output.mkdir(parents=True, exist_ok=True)
    owned = []
    try:
        for name, body in bodies.items():
            path = output / name
            with path.open("xb") as stream:
                owned.append(path)
                stream.write(body)
    except OSError:
        for path in reversed(owned):
            path.unlink()
        raise
    return dict(schema="surpac-pq-bundle/v1", status=PQ_PENDING, output_dir=str(output),
                artifact_sha256=fingerprints, seal="SHA256SUMS",
                seal_sha256=sha256(bodies["SHA256SUMS"]).hexdigest())


def render_doctor_markdown(report):
    """Render the same observed evidence carried by the JSON CLI report."""
    lines = ["# Surpac Agent qualification", "", f"**{report['status']}**", ""]
    for key, section in report.items():
        if key == "output_error":
            lines.extend(["## Report output error", "", section, ""])
            continue
        if not isinstance(section, dict):
            continue
        heading = {"iq": "IQ", "oq": "OQ", "pq": "PQ", "surpac_diff": "Surpac installation diff"}[key]
        lines.extend([f"## {heading}", "", f"**{section['status']}**", ""])
        if "checks" in section:
            lines.extend(["| Check | Status |", "| --- | --- |",
                          *(f"| {name} | {result['status']} |" for name, result in section["checks"].items()), ""])
            for warning in section["warnings"]:
                lines.append(f"- `{warning['code']}` — {warning['message']}")
            lines.append("")
        lines.extend(["~~~~json", json.dumps(section, ensure_ascii=False, indent=2, allow_nan=False), "~~~~", ""])
    return "\n".join(lines)
