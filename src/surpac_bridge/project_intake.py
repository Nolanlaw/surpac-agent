"""User-template drillhole intake, validation, and normalization for Surpac Companion v2.2.

Enforces immutable observation intake, strictly project-local paths, explicit
survey/unit conventions, high-confidence alias auto-mapping, and honest gatekeeping
without fabricated density or analytical QAQC claims.
"""
from __future__ import annotations

from collections import Counter, defaultdict
import csv
import datetime
import hashlib
import json
import math
import os
from pathlib import Path
import re
import sys
import uuid
from typing import Any

try:
    import openpyxl
    HAS_OPENPYXL = True
except ImportError:
    HAS_OPENPYXL = False


TABLE_NAMES = ("collar", "survey", "lithology", "assay")

REQUIRED_FIELDS = {
    "collar": ("hole_id", "x", "y", "z", "max_depth"),
    "survey": ("hole_id", "depth", "dip", "azimuth"),
    "lithology": ("hole_id", "from", "to", "lithology"),
    "assay": ("hole_id", "sample_id", "from", "to"),
}

OPTIONAL_FIELDS = {
    "collar": ("hole_path", "drill_type"),
    "survey": (),
    "lithology": ("sample_id",),
    "assay": ("au_raw", "au", "cu", "zn", "pb", "grade"),
}

# Validated high-confidence Chinese and English column aliases
HIGH_CONFIDENCE_ALIASES: dict[str, dict[str, list[str]]] = {
    "collar": {
        "hole_id": ["孔号", "钻孔号", "钻孔编号", "孔名", "hole_id", "holeid", "hole", "bmid", "drillhole"],
        "x": ["x", "x坐标", "东坐标", "经距", "easting", "east", "x_coord"],
        "y": ["y", "y坐标", "北坐标", "纬距", "northing", "north", "y_coord"],
        "z": ["z", "z坐标", "高程", "孔口高程", "标高", "elevation", "elev", "rl", "z_coord"],
        "max_depth": ["孔深", "总孔深", "终孔深度", "终孔深", "孔长", "max_depth", "depth", "total_depth", "length", "eoh"],
        "hole_path": ["孔轨迹", "设计轨迹", "hole_path", "path"],
        "drill_type": ["钻孔类型", "钻探类型", "drill_type", "type"],
    },
    "survey": {
        "hole_id": ["孔号", "钻孔号", "钻孔编号", "hole_id", "holeid", "hole"],
        "depth": ["深度", "测点深度", "测深", "depth", "station", "distance"],
        "dip": ["倾角", "井斜角", "dip", "inclination"],
        "azimuth": ["方位角", "方位", "磁方位", "真方位", "azimuth", "azi", "bearing"],
    },
    "lithology": {
        "hole_id": ["孔号", "钻孔号", "钻孔编号", "hole_id", "holeid", "hole"],
        "sample_id": ["样号", "样品编号", "岩心编号", "sample_id", "sample"],
        "from": ["从", "起始深度", "自", "深度自", "从(m)", "from", "start", "depth_from"],
        "to": ["至", "终止深度", "到", "深度至", "至(m)", "to", "end", "depth_to"],
        "lithology": ["岩性", "岩性代码", "岩石名称", "分层岩性", "地层", "lithology", "rock", "lith", "code"],
    },
    "assay": {
        "hole_id": ["孔号", "钻孔号", "钻孔编号", "hole_id", "holeid", "hole"],
        "sample_id": ["样号", "样品编号", "化验样号", "分析样号", "sample_id", "sample", "sampleid"],
        "from": ["从", "起始深度", "自", "深度自", "从(m)", "from", "start", "depth_from"],
        "to": ["至", "终止深度", "到", "深度至", "至(m)", "to", "end", "depth_to"],
        "au_raw": ["品位", "化验品位", "au_raw", "au", "gold", "金", "grade"],
        "cu": ["cu", "copper", "铜"],
        "zn": ["zn", "zinc", "锌"],
        "pb": ["pb", "lead", "铅"],
    },
}

VALID_DIP_CONVENTIONS = {"SURPAC_STANDARD", "POSITIVE_DOWN"}
VALID_AZIMUTH_CONVENTIONS = {"AZIMUTH_0_360_CW", "AZIMUTH_NORTH_0", "NORTH_0_360"}
VALID_DISTANCE_UNITS = {"m", "meter", "meters", "ft", "feet"}

RULE_CN_MESSAGES: dict[str, str] = {
    "COLLAR_KEY": "孔号为空或重复",
    "INVALID_NUMBER": "数值字段无效或缺失",
    "END_DEPTH": "终孔深度必须大于0",
    "ORPHAN_HOLE": "孔号在开孔表(collar)中不存在",
    "SURVEY_DEPTH": "测点深度小于0或超过终孔深",
    "SURVEY_ORDER": "测点深度未严格单调递增",
    "DIP_RANGE": "倾角超出有效范围[-90, 90]",
    "AZIMUTH_RANGE": "方位角超出有效范围[0, 360]",
    "INTERVAL_ORDER": "分层或化验深度区间倒置(要求 0 <= from < to)",
    "PAST_END": "区间终止深度超过终孔深",
    "SAMPLE_ID_REVIEW": "样品编号为空或重复",
    "ASSAY_VALUE": "化验品位数值或修饰符无法识别",
    "SURVEY_MISSING": "开孔缺少测斜数据",
    "SURVEY_NO_COLLAR_STATION": "开孔缺少深度0处的孔口测斜点",
    "INTERVAL_OVERLAP_REVIEW": "分层或化验区间存在重叠",
    "INTERVAL_GAP": "分层或化验区间存在未取样/未分层空隙",
    "CONVENTION_NOT_DECLARED": "未明确声明测斜倾角约定",
    "UNKNOWN_DIP_CONVENTION": "当前未支持的测斜倾角约定(检查支持 SURPAC_STANDARD, POSITIVE_DOWN)",
    "UNKNOWN_AZIMUTH_CONVENTION": "当前未支持的测斜方位角约定(仅检查明确的0至360度数值方位角)",
    "NATIVE_CONVENTION_CONVERSION_REQUIRED": "资料可继续质检；进入已验证原生路线前需要明确并核验单位或测斜约定的转换",
    "UNKNOWN_DISTANCE_UNITS": "未知的长度单位约定(仅支持 m, meter, meters, ft, feet)",
    "UNKNOWN_CRS": "未声明或未知的坐标参考系(CRS)",
    "MISSING_REQUIRED_COLUMN": "缺少必需的数据列",
    "AMBIGUOUS_COLUMN_MAPPING": "存在多列竞争同一目标字段的歧义映射",
    "FORMULA_CACHED_MISSING": "单元格包含公式但缺少有效缓存计算值",
    "NUMERIC_ID_LEADING_ZERO_RISK": "数值格式标识符可能导致前导零丢失",
    "SOURCE_DRIFT_REFUSED": "源数据文件内容已发生变动(哈希不一致)，拒绝执行归一化",
    "RUN_ID_EXISTS": "运行ID已存在，归一化要求全新run_id以防止覆盖",
}

