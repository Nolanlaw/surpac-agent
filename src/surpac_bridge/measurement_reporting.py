"""Deterministic Cartesian measurement reports with explicit unknown units.

Input digests establish which submitted coordinates were used. They do not
establish a CRS, physical unit, axis convention or geological provenance.
"""
from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path
import re


def _json_bytes(value: dict) -> bytes:
    return (json.dumps(value, ensure_ascii=False, sort_keys=True,
                       separators=(",", ":"), allow_nan=False) + "\n").encode("utf8")


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _point(value) -> list[float]:
    if not isinstance(value, (list, tuple)) or len(value) != 3:
        raise ValueError("A point requires exactly three finite Cartesian coordinates")
    if any(isinstance(item, bool) or not isinstance(item, (int, float)) for item in value):
        raise ValueError("Coordinates must be finite numbers, not text or booleans")
    try:
        result = [float(item) for item in value]
    except OverflowError as error:
        raise ValueError("Coordinates are too large to represent") from error
    if not all(math.isfinite(item) for item in result):
        raise ValueError("Coordinates must be finite")
    return result


def calculate_xyz(point_a, point_b) -> dict:
    a, b = _point(point_a), _point(point_b)
    delta = [end - start for start, end in zip(a, b)]
    distance = math.dist(a, b)
    if not all(math.isfinite(value) for value in delta) or not math.isfinite(distance):
        raise ValueError("Coordinate difference is too large to represent")
    return dict(point_a=a, point_b=b, delta_xyz=delta,
                distance_project_units=distance,
                coordinate_reference="SAME_CARTESIAN_PROJECT_UNITS_REQUIRED",
                physical_unit="NOT_PROVIDED", axis_orientation="NOT_PROVIDED",
                input_provenance="CALLER_SUPPLIED_COORDINATES_NOT_INDEPENDENTLY_VERIFIED",
                limitation="No CRS, linear unit or axis direction is inferred; inputs must share a Cartesian basis")


def format_measurement(facts: dict) -> str:
    """Render only calculated fields; accept no model-written numerical prose."""
    number = lambda value: format(value, ".17g")
    point = lambda values: "(" + ", ".join(number(value) for value in values) + ")"
    rows = ["# 三维坐标测量", "",
            "计算前提：输入点属于同一笛卡尔坐标基准；本工具未独立核验坐标来源。",
            "物理单位：未提供。", "坐标轴地理方向：未提供。", "",
            "| 项目 | 数值 |", "| --- | --- |",
            "| 点 A 的 XYZ | " + point(facts["point_a"]) + " |",
            "| 点 B 的 XYZ | " + point(facts["point_b"]) + " |"]
    for axis, value in zip("XYZ", facts["delta_xyz"]):
        rows.append("| Δ" + axis + "（B − A） | " + number(value) + " 项目坐标单位 |")
    rows += ["| 三维欧氏距离 | " + number(facts["distance_project_units"]) + " 项目坐标单位 |",
             "", "坐标分量变化：" + "，".join(
                 "Δ" + axis + ("为负" if value < 0 else "为正" if value > 0 else "为零")
                 for axis, value in zip("XYZ", facts["delta_xyz"])) + "。",
             "未进行物理单位换算，也未将坐标分量解释为地理方位。", ""]
    return "\n".join(rows)


def _inputs(facts: dict) -> dict:
    return {"point_a": facts["point_a"], "point_b": facts["point_b"],
            "coordinate_reference": facts["coordinate_reference"]}


def _paths(root: Path, report_id: str) -> tuple[Path, dict[str, Path]]:
    if not isinstance(report_id, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,79}", report_id):
        raise ValueError("Use a bounded report ID without a path")
    root = Path(root).resolve(strict=True)
    parent = root / "runs" / "measurement-reports"
    folder = parent / report_id
    if parent.resolve() != parent or folder.resolve() != folder:
        raise ValueError("Report directory is redirected; no read or write performed")
    files = {name: folder / name for name in ("measurement.json", "report.md", "receipt.json")}
    if any(value.resolve() != value or value.is_symlink() for value in files.values()):
        raise ValueError("Report file is redirected; no read or write performed")
    return folder, files


def _documents(report_id: str, facts: dict) -> tuple[dict[str, bytes], dict]:
    supplied = _inputs(facts)
    input_sha = _sha(_json_bytes(supplied))
    payload = dict(schema="surpac-measurement-data/v1", report_id=report_id,
                   input=supplied, input_sha256=input_sha, measurement=facts)
    data, markdown = _json_bytes(payload), format_measurement(facts).encode("utf8")
    relative = "runs/measurement-reports/" + report_id + "/"
    receipt = dict(schema="surpac-measurement-report/v1", report_id=report_id,
                   input_sha256=input_sha, data_sha256=_sha(data), report_sha256=_sha(markdown),
                   data_artifact=relative + "measurement.json", report_artifact=relative + "report.md",
                   receipt_artifact=relative + "receipt.json",
                   verification_scope="SUBMITTED_INPUTS_CALCULATION_AND_EXACT_REPORT_BYTES")
    return {"measurement.json": data, "report.md": markdown, "receipt.json": _json_bytes(receipt)}, receipt


def verify_measurement_report(root: Path, report_id: str, expected_input_sha256: str) -> dict:
    """Recompute expected content; never trust checksums stored beside an edit."""
    if not isinstance(expected_input_sha256, str) or not re.fullmatch(r"[a-f0-9]{64}", expected_input_sha256):
        raise ValueError("Use the exact input SHA256 returned when creating this report")
    _, files = _paths(root, report_id)
    actual = {}
    for name, file in files.items():
        if not file.is_file() or file.stat().st_size > 65536:
            raise ValueError("Report is missing, incomplete or too large; preserve it and reconcile")
        actual[name] = file.read_bytes()
        if len(actual[name]) > 65536:
            raise ValueError("Report changed or exceeded its size limit while reading")
    payload = json.loads(actual["measurement.json"])
    if not isinstance(payload, dict) or not isinstance(payload.get("input"), dict):
        raise ValueError("Invalid measurement document")
    supplied = payload["input"]
    facts = calculate_xyz(supplied.get("point_a"), supplied.get("point_b"))
    expected, receipt = _documents(report_id, facts)
    if receipt["input_sha256"] != expected_input_sha256:
        raise ValueError("Report input binding differs from the requested coordinates")
    for name in expected:
        if actual[name] != expected[name]:
            raise ValueError("Report content differs from its deterministic calculation: " + name)
    return dict(receipt, state="VERIFIED", measurement=facts,
                report_text=actual["report.md"].decode("utf8"))


def persist_measurement_report(root: Path, report_id: str, point_a, point_b) -> dict:
    facts = calculate_xyz(point_a, point_b)
    folder, files = _paths(root, report_id)
    documents, receipt = _documents(report_id, facts)
    reused = folder.exists()
    if not reused:
        try:
            folder.mkdir(parents=True, exist_ok=False)
        except FileExistsError:
            reused = True
        if not reused:
            # An interrupted write remains visible and is never overwritten.
            for name, data in documents.items():
                with files[name].open("xb") as stream:
                    stream.write(data)
    result = verify_measurement_report(root, report_id, receipt["input_sha256"])
    return dict(result, reused=reused)
