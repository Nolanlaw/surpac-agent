"""Lossless course-table intake and deterministic, source-linked checks."""
from __future__ import annotations

import csv
import hashlib
import json
import math
from collections import Counter, defaultdict
from pathlib import Path

TABLES = {
    "collar": ("开孔坐标.txt", ("hole_id", "y", "x", "z", "max_depth", "hole_path", "drill_type")),
    "survey": ("测斜数据.txt", ("hole_id", "depth", "dip", "azimuth")),
    "lithology": ("岩性数据.txt", ("hole_id", "sample_id", "from", "to", "lithology")),
    "assay": ("化验数据.txt", ("hole_id", "sample_id", "from", "to", "au_raw")),
}


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def write_json(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    temporary.replace(path)


def number(value: str) -> float:
    result = float(value)
    if not math.isfinite(result):
        raise ValueError("non-finite number")
    return result


def assay_value(raw: str) -> tuple[str, float | None]:
    """Keep censored/missing observations distinct. Never substitute a grade."""
    raw = raw.strip()
    if raw in ("", "N/A", "NA", "NULL"):
        return "missing", None
    if raw.startswith("<"):
        limit = number(raw[1:])
        if limit <= 0:
            raise ValueError("invalid detection limit")
        return "below_detection", limit
    value = number(raw)
    if value < 0:
        raise ValueError("negative assay requires a source-specific meaning")
    return "numeric", value


def load_course(root: Path) -> dict[str, list[dict]]:
    tables = {}
    for table, (filename, fields) in TABLES.items():
        source = root / filename
        lines = source.read_text(encoding="gb18030").splitlines()
        # The observed first row is a full-width-comma Chinese heading; data use ASCII commas.
        if not lines or "孔号" not in lines[0] or "，" not in lines[0]:
            raise ValueError(f"Unrecognised course header: {filename}")
        result = []
        for line_no, text in enumerate(lines[1:], 2):
            if not text.strip():
                continue
            row = [x.strip() for x in next(csv.reader([text]))]
            if len(row) != len(fields):
                raise ValueError(f"{filename}:{line_no}: expected {len(fields)} fields, got {len(row)}")
            result.append(dict(zip(fields, row), source_file=filename, source_line=line_no))
        tables[table] = result
    return tables


def validate(tables: dict[str, list[dict]]) -> dict:
    issues: list[dict] = []

    def issue(rule, severity, table, row, detail):
        issues.append({"rule_id": rule, "severity": severity, "table": table,
                       "source_file": row.get("source_file"), "source_line": row.get("source_line"),
                       "hole_id": row.get("hole_id"), "detail": detail})

    def numeric(table, row, field):
        try:
            return number(row[field])
        except (ValueError, KeyError):
            issue("INVALID_NUMBER", "error", table, row, f"{field}={row.get(field)!r}")
            return None

    collars = {}
    for row in tables["collar"]:
        hole = row["hole_id"]
        if not hole or hole in collars:
            issue("COLLAR_KEY", "error", "collar", row, "empty or duplicate hole ID")
        collars.setdefault(hole, row)
        for field in ("x", "y", "z", "max_depth"):
            value = numeric("collar", row, field)
            if field == "max_depth" and value is not None and value <= 0:
                issue("END_DEPTH", "error", "collar", row, "end depth must be positive")

    previous_station = {}
    stations = defaultdict(list)
    intervals = defaultdict(list)
    sample_ids = set()
    assay_states = Counter()
    for table in ("survey", "lithology", "assay"):
        for row in tables[table]:
            hole = row["hole_id"]
            if hole not in collars:
                issue("ORPHAN_HOLE", "error", table, row, "hole not present in collar")
            try:
                end = number(collars[hole]["max_depth"])
            except (ValueError, KeyError):
                end = None
            if table == "survey":
                depth, dip, azimuth = (numeric(table, row, f) for f in ("depth", "dip", "azimuth"))
                if depth is not None:
                    stations[hole].append(depth)
                    if depth < 0 or (end is not None and depth > end + 1e-8):
                        issue("SURVEY_DEPTH", "error", table, row, "station outside hole")
                    if hole in previous_station and depth <= previous_station[hole]:
                        issue("SURVEY_ORDER", "error", table, row, "station not strictly increasing in source order")
                    previous_station[hole] = depth
                if dip is not None and not -90 <= dip <= 90:
                    issue("DIP_RANGE", "error", table, row, "dip outside [-90, 90]")
                if azimuth is not None and not 0 <= azimuth <= 360:
                    issue("AZIMUTH_RANGE", "error", table, row, "azimuth outside [0, 360]")
            else:
                start, stop = (numeric(table, row, f) for f in ("from", "to"))
                if start is not None and stop is not None:
                    if start < 0 or stop <= start:
                        issue("INTERVAL_ORDER", "error", table, row, "requires 0 <= from < to")
                    if end is not None and stop > end + 1e-8:
                        issue("PAST_END", "error", table, row, f"to={stop} exceeds end={end}")
                    intervals[table, hole].append((start, stop, row))
                if table == "assay":
                    sample = row["sample_id"]
                    if not sample or sample in sample_ids:
                        issue("SAMPLE_ID_REVIEW", "warning", table, row,
                              "empty/repeated sample ID; establish duplicate/reassay channel before import")
                    sample_ids.add(sample)
                    try:
                        status, _ = assay_value(row["au_raw"])
                        assay_states[status] += 1
                    except ValueError:
                        issue("ASSAY_VALUE", "error", table, row, f"unrecognised value {row['au_raw']!r}")

    for hole, row in collars.items():
        values = stations[hole]
        if not values:
            issue("SURVEY_MISSING", "error", "survey", row, "no orientation observation")
        elif min(values) > 0:
            issue("SURVEY_NO_COLLAR_STATION", "warning", "survey", row,
                  "no depth=0 station; back-projection/interpolation policy requires confirmation")

    for (table, hole), values in intervals.items():
        # Inspect a sorted view; do not reorder or repair the original observations.
        covered_to = None
        for start, stop, row in sorted(values, key=lambda item: (item[0], item[1])):
            if covered_to is not None:
                if start < covered_to - 1e-8:
                    issue("INTERVAL_OVERLAP_REVIEW", "warning", table, row,
                          "overlap: isolate primary/duplicate/reassay channels; do not delete automatically")
                elif start > covered_to + 1e-8:
                    issue("INTERVAL_GAP", "warning", table, row, f"unsampled/unlogged gap {covered_to}..{start}")
            covered_to = stop if covered_to is None else max(covered_to, stop)

    errors = sum(i["severity"] == "error" for i in issues)
    return {"status": "FAIL" if errors else "STRUCTURAL_CHECKS_COMPLETED_WITH_LIMITS",
            "record_counts": {key: len(value) for key, value in tables.items()},
            "hole_count": len(collars), "errors": errors,
            "warnings": sum(i["severity"] == "warning" for i in issues),
            "issues_by_rule": dict(Counter(i["rule_id"] for i in issues)),
            "assay_value_states": dict(assay_states), "issues": issues,
            "crs": "UNKNOWN", "coordinate_and_depth_units": "NOT_CONFIRMED",
            "au_unit": "NOT_CONFIRMED", "dip_sign_convention": "NOT_CONFIRMED",
            "density": "NOT_PROVIDED", "analytical_qaqc": "NOT_EVALUABLE",
            "estimation_ready": False,
            "limits": ["No original values changed; missing/censored assays retained",
                       "Structural checks do not establish analytical QAQC or geological validity",
                       "No MDB contents, native desurvey, domains or block estimates verified"]}


def intake(project: Path) -> dict:
    root = project / "data/raw/b0-drillholes"
    tables = load_course(root)
    manifest = {"dataset_id": "b0-drillholes", "source_root": None, "local_copy_root": root.relative_to(project).as_posix(),
                "license": "unknown_course_material_private_local_use_only", "encoding": "gb18030",
                "field_mapping_evidence": "data/raw/b0-drillholes/实习3.dsc",
                "files": [{"path": str(p.relative_to(project)).replace('\\', '/'),
                           "bytes": p.stat().st_size, "sha256": sha256(p)} for p in sorted(root.iterdir()) if p.is_file()],
                "tables": {key: {"source": spec[0], "fields": list(spec[1]), "records": len(tables[key])}
                           for key, spec in TABLES.items()}}
    manifest_path = project / "data/manifests/b0-drillholes.json"
    if manifest_path.exists() and json.loads(manifest_path.read_text(encoding="utf-8")) != manifest:
        raise ValueError("Frozen manifest changed: create a new dataset version instead of replacing it")
    write_json(manifest_path, manifest)
    output = project / "data/normalized/b0-drillholes"
    output.mkdir(parents=True, exist_ok=True)
    for key, records in tables.items():
        with (output / f"{key}.csv").open("w", encoding="utf-8", newline="") as stream:
            writer = csv.DictWriter(stream, fieldnames=[*TABLES[key][1], "source_file", "source_line"])
            writer.writeheader()
            writer.writerows(records)
    checks = validate(tables)
    write_json(project / "runs/data-checks/b0-drillholes.json", checks)
    return checks