RUN_ID_PATTERN = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_-]{0,79}$")


def validate_run_id(run_id: str | None) -> str:
    """Validate run ID pattern and guarantee project path validation."""
    if run_id is None:
        return f"intake-{datetime.datetime.now(datetime.timezone.utc).strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:8]}"
    cleaned = str(run_id).strip()
    if not RUN_ID_PATTERN.match(cleaned):
        raise ValueError(
            f"Invalid run_id {run_id!r}: must match ^[a-zA-Z0-9][a-zA-Z0-9_-]{{0,79}}$ (project path validation)"
        )
    return cleaned


def sha256_file(path: Path) -> str:
    """Compute hex SHA-256 digest of file bytes."""
    return hashlib.sha256(path.read_bytes()).hexdigest()


def resolve_safe_path(project_root: Path, raw_path: str | Path, must_exist: bool = True) -> Path:
    """Resolve and validate path strictly within project root (project path validation).

    Rejects traversal outside project, symlink escapes, and prohibited segments (.git, .codex, .env).
    """
    path_obj = Path(raw_path)
    for part in path_obj.parts:
        low = part.lower()
        if low in (".git", ".codex", ".env") or low.startswith(".env"):
            raise ValueError(f"Prohibited path segment in {raw_path}: {part} (project path validation)")

    resolved_root = project_root.resolve()
    if path_obj.is_absolute():
        resolved = path_obj.resolve()
    else:
        resolved = (project_root / path_obj).resolve()

    try:
        rel = resolved.relative_to(resolved_root)
    except ValueError as err:
        raise ValueError(f"Project path validation error (path traversal detected): {raw_path} escapes project directory") from err

    for part in rel.parts:
        low = part.lower()
        if low in (".git", ".codex", ".env") or low.startswith(".env"):
            raise ValueError(f"Prohibited path segment in resolved path: {part} (project path validation)")

    if must_exist and not resolved.exists():
        raise FileNotFoundError(f"File not found within project: {raw_path}")

    return resolved


def number(value: Any) -> float:
    """Parse float and guarantee it is finite."""
    try:
        res = float(value)
    except (TypeError, ValueError) as error:
        raise ValueError(f"Invalid number: {value!r}") from error
    if not math.isfinite(res):
        raise ValueError(f"Non-finite number: {value}")
    return res


def assay_value(raw: Any) -> tuple[str, float | None]:
    """Parse geochemical assay grade while strictly separating missing, censored, and numeric states."""
    if raw is None:
        return "missing", None
    if isinstance(raw, (int, float)):
        val = float(raw)
        if not math.isfinite(val):
            raise ValueError(f"Non-finite numeric assay: {raw}")
        if val < 0:
            raise ValueError("Negative assay requires a source-specific meaning; negative observation not permitted")
        return "numeric", val

    text = str(raw).strip()
    if text in ("", "N/A", "NA", "NULL", "null", "None"):
        return "missing", None
    if text.startswith("<"):
        limit = number(text[1:].strip())
        if limit <= 0:
            raise ValueError("Invalid detection limit: must be positive")
        return "below_detection", limit
    if text.startswith(">"):
        limit = number(text[1:].strip())
        if limit <= 0:
            raise ValueError("Invalid upper detection limit: must be positive")
        return "above_detection", limit

    val = number(text)
    if val < 0:
        raise ValueError("Negative assay requires a source-specific meaning; negative observation not permitted")
    return "numeric", val


def load_csv_table(path: Path) -> tuple[list[dict[str, Any]], list[str], str]:
    """Load a CSV file, attempting standard encodings and preserving raw text."""
    encodings_to_try = ("utf-8-sig", "utf-8", "gb18030", "gbk")
    raw_bytes = path.read_bytes()
    lines = None
    used_encoding = "utf-8"
    for enc in encodings_to_try:
        try:
            text = raw_bytes.decode(enc)
            lines = text.splitlines()
            used_encoding = enc
            break
        except UnicodeDecodeError:
            continue

    if lines is None:
        raise ValueError(f"Unable to decode CSV file {path.name} with standard encodings")

    # Filter blank lines
    non_blank = [l for l in lines if l.strip()]
    if not non_blank:
        return [], [], used_encoding

    first_line = non_blank[0]
    # Detect delimiter: comma, full-width comma, tab, semicolon
    if "，" in first_line and "," not in first_line:
        delimiter = "，"
    elif "\t" in first_line:
        delimiter = "\t"
    elif ";" in first_line:
        delimiter = ";"
    else:
        delimiter = ","

    reader = csv.reader(non_blank, delimiter=delimiter)
    headers = [col.strip().strip("\ufeff") for col in next(reader)]

    records: list[dict[str, Any]] = []
    for line_idx, row in enumerate(reader, start=2):
        row_dict = {}
        for col_idx, col_name in enumerate(headers):
            val = row[col_idx].strip() if col_idx < len(row) else ""
            row_dict[col_name] = val
        row_dict["_source_line"] = line_idx
        records.append(row_dict)

    return records, headers, used_encoding


def load_xlsx_table(
    path: Path, sheet_name: str | None = None
) -> tuple[list[dict[str, Any]], list[str], list[dict]]:
    """Load a spreadsheet table using openpyxl, checking formulas and numeric ID flags."""
    if not HAS_OPENPYXL:
        raise RuntimeError("openpyxl is required to read XLSX templates but is not installed")

    excel_formula_errors = {"#VALUE!", "#REF!", "#DIV/0!", "#N/A", "#NAME?", "#NUM!", "#NULL!"}
    all_id_aliases: set[str] = set()
    for tbl_dict in HIGH_CONFIDENCE_ALIASES.values():
        for id_field in ("hole_id", "sample_id"):
            all_id_aliases.add(id_field)
            for alias in tbl_dict.get(id_field, []):
                all_id_aliases.add(alias.lower())

    # Load formula view and cached-value view
    wb_formula = openpyxl.load_workbook(path, data_only=False, read_only=False)
    wb_values = openpyxl.load_workbook(path, data_only=True, read_only=False)

    if sheet_name:
        target_name = None
        for name in wb_formula.sheetnames:
            if name.lower() == sheet_name.lower():
                target_name = name
                break
        if not target_name:
            raise ValueError(f"Sheet {sheet_name!r} not found in {path.name}")
    else:
        target_name = wb_formula.active.title

    ws_formula = wb_formula[target_name]
    ws_values = wb_values[target_name]

    rows_formula = list(ws_formula.iter_rows())
    rows_values = list(ws_values.iter_rows())

    if not rows_formula:
        return [], [], []

    header_row = rows_formula[0]
    headers = [str(c.value).strip() if c.value is not None else f"col_{idx}" for idx, c in enumerate(header_row)]

    issues: list[dict] = []
    records: list[dict[str, Any]] = []

    for row_idx in range(1, len(rows_formula)):
        r_form = rows_formula[row_idx]
        r_vals = rows_values[row_idx]
        row_dict: dict[str, Any] = {}
        has_any_data = False

        for col_idx, col_name in enumerate(headers):
            c_form = r_form[col_idx] if col_idx < len(r_form) else None
            c_val = r_vals[col_idx] if col_idx < len(r_vals) else None

            raw_formula_val = c_form.value if c_form else None
            cached_val = c_val.value if c_val else None

            # Check formula status
            if isinstance(raw_formula_val, str) and raw_formula_val.startswith("="):
                is_missing_cache = cached_val is None or (
                    isinstance(cached_val, str) and (cached_val.startswith("=") or cached_val.upper() in excel_formula_errors)
                )
                if is_missing_cache:
                    issues.append({
                        "rule_id": "FORMULA_CACHED_MISSING",
                        "severity": "error",
                        "table": sheet_name or target_name,
                        "source_line": row_idx + 1,
                        "field": col_name,
                        "detail": f"Cell contains formula {raw_formula_val!r} without cached value. Missing formula result cannot be treated as observation.",
                        "detail_cn": f"单元格包含公式 {raw_formula_val!r} 但缺少有效计算缓存值({cached_val!r})，不能当作观测数据",
                    })
                    final_val = None
                else:
                    final_val = cached_val
            else:
                final_val = raw_formula_val

            if final_val is not None:
                has_any_data = True

            # Check numeric hole_id or sample_id risk (leading zero loss)
            norm_col = col_name.strip().lower()
            is_id_col = norm_col in all_id_aliases
            if is_id_col and isinstance(final_val, (int, float)):
                issues.append({
                    "rule_id": "NUMERIC_ID_LEADING_ZERO_RISK",
                    "severity": "warning",
                    "table": sheet_name or target_name,
                    "source_line": row_idx + 1,
                    "field": col_name,
                    "detail": f"Numeric identifier {final_val!r} in spreadsheet; Excel numeric format loses leading zeros (e.g. '0001' vs 1). Format ID columns as Text.",
                    "detail_cn": f"电子表格中标识符为数值 {final_val!r}；Excel数值格式会导致前导零丢失(如'0001'变成1)。建议将ID列设为文本格式",
                })
                # Convert int float like 1.0 to "1"
                if isinstance(final_val, float) and final_val.is_integer():
                    final_val = str(int(final_val))
                else:
                    final_val = str(final_val)
            elif isinstance(final_val, str):
                final_val = final_val.strip()

            row_dict[col_name] = final_val

        if has_any_data:
            row_dict["_source_line"] = row_idx + 1
            records.append(row_dict)

    wb_formula.close()
    wb_values.close()
    return records, headers, issues


def auto_map_columns(
    raw_headers: list[str],
    table: str,
    explicit_mapping: dict[str, str] | None = None,
) -> tuple[dict[str, str], list[str], list[dict]]:
    """Map source column headers to standard schema fields with high confidence.

    Leaves ambiguous collisions unresolved rather than guessing.
    """
    mapping: dict[str, str] = {}
    unmapped: list[str] = []
    ambiguous: list[dict] = []

    explicit = explicit_mapping or {}
    table_aliases = HIGH_CONFIDENCE_ALIASES.get(table, {})

    # Track target fields to source headers
    target_to_sources: dict[str, list[str]] = defaultdict(list)

    for header in raw_headers:
        norm_header = header.strip()
        low_header = norm_header.lower()

        # Explicit mapping takes precedence
        if norm_header in explicit:
            target = explicit[norm_header]
            target_to_sources[target].append(norm_header)
            continue

        # Match aliases
        matched_target = None
        for field, aliases in table_aliases.items():
            if low_header == field.lower() or low_header in [a.lower() for a in aliases]:
                matched_target = field
                break

        if matched_target:
            target_to_sources[matched_target].append(norm_header)
        else:
            unmapped.append(norm_header)

    # Resolve single matches vs ambiguous collisions
    for target, sources in target_to_sources.items():
        if len(sources) == 1:
            mapping[sources[0]] = target
        else:
            ambiguous.append({
                "target_field": target,
                "candidate_headers": sources,
                "detail": f"Multiple columns map to target field {target!r}: {sources}. Explicit mapping required."
            })
            for src in sources:
                unmapped.append(src)

    return mapping, unmapped, ambiguous


def save_mapping_config(
    project_root: Path, config: dict, config_rel_path: str = "config/intake_config.json"
) -> Path:
    """Persist intake mapping and convention configuration within the project."""
    target_path = resolve_safe_path(project_root, config_rel_path, must_exist=False)
    target_path.parent.mkdir(parents=True, exist_ok=True)
    content = json.dumps(config, ensure_ascii=False, indent=2) + "\n"
    target_path.write_text(content, encoding="utf-8")
    return target_path


def load_mapping_config(
    project_root: Path, config_rel_path: str = "config/intake_config.json"
) -> dict:
    """Load persisted intake mapping and convention configuration."""
    target_path = resolve_safe_path(project_root, config_rel_path, must_exist=True)
    return json.loads(target_path.read_text(encoding="utf-8"))


def validate_intake_data(
    mapped_tables: dict[str, list[dict]],
    conventions: dict | None = None,
    source_files: dict[str, dict] | None = None,
) -> dict:
    """Execute deterministic structural and convention validation across drillhole tables."""
    issues: list[dict] = []
    conventions = conventions or {}

    def add_issue(rule_id: str, severity: str, table: str, row: dict | None, detail: str, field: str | None = None):
        src_line = row.get("_source_line") if row else None
        hole_id = row.get("hole_id") if row else None
        cn_label = RULE_CN_MESSAGES.get(rule_id)
        detail_cn = f"{cn_label} ({detail})" if cn_label else detail
        issues.append({
            "rule_id": rule_id,
            "severity": severity,
            "table": table,
            "source_line": src_line,
            "hole_id": hole_id,
            "field": field,
            "detail": detail,
            "detail_cn": detail_cn,
        })

    def parse_numeric(table: str, row: dict, field: str) -> float | None:
        val = row.get(field)
        if val is None or str(val).strip() == "":
            add_issue("INVALID_NUMBER", "error", table, row, f"Missing required numeric field {field!r}", field=field)
            return None
        try:
            return number(val)
        except ValueError:
            add_issue("INVALID_NUMBER", "error", table, row, f"Invalid numeric value for {field!r}: {val!r}", field=field)
            return None

    # 1. Collar Table Validation
    collars: dict[str, dict] = {}
    collar_rows = mapped_tables.get("collar", [])
    for row in collar_rows:
        hole = row.get("hole_id")
        if hole is None or str(hole).strip() == "":
            add_issue("COLLAR_KEY", "error", "collar", row, "Empty drillhole identifier", field="hole_id")
            continue
        hole_str = str(hole).strip()
        if hole_str in collars:
            add_issue("COLLAR_KEY", "error", "collar", row, f"Duplicate collar hole ID: {hole_str!r}", field="hole_id")
        else:
            collars[hole_str] = row

        for coord_field in ("x", "y", "z"):
            parse_numeric("collar", row, coord_field)

        max_d = parse_numeric("collar", row, "max_depth")
        if max_d is not None and max_d <= 0:
            add_issue("END_DEPTH", "error", "collar", row, f"max_depth must be strictly positive (> 0), got {max_d}", field="max_depth")

    # 2. Survey, Lithology, Assay Validation
    stations = defaultdict(list)
    previous_station: dict[str, float] = {}
    intervals = defaultdict(list)
    sample_ids = set()
    assay_states = Counter()

    for table in ("survey", "lithology", "assay"):
        for row in mapped_tables.get(table, []):
            hole = row.get("hole_id")
            hole_str = str(hole).strip() if hole is not None else ""
            if not hole_str or hole_str not in collars:
                add_issue("ORPHAN_HOLE", "error", table, row, f"Drillhole {hole_str!r} not present in collar table", field="hole_id")

            collar_max = None
            if hole_str in collars:
                try:
                    collar_max = number(collars[hole_str]["max_depth"])
                except (KeyError, ValueError):
                    pass

            if table == "survey":
                depth = parse_numeric(table, row, "depth")
                dip = parse_numeric(table, row, "dip")
                azimuth = parse_numeric(table, row, "azimuth")

                if depth is not None:
                    stations[hole_str].append(depth)
                    if depth < 0:
                        add_issue("SURVEY_DEPTH", "error", table, row, f"Station depth must be >= 0, got {depth}", field="depth")
                    elif collar_max is not None and depth > collar_max + 1e-6:
                        add_issue("SURVEY_DEPTH", "error", table, row, f"Station depth {depth} exceeds collar max_depth {collar_max}", field="depth")

                    if hole_str in previous_station and depth <= previous_station[hole_str]:
                        add_issue("SURVEY_ORDER", "error", table, row, f"Station depth {depth} is not strictly increasing (previous {previous_station[hole_str]})", field="depth")
                    previous_station[hole_str] = depth

                if dip is not None and not (-90.0 <= dip <= 90.0):
                    add_issue("DIP_RANGE", "error", table, row, f"Dip angle {dip} outside valid range [-90, 90]", field="dip")

                if azimuth is not None and not (0.0 <= azimuth <= 360.0):
                    add_issue("AZIMUTH_RANGE", "error", table, row, f"Azimuth angle {azimuth} outside valid range [0, 360]", field="azimuth")

            else:
                start = parse_numeric(table, row, "from")
                stop = parse_numeric(table, row, "to")

                if start is not None and stop is not None:
                    if start < 0 or stop <= start:
                        add_issue("INTERVAL_ORDER", "error", table, row, f"Requires 0 <= from < to; got from={start}, to={stop}")
                    if collar_max is not None and stop > collar_max + 1e-6:
                        add_issue("PAST_END", "error", table, row, f"Interval end to={stop} exceeds collar max_depth {collar_max}")
                    intervals[table, hole_str].append((start, stop, row))

                if table == "assay":
                    sample = row.get("sample_id")
                    sample_str = str(sample).strip() if sample is not None else ""
                    if not sample_str:
                        add_issue("SAMPLE_ID_REVIEW", "warning", table, row, "Empty sample ID in assay table", field="sample_id")
                    elif sample_str in sample_ids:
                        add_issue("SAMPLE_ID_REVIEW", "warning", table, row, f"Repeated sample ID: {sample_str!r}; establish duplicate/reassay channel", field="sample_id")
                    if sample_str:
                        sample_ids.add(sample_str)

                    # Preserve measured zero; check each supplied analyte rather than
                    # choosing one by truthiness or silently ignoring base metals.
                    # Raw units and qualifiers are retained, never converted here.
                    grade_fields = [field for field in OPTIONAL_FIELDS["assay"] if field in row]
                    for field in grade_fields or ["au_raw"]:
                        grade_val = row.get(field)
                        try:
                            status, _ = assay_value(grade_val)
                            assay_states[status] += 1
                        except ValueError as err:
                            add_issue("ASSAY_VALUE", "error", table, row,
                                      f"Unrecognised assay value {grade_val!r}: {err}", field=field)

    # Check missing survey stations for collars
    for hole_id, collar_row in collars.items():
        hole_stations = stations.get(hole_id, [])
        if not hole_stations:
            add_issue("SURVEY_MISSING", "error", "survey", collar_row, f"Collar {hole_id!r} has no survey observations")
        elif min(hole_stations) > 0.0:
            add_issue("SURVEY_NO_COLLAR_STATION", "warning", "survey", collar_row, f"Collar {hole_id!r} has no survey station at depth=0.0")

    # Check interval overlaps and gaps
    for (table, hole_id), values in intervals.items():
        covered_to = None
        for start, stop, row in sorted(values, key=lambda x: (x[0], x[1])):
            if covered_to is not None:
                if start < covered_to - 1e-6:
                    add_issue("INTERVAL_OVERLAP_REVIEW", "warning", table, row, f"Interval overlap in hole {hole_id!r}: start={start} < prior end={covered_to}")
                elif start > covered_to + 1e-6:
                    add_issue("INTERVAL_GAP", "warning", table, row, f"Unsampled/unlogged gap in hole {hole_id!r}: {covered_to}..{start}")
            covered_to = stop if covered_to is None else max(covered_to, stop)

    # Convention verification
    dip_conv = conventions.get("dip_convention")
    if not dip_conv or dip_conv in ("UNKNOWN", "NOT_CONFIRMED"):
        add_issue("CONVENTION_NOT_DECLARED", "warning", "survey", None, "Survey dip sign convention not explicitly confirmed (e.g. SURPAC_STANDARD, POSITIVE_DOWN)")
        dip_confirmed = False
    elif dip_conv not in VALID_DIP_CONVENTIONS:
        add_issue("UNKNOWN_DIP_CONVENTION", "error", "survey", None, f"Unknown survey dip convention {dip_conv!r}. Must be one of: {sorted(VALID_DIP_CONVENTIONS)}")
        dip_confirmed = False
    else:
        dip_confirmed = True

    azimuth_conv = conventions.get("azimuth_convention")
    azimuth_confirmed = False
    if not azimuth_conv or azimuth_conv in ("UNKNOWN", "NOT_CONFIRMED"):
        azimuth_confirmed = False
    elif azimuth_conv not in VALID_AZIMUTH_CONVENTIONS:
        add_issue("UNKNOWN_AZIMUTH_CONVENTION", "error", "survey", None, f"Unknown survey azimuth convention {azimuth_conv!r}. Must be one of: {sorted(VALID_AZIMUTH_CONVENTIONS)}")
        azimuth_confirmed = False
    else:
        azimuth_confirmed = True

    crs_decl = conventions.get("crs", "UNKNOWN")
    units_decl = conventions.get("units", "UNKNOWN")

    units_confirmed = False
    if not units_decl or units_decl in ("UNKNOWN", "NOT_CONFIRMED"):
        units_confirmed = False
    elif isinstance(units_decl, dict):
        dist_unit = units_decl.get("coordinates") or units_decl.get("distance") or units_decl.get("depth")
        if dist_unit and str(dist_unit).lower() in VALID_DISTANCE_UNITS:
            units_confirmed = True
        else:
            add_issue("UNKNOWN_DISTANCE_UNITS", "error", "collar", None, f"Unknown distance units in dictionary {units_decl!r}. Must be one of: {sorted(VALID_DISTANCE_UNITS)}")
            units_confirmed = False
    elif isinstance(units_decl, str):
        if units_decl.lower() in VALID_DISTANCE_UNITS:
            units_confirmed = True
        else:
            add_issue("UNKNOWN_DISTANCE_UNITS", "error", "collar", None, f"Unknown distance units {units_decl!r}. Must be one of: {sorted(VALID_DISTANCE_UNITS)}")
            units_confirmed = False
    else:
        units_confirmed = False

    crs_confirmed = False
    if not crs_decl or crs_decl in ("UNKNOWN", "NOT_CONFIRMED"):
        crs_confirmed = False
    else:
        crs_confirmed = True

    for table in TABLE_NAMES:
        if not mapped_tables.get(table):
            add_issue("EMPTY_REQUIRED_TABLE", "error", table, None, f"Required table {table} has no usable records")
    # Inspection preserves raw values; it does not perform sign or feet/metre
    # conversion. Do not let a recognised declaration imply native readiness.
    metre_units = {"m", "meter", "meters"}
    if isinstance(units_decl, dict):
        coordinate_unit = units_decl.get("coordinates") or units_decl.get("distance")
        depth_unit = units_decl.get("depth") or units_decl.get("distance") or coordinate_unit
        native_units = (str(coordinate_unit).lower() in metre_units
                        and str(depth_unit).lower() in metre_units)
    else:
        native_units = isinstance(units_decl, str) and units_decl.lower() in metre_units
    native_conventions = (dip_conv == "SURPAC_STANDARD"
                          and azimuth_conv == "AZIMUTH_0_360_CW" and native_units)
    if (dip_confirmed and azimuth_confirmed and units_confirmed and crs_confirmed
            and not native_conventions):
        add_issue("NATIVE_CONVENTION_CONVERSION_REQUIRED", "warning", "survey", None,
                  "The verified native path requires SURPAC_STANDARD, AZIMUTH_0_360_CW and metres; raw values were not converted")
    errors_count = sum(1 for i in issues if i["severity"] == "error")
    warnings_count = sum(1 for i in issues if i["severity"] == "warning")

    # Gates
    can_qc = True
    can_native = (errors_count == 0) and dip_confirmed and azimuth_confirmed and units_confirmed and crs_confirmed and native_conventions
    can_model = can_native

    status = "FAIL" if errors_count > 0 else "PASS" if warnings_count == 0 else "STRUCTURAL_CHECKS_COMPLETED_WITH_LIMITS"

    return {
        "status": status,
        "errors": errors_count,
        "warnings": warnings_count,
        "hole_count": len(collars),
        "record_counts": {tbl: len(mapped_tables.get(tbl, [])) for tbl in TABLE_NAMES},
        "issues_by_rule": dict(Counter(i["rule_id"] for i in issues)),
        "assay_value_states": dict(assay_states),
        "issues": issues,
        "conventions": {
            "dip_convention": dip_conv or "UNKNOWN",
            "azimuth_convention": azimuth_conv or "UNKNOWN",
            "crs": crs_decl,
            "units": units_decl,
        },
        "can_proceed_to_qc": can_qc,
        "can_proceed_to_native": can_native,
        "can_proceed_to_modeling": can_model,
        "density": "NOT_PROVIDED",
        "analytical_qaqc": "NOT_EVALUABLE",
        "limits": [
            "No original values altered; missing, censored, and qualified observations retained",
            "Structural checks do not establish analytical QAQC or geological validity",
            "No fabricated density or QAQC; unknown CRS and units block block modeling",
            "Unconfirmed survey dip convention blocks Surpac native database creation",
        ],
    }


def inspect_intake(
    project_root: Path,
    paths: dict[str, str] | None = None,
    mapping: dict | None = None,
    conventions: dict | None = None,
    normalize: bool = False,
    run_id: str | None = None,
    folder: str | None = None,
    workbook: str | None = None,
    expected_source_hashes: dict[str, str] | None = None,
) -> dict:
    """Inspect user drillhole database intake package.

    Validates files, previews headers and rows, reports source-linked errors, and
    optionally outputs normalized copies into runs/intake/<run_id>/normalized/.
    """
    project_root = Path(project_root).resolve()
    run_id = validate_run_id(run_id)
    run_dir = resolve_safe_path(project_root, f"runs/intake/{run_id}", must_exist=False)
    if run_dir.exists():
        raise ValueError(f"RUN_ID_EXISTS: runs/intake/{run_id} already exists. Use a fresh run_id.")

    source_files_meta: dict[str, dict] = {}
    raw_tables: dict[str, list[dict]] = {}
    table_headers: dict[str, list[str]] = {}
    table_encodings: dict[str, str] = {}
    all_load_issues: list[dict] = []

    # Resolve input sources: paths, folder, or workbook
    if paths is None:
        if workbook is not None:
            paths = {tbl: workbook for tbl in TABLE_NAMES}
        elif folder is not None:
            paths = find_intake_inputs_in_folder(project_root, folder)
            if not paths:
                raise ValueError(f"No valid drillhole table files found in folder {folder!r}")
        else:
            raise ValueError("Must provide either 'paths', 'folder', or 'workbook' for intake inspection")

    # 1. Resolve and load files
    for table_name in TABLE_NAMES:
        if table_name not in paths:
            continue
        raw_path_str = paths[table_name]
        safe_path = resolve_safe_path(project_root, raw_path_str, must_exist=True)
        sha256 = sha256_file(safe_path)
        ext = safe_path.suffix.lower()

        # Source drift check if expected hashes were supplied
        if expected_source_hashes and table_name in expected_source_hashes:
            exp_hash = expected_source_hashes[table_name]
            if sha256 != exp_hash:
                all_load_issues.append({
                    "rule_id": "SOURCE_DRIFT_REFUSED",
                    "severity": "error",
                    "table": table_name,
                    "source_line": None,
                    "hole_id": None,
                    "field": None,
                    "detail": f"SOURCE_DRIFT_REFUSED: Source file for {table_name} has drifted (expected {exp_hash}, got {sha256}). Re-inspect before normalizing.",
                    "detail_cn": f"源数据文件 {table_name} 已发生变动(预期哈希 {exp_hash[:8]}...，当前 {sha256[:8]}...)，拒绝执行归一化",
                })

        source_files_meta[table_name] = {
            "path": str(safe_path.relative_to(project_root)).replace("\\", "/"),
            "bytes": safe_path.stat().st_size,
            "sha256": sha256,
            "format": ext.lstrip("."),
        }

        if ext == ".xlsx":
            records, headers, xlsx_issues = load_xlsx_table(safe_path, sheet_name=table_name)
            all_load_issues.extend(xlsx_issues)
            used_enc = "openpyxl"
        else:
            records, headers, used_enc = load_csv_table(safe_path)

        raw_tables[table_name] = records
        table_headers[table_name] = headers
        table_encodings[table_name] = used_enc

    # 2. Apply auto-mapping & explicit mapping
    table_mappings: dict[str, dict] = {}
    table_ambiguous: dict[str, list] = {}
    mapped_tables: dict[str, list[dict]] = {}
    previews: dict[str, dict] = {}

    for table_name, records in raw_tables.items():
        headers = table_headers.get(table_name, [])
        exp_map = (mapping or {}).get(table_name, {})
        col_map, unmapped, ambiguous = auto_map_columns(headers, table=table_name, explicit_mapping=exp_map)
        table_mappings[table_name] = col_map
        table_ambiguous[table_name] = ambiguous

        # Flag ambiguous column mappings as errors
        for amb in ambiguous:
            all_load_issues.append({
                "rule_id": "AMBIGUOUS_COLUMN_MAPPING",
                "severity": "error",
                "table": table_name,
                "source_line": None,
                "hole_id": None,
                "field": amb.get("target_field"),
                "detail": amb.get("detail", f"Ambiguous column mapping for {amb.get('target_field')}"),
                "detail_cn": f"目标字段 {amb.get('target_field')!r} 存在多列冲突候选: {amb.get('candidate_headers')}",
            })

        # Flag missing required fields
        mapped_target_fields = set(col_map.values())
        for req in REQUIRED_FIELDS.get(table_name, ()):
            if req not in mapped_target_fields:
                all_load_issues.append({
                    "rule_id": "MISSING_REQUIRED_COLUMN",
                    "severity": "error",
                    "table": table_name,
                    "source_line": None,
                    "hole_id": None,
                    "field": req,
                    "detail": f"Table {table_name!r} is missing required column {req!r}",
                    "detail_cn": f"{table_name} 表缺少必需列: {req}",
                })

        # Transform records to standard schema fields
        mapped_records: list[dict] = []
        for r in records:
            mapped_row = {"_source_line": r.get("_source_line")}
            for src_col, target_field in col_map.items():
                mapped_row[target_field] = r.get(src_col)
            mapped_records.append(mapped_row)

        mapped_tables[table_name] = mapped_records

        sample_rows = []
        for row in mapped_records[:5]:
            clean_row = {k: v for k, v in row.items() if not k.startswith("_")}
            sample_rows.append(clean_row)

        previews[table_name] = {
            "headers": headers,
            "mapped_fields": col_map,
            "unmapped_headers": unmapped,
            "ambiguous_mappings": ambiguous,
            "sample_rows": sample_rows,
            "total_rows": len(records),
        }

    # Check that collar table was provided and not empty
    if "collar" not in raw_tables or len(raw_tables.get("collar", [])) == 0:
        all_load_issues.append({
            "rule_id": "MISSING_REQUIRED_COLUMN",
            "severity": "error",
            "table": "collar",
            "source_line": None,
            "hole_id": None,
            "field": "collar",
            "detail": "Drillhole dataset must include a non-empty collar table",
            "detail_cn": "钻孔数据必须包含非空的开孔表(collar)",
        })

    # 3. Perform structural & convention validation
    val_receipt = validate_intake_data(mapped_tables, conventions=conventions, source_files=source_files_meta)
    # Incorporate spreadsheet loading issues
    if all_load_issues:
        val_receipt["issues"].extend(all_load_issues)
        for issue in all_load_issues:
            val_receipt["issues_by_rule"][issue["rule_id"]] = val_receipt["issues_by_rule"].get(issue["rule_id"], 0) + 1
            if issue["severity"] == "error":
                val_receipt["errors"] += 1
            elif issue["severity"] == "warning":
                val_receipt["warnings"] += 1
        if val_receipt["errors"] > 0:
            val_receipt["status"] = "FAIL"
            val_receipt["can_proceed_to_native"] = False
            val_receipt["can_proceed_to_modeling"] = False

    # Reserve the output once, before the first write, for inspection and normalization.
    run_dir.mkdir(parents=True, exist_ok=False)
    # 4. Normalized Output (if requested and passed)
    normalized_outputs = None
    if normalize and val_receipt["can_proceed_to_native"]:
        norm_dir = run_dir / "normalized"
        norm_dir.mkdir(exist_ok=False)
        normalized_outputs = {}

        for table_name, records in mapped_tables.items():
            norm_file = norm_dir / f"{table_name}.csv"
            # Determine field names
            req = list(REQUIRED_FIELDS.get(table_name, ()))
            opt = [f for f in OPTIONAL_FIELDS.get(table_name, ()) if any(f in r for r in records)]
            fieldnames = req + [f for f in opt if f not in req]

            with norm_file.open("w", encoding="utf-8", newline="") as stream:
                writer = csv.DictWriter(stream, fieldnames=fieldnames, extrasaction="ignore")
                writer.writeheader()
                for r in records:
                    writer.writerow(r)

            normalized_outputs[table_name] = str(norm_file.relative_to(project_root)).replace("\\", "/")

    receipt = {
        "intake_id": run_id,
        "timestamp": datetime.datetime.now(datetime.timezone.utc).isoformat().replace("+00:00", "Z"),
        "status": val_receipt["status"],
        "errors": val_receipt["errors"],
        "warnings": val_receipt["warnings"],
        "hole_count": val_receipt["hole_count"],
        "record_counts": val_receipt["record_counts"],
        "source_files": source_files_meta,
        "previews": previews,
        "mappings": table_mappings,
        "conventions": val_receipt["conventions"],
        "issues_by_rule": val_receipt["issues_by_rule"],
        "assay_value_states": val_receipt["assay_value_states"],
        "issues": val_receipt["issues"],
        "can_proceed_to_qc": val_receipt["can_proceed_to_qc"],
        "can_proceed_to_native": val_receipt["can_proceed_to_native"],
        "can_proceed_to_modeling": val_receipt["can_proceed_to_modeling"],
        "density": val_receipt["density"],
        "analytical_qaqc": val_receipt["analytical_qaqc"],
        "limits": val_receipt["limits"],
        "normalized_outputs": normalized_outputs,
    }

    # Persist intake receipt
    receipt_path = run_dir / "intake_receipt.json"
    with receipt_path.open("x", encoding="utf8") as stream:
        stream.write(json.dumps(receipt, ensure_ascii=False, indent=2) + "\n")

    return receipt


def normalize_intake(
    project_root: Path,
    paths: dict[str, str] | None = None,
    mapping: dict | None = None,
    conventions: dict | None = None,
    run_id: str | None = None,
    folder: str | None = None,
    workbook: str | None = None,
    inspect_run_id: str | None = None,
    expected_source_hashes: dict[str, str] | None = None,
) -> dict:
    """Convenience wrapper to run inspection and generate normalized copies."""
    project_root = Path(project_root).resolve()
    run_id = validate_run_id(run_id)
    run_dir = project_root / "runs" / "intake" / run_id
    if run_dir.exists():
        raise ValueError(f"RUN_ID_EXISTS: Run directory 'runs/intake/{run_id}' already exists. Normalization requires a fresh run_id.")

    # If inspect_run_id is provided, verify hashes from prior receipt
    if inspect_run_id:
        valid_inspect_id = validate_run_id(inspect_run_id)
        prior_receipt_path = resolve_safe_path(project_root, f"runs/intake/{valid_inspect_id}/intake_receipt.json")
        if not prior_receipt_path.exists():
            raise FileNotFoundError(f"Prior inspection receipt not found: runs/intake/{valid_inspect_id}/intake_receipt.json")
        prior_data = json.loads(prior_receipt_path.read_text(encoding="utf-8"))
        prior_sources = prior_data.get("source_files", {})
        inspected_hashes = {tbl: meta["sha256"] for tbl, meta in prior_sources.items() if "sha256" in meta}
        if expected_source_hashes is not None and expected_source_hashes != inspected_hashes:
            raise ValueError("Expected hashes conflict with the hash-bound inspection")
        expected_source_hashes = inspected_hashes
        if conventions is None and "conventions" in prior_data:
            conventions = prior_data["conventions"]
        if mapping is None and "mappings" in prior_data:
            mapping = prior_data["mappings"]
        if paths is None and not folder and not workbook:
            paths = {tbl: meta["path"] for tbl, meta in prior_sources.items() if "path" in meta}

    return inspect_intake(
        project_root=project_root,
        paths=paths,
        mapping=mapping,
        conventions=conventions,
        normalize=True,
        run_id=run_id,
        folder=folder,
        workbook=workbook,
        expected_source_hashes=expected_source_hashes,
    )


def find_intake_inputs_in_folder(project_root: Path, folder_path: str | Path) -> dict[str, str]:
    """Auto-discover drillhole table files or multi-sheet workbook in a project directory."""
    folder = resolve_safe_path(project_root, folder_path, must_exist=True)
    if not folder.is_dir():
        raise ValueError(f"Specified path is not a directory: {folder_path}")

    # 1. Check for single multi-sheet workbook (.xlsx)
    workbooks = [f for f in folder.iterdir() if f.is_file() and f.suffix.lower() == ".xlsx"]
    if len(workbooks) == 1 and HAS_OPENPYXL:
        wb_path = workbooks[0]
        try:
            wb = openpyxl.load_workbook(wb_path, read_only=True)
            sheet_names_lower = {s.lower(): s for s in wb.sheetnames}
            wb.close()
            if all(tbl in sheet_names_lower for tbl in TABLE_NAMES):
                rel_path = str(wb_path.relative_to(project_root)).replace("\\", "/")
                return {tbl: rel_path for tbl in TABLE_NAMES}
        except Exception:
            pass

    # 2. Check for individual table files (CSV or XLSX)
    files = [f for f in folder.iterdir() if f.is_file() and f.suffix.lower() in (".csv", ".xlsx")]
    detected: dict[str, str] = {}
    table_keywords = {
        "collar": ["collar", "开孔", "孔口", "钻孔"],
        "survey": ["survey", "测斜", "测孔"],
        "lithology": ["lithology", "lith", "岩性", "地层"],
        "assay": ["assay", "化验", "品位", "分析"],
    }
    for tbl, kws in table_keywords.items():
        candidates = []
        for f in files:
            stem_low = f.stem.lower()
            if any(kw in stem_low for kw in kws):
                candidates.append(f)
        if len(candidates) == 1:
            detected[tbl] = str(candidates[0].relative_to(project_root)).replace("\\", "/")
        elif len(candidates) > 1:
            exact = [f for f in candidates if f.stem.lower() == tbl]
            if len(exact) == 1:
                detected[tbl] = str(exact[0].relative_to(project_root)).replace("\\", "/")
            else:
                detected[tbl] = str(candidates[0].relative_to(project_root)).replace("\\", "/")

    return detected


def get_intake_capabilities() -> dict:
    """Report intake engine capabilities and environment status."""
    return {
        "version": "2.2.0",
        "xlsx_supported": HAS_OPENPYXL,
        "openpyxl_version": openpyxl.__version__ if HAS_OPENPYXL else None,
        "supported_tables": list(TABLE_NAMES),
        "required_fields": REQUIRED_FIELDS,
        "optional_fields": OPTIONAL_FIELDS,
        "dip_conventions": sorted(VALID_DIP_CONVENTIONS),
        "azimuth_conventions": sorted(VALID_AZIMUTH_CONVENTIONS),
        "distance_units": sorted(VALID_DISTANCE_UNITS),
        "native_submission_claim": False,
        "qaqc_evaluable_claim": False,
        "reserve_estimation_claim": False,
        "limits": [
            "Project path validation strictly enforced; paths outside project are rejected",
            "No Surpac native commands or macros executed during intake",
            "No mineral resources or ore reserves claimed or calculated",
            "Density and analytical QAQC are never fabricated",
        ],
    }
