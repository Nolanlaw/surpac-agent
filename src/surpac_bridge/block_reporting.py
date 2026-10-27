"""Engineering block model reporting, cutoff aggregation, and support verification.

Evaluates conditioned native block models produced by DepositEngine without re-running
estimation or altering native files. Excludes unestimated sentinels (-99) from grade
aggregates; requires explicit per-cell dry bulk density with user provenance for tonnage.
Does not certify mineral resources, reserves, or geological continuity.
"""
from __future__ import annotations
import csv
import hashlib
import io
import json
import math
from pathlib import Path
import re
from typing import Any, Sequence

AXES = ('_xorg', '_yorg', '_zorg', '_xext', '_yext', '_zext')
VALID_GRADE_UNITS = ('percent', 'ppm', 'gpt', 'ppb')


def sha(path: Path | str) -> str:
    value = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b''):
            value.update(block)
    return value.hexdigest()


def checked_id(value: str) -> str:
    if not isinstance(value, str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]{0,79}', value):
        raise ValueError('Use a valid project ID (alphanumeric, underscores, hyphens, up to 80 chars), not a path or command')
    return value


def cell_key(row: dict[str, Any]) -> tuple[float, float, float, float, float, float]:
    values = []
    for k in AXES:
        if k not in row:
            raise ValueError(f'Missing required coordinate/extent field: {k}')
        v = float(row[k])
        if k in ('_xext', '_yext', '_zext'):
            if not math.isfinite(v) or v <= 0:
                raise ValueError(f'Invalid cell extents: {k} must be finite and positive: {v}')
        elif not math.isfinite(v):
            raise ValueError(f'Nonfinite coordinate field {k}: {v}')
        values.append(v)
    return tuple(round(v, 9) for v in values)


def parse_density_csv(path: Path, allowed_keys: set[tuple[float, float, float, float, float, float]]) -> dict[tuple[float, float, float, float, float, float], tuple[float, str]]:
    required_cols = set(AXES) | {'density_t_m3', 'source_ref'}
    density_map = {}
    with path.open('r', encoding='utf-8-sig', newline='') as stream:
        reader = csv.DictReader(stream)
        if not reader.fieldnames or not required_cols.issubset(set(reader.fieldnames)):
            missing = required_cols - set(reader.fieldnames or [])
            raise ValueError(f'Missing required density CSV columns: {sorted(missing)}')
        for row_idx, row in enumerate(reader, start=2):
            key = cell_key(row)
            if key in density_map:
                raise ValueError(f'Duplicate cell key in density CSV at row {row_idx}: {key}')
            if key not in allowed_keys:
                raise ValueError(f'Density CSV contains unused/unknown cell not present in block model: {key}')
            try:
                d_val = float(row['density_t_m3'])
            except (ValueError, TypeError) as err:
                raise ValueError(f'Invalid density value at row {row_idx}: {row.get("density_t_m3")}') from err
            if not math.isfinite(d_val) or d_val <= 0:
                raise ValueError(f'Invalid nonfinite, zero, or negative density at row {row_idx}: {d_val}')
            source_ref = str(row['source_ref']).strip()
            if not source_ref:
                raise ValueError(f'Empty source_ref in density CSV at row {row_idx}')
            density_map[key] = (d_val, source_ref)
    return density_map


def calculate_block_report(
    cells: Sequence[dict[str, Any]],
    cutoffs: Sequence[float],
    grade_unit: str,
    density_map: dict[tuple[float, float, float, float, float, float], tuple[float, str]] | None = None
) -> dict[str, Any]:
    if not cutoffs or len(cutoffs) > 100:
        raise ValueError('Explicit nonempty cutoffs list required; no silent default')
    if grade_unit not in (*VALID_GRADE_UNITS, 'source_unit'):
        raise ValueError('An explicit supported grade unit or source_unit declaration is required')
    validated_cutoffs = []
    seen_cutoffs = set()
    for c in cutoffs:
        val = float(c)
        if not math.isfinite(val) or val < 0:
            raise ValueError(f'Invalid cutoff {c}: must be finite and non-negative')
        if val in seen_cutoffs:
            raise ValueError(f'Duplicate cutoff value: {val}')
        seen_cutoffs.add(val)
        validated_cutoffs.append(val)
    sorted_cutoffs = sorted(validated_cutoffs)

    seen_keys: set[tuple[float, float, float, float, float, float]] = set()
    parsed_cells = []
    whole_support_vol = 0.0
    estimated_support_vol = 0.0
    missing_support_vol = 0.0
    positive_support_cells = 0
    estimated_cells = 0
    missing_cells = 0

    for idx, row in enumerate(cells):
        key = cell_key(row)
        if key in seen_keys:
            raise ValueError(f'Ambiguous duplicate native cell key: {key}')
        seen_keys.add(key)

        try:
            fraction = float(row['ore_fraction'])
        except (KeyError, ValueError, TypeError) as err:
            raise ValueError(f'Missing or invalid ore_fraction at row {idx}') from err
        if not math.isfinite(fraction) or not (0.0 <= fraction <= 1.000001):
            raise ValueError(f'Invalid ore_fraction: must be between 0 and 1, got {fraction}')
        fraction = min(1.0, max(0.0, fraction))

        try:
            grade = float(row['grade'])
        except (KeyError, ValueError, TypeError) as err:
            raise ValueError(f'Missing or invalid grade at row {idx}') from err
        if not math.isfinite(grade):
            raise ValueError(f'Nonfinite grade at row {idx}: {grade}')

        is_sentinel = abs(grade - (-99.0)) < 1e-6
        if not is_sentinel and grade < 0:
            raise ValueError(f'Invalid negative grade {grade} at row {idx}; only unestimated sentinel -99 is allowed for negative values')

        cell_volume = math.prod(key[3:])
        support_volume = cell_volume * fraction

        if fraction > 0:
            positive_support_cells += 1
            whole_support_vol += support_volume
            if is_sentinel:
                missing_cells += 1
                missing_support_vol += support_volume
            else:
                estimated_cells += 1
                estimated_support_vol += support_volume
                parsed_cells.append({
                    'key': key,
                    'volume_m3': support_volume,
                    'grade': grade,
                })

    if density_map is not None:
        for d_key in density_map:
            if d_key not in seen_keys:
                raise ValueError(f'Density record {d_key} is not present in block model cells')

    coverage_fraction = (estimated_support_vol / whole_support_vol) if whole_support_vol > 0 else 0.0
    whole_support = {
        'total_cells': len(cells),
        'positive_support_cells': positive_support_cells,
        'estimated_cells': estimated_cells,
        'missing_support_cells': missing_cells,
        'whole_support_volume_m3': whole_support_vol,
        'estimated_volume_m3': estimated_support_vol,
        'missing_support_volume_m3': missing_support_vol,
        'estimated_volume_coverage': coverage_fraction,
    }

    density_supplied = density_map is not None
    density_positive_coverage_cells = 0
    if density_map is not None:
        density_positive_coverage_cells = sum(1 for c in parsed_cells if c['key'] in density_map)

    density_summary = {
        'density_provided': density_supplied,
        'density_records_count': len(density_map) if density_map is not None else 0,
        'density_positive_coverage_cells': density_positive_coverage_cells,
        'density_coverage_fraction': (density_positive_coverage_cells / estimated_cells) if estimated_cells > 0 and density_map is not None else 0.0,
    }

    norm_unit = grade_unit.lower()
    cutoff_rows = []
    for cutoff in sorted_cutoffs:
        selected = [c for c in parsed_cells if c['grade'] >= cutoff]
        sel_count = len(selected)
        sel_vol = sum(c['volume_m3'] for c in selected)
        vol_wtd_grade = (sum(c['volume_m3'] * c['grade'] for c in selected) / sel_vol) if sel_vol > 0 else None

        if not density_supplied:
            cutoff_rows.append({
                'cutoff': cutoff,
                'selected_cells': sel_count,
                'volume_m3': sel_vol,
                'volume_weighted_grade': vol_wtd_grade,
                'missing_support_volume_m3': missing_support_vol,
                'known_density_cells': 0,
                'known_density_volume_m3': 0.0,
                'known_density_tonnes': None,
                'tonnes': None,
                'mass_weighted_grade': None,
                'contained_metal_tonnes': None,
                'tonnes_status': 'NO_DENSITY_PROVIDED',
            })
        else:
            known_cells = 0
            known_vol = 0.0
            known_tonnes = 0.0
            mass_grade_prod = 0.0
            for c in selected:
                if c['key'] in density_map:
                    d_val, _ = density_map[c['key']]
                    t_val = c['volume_m3'] * d_val
                    known_cells += 1
                    known_vol += c['volume_m3']
                    known_tonnes += t_val
                    mass_grade_prod += t_val * c['grade']

            if sel_count == 0:
                cutoff_rows.append({
                    'cutoff': cutoff,
                    'selected_cells': 0,
                    'volume_m3': 0.0,
                    'volume_weighted_grade': None,
                    'missing_support_volume_m3': missing_support_vol,
                    'known_density_cells': 0,
                    'known_density_volume_m3': 0.0,
                    'known_density_tonnes': 0.0,
                    'tonnes': 0.0,
                    'mass_weighted_grade': None,
                    'contained_metal_tonnes': 0.0 if norm_unit in VALID_GRADE_UNITS else None,
                    'tonnes_status': 'COMPLETE',
                })
            elif known_cells < sel_count:
                # Partial density available: prompt forbids publishing total tonnes or mass-weighted grade
                cutoff_rows.append({
                    'cutoff': cutoff,
                    'selected_cells': sel_count,
                    'volume_m3': sel_vol,
                    'volume_weighted_grade': vol_wtd_grade,
                    'missing_support_volume_m3': missing_support_vol,
                    'known_density_cells': known_cells,
                    'known_density_volume_m3': known_vol,
                    'known_density_tonnes': known_tonnes,
                    'tonnes': None,
                    'mass_weighted_grade': None,
                    'contained_metal_tonnes': None,
                    'tonnes_status': 'PARTIAL',
                })
            else:
                # All selected cells have explicit density
                total_tonnes = known_tonnes
                mwg = (mass_grade_prod / total_tonnes) if total_tonnes > 0 else None
                contained_metal = None
                if total_tonnes > 0 and mwg is not None:
                    if norm_unit == 'percent':
                        contained_metal = total_tonnes * (mwg / 100.0)
                    elif norm_unit in ('ppm', 'gpt'):
                        contained_metal = total_tonnes * (mwg / 1_000_000.0)
                    elif norm_unit == 'ppb':
                        contained_metal = total_tonnes * (mwg / 1_000_000_000.0)
                    else:
                        contained_metal = None

                cutoff_rows.append({
                    'cutoff': cutoff,
                    'selected_cells': sel_count,
                    'volume_m3': sel_vol,
                    'volume_weighted_grade': vol_wtd_grade,
                    'missing_support_volume_m3': missing_support_vol,
                    'known_density_cells': known_cells,
                    'known_density_volume_m3': known_vol,
                    'known_density_tonnes': known_tonnes,
                    'tonnes': total_tonnes,
                    'mass_weighted_grade': mwg,
                    'contained_metal_tonnes': contained_metal,
                    'tonnes_status': 'COMPLETE',
                })

    scope_limitations = [
        'Statistics describe engineering partial-block support and grade distribution from conditioned native blocks_reread.csv.',
        'This report does NOT constitute a Mineral Resource or Mineral Reserve statement under CRIRSCO, JORC, or NI 43-101 standards.',
        'Unestimated sentinels (-99) represent unestimated support; they are excluded from grade averages and never filled with zero or mean values.',
        'Dry bulk density applies to partial ore_fraction volume; representativeness, moisture, and porosity were not independently verified.',
        'Contained metal is calculated only for verified grade units (percent, ppm, gpt, ppb) with complete cell density; source_unit gives null contained metal.'
    ]

    return {
        'whole_support': whole_support,
        'density_summary': density_summary,
        'cutoff_rows': cutoff_rows,
        'scope_limitations': scope_limitations,
    }


def format_report_markdown(
    run_id: str,
    report_id: str,
    element: str,
    grade_unit: str,
    whole_support: dict[str, Any],
    density_summary: dict[str, Any],
    cutoff_rows: list[dict[str, Any]],
    scope_limitations: list[str],
) -> str:
    lines = [
        f'# 块模型工程分级报告：{report_id}',
        '',
        f'- **关联作业 (run_id)**: `{run_id}`',
        f'- **目标元素**: `{element}`',
        f'- **声明品位单位**: `{grade_unit}`',
        f'- **原生块总数**: {whole_support["total_cells"]}',
        f'- **正支持单元数 (ore_fraction > 0)**: {whole_support["positive_support_cells"]}',
        f'- **估值覆盖单元数**: {whole_support["estimated_cells"]}',
        f'- **未估值支持单元数 (-99)**: {whole_support["missing_support_cells"]}',
        f'- **整体正支持体积**: {whole_support["whole_support_volume_m3"]:.3f} m³',
        f'- **有效估值体积**: {whole_support["estimated_volume_m3"]:.3f} m³',
        f'- **未估值缺失支持体积**: {whole_support["missing_support_volume_m3"]:.3f} m³',
        f'- **估值体积覆盖率**: {whole_support["estimated_volume_coverage"]:.2%}',
        '',
        '## 密度与质量状态',
        '',
    ]
    if density_summary['density_provided']:
        lines.extend([
            f'- 提供了基于单元精确匹配的干体密度 CSV，有效记录数：{density_summary["density_records_count"]}',
            f'- 正支持估值单元的密度覆盖率：{density_summary["density_coverage_fraction"]:.2%}',
            '- 注意：密度仅应用于 ore_fraction 后的实际矿体部分体积。代表性、孔隙度与水分未独立验证。',
        ])
    else:
        lines.extend([
            '- **未提供单元密度数据**：所有品位分级的吨位与金属量均保持为空值 (null)，不使用假设的岩性常数补齐。体积与品位分级统计有效。',
        ])

    lines.extend([
        '',
        '## 品位分级统计 (Cutoff Table)',
        '',
        '| 截止品位 (>=) | 选中单元数 | 矿石体积 (m³) | 体积加权品位 | 缺失支持体积 (m³) | 吨位状态 | 矿石吨位 (t) | 质量加权品位 | 金属量 (t) |',
        '| ---: | ---: | ---: | ---: | ---: | :--- | ---: | ---: | ---: |',
    ])

    for r in cutoff_rows:
        co = f"{r['cutoff']:.4g}"
        sc = str(r['selected_cells'])
        vol = f"{r['volume_m3']:.2f}"
        vwg = f"{r['volume_weighted_grade']:.4f}" if r['volume_weighted_grade'] is not None else '-'
        msv = f"{r['missing_support_volume_m3']:.2f}"
        status = r['tonnes_status']
        ton = f"{r['tonnes']:.2f}" if r['tonnes'] is not None else '-'
        mwg = f"{r['mass_weighted_grade']:.4f}" if r['mass_weighted_grade'] is not None else '-'
        cm = f"{r['contained_metal_tonnes']:.4f}" if r['contained_metal_tonnes'] is not None else '-'
        lines.append(f"| {co} | {sc} | {vol} | {vwg} | {msv} | {status} | {ton} | {mwg} | {cm} |")

    lines.extend([
        '',
        '## 工程边界与合规声明',
        '',
    ])
    for lim in scope_limitations:
        lines.append(f'- {lim}')
    lines.append('')
    return '\n'.join(lines)


def persist_block_report(
    root: Path,
    report_id: str,
    binding: dict[str, Any],
    result: dict[str, Any],
    rows: list[dict[str, Any]],
    markdown: str,
) -> dict[str, Any]:
    root = root.resolve()
    nominal = root / 'runs/block-reports'
    parent = nominal.resolve()
    if not parent.is_relative_to(nominal):
        raise ValueError('Output directory is redirected outside runs/block-reports')
    try:
        folder = (parent / report_id).resolve()
    except Exception:
        folder = None
    if folder is None or not folder.is_relative_to(parent):
        raise ValueError('Output directory is redirected outside runs/block-reports')
    checked_id(report_id)

    receipt_path = folder / 'result.json'
    rows_path = folder / 'rows.csv'
    report_path = folder / 'report.md'
    # Recompute the expected deterministic content, rather than trusting hashes
    # stored alongside a possibly edited receipt.
    fields = list(rows[0]) if rows else ['cutoff', 'selected_cells', 'volume_m3',
        'volume_weighted_grade', 'missing_support_volume_m3', 'known_density_cells',
        'known_density_volume_m3', 'known_density_tonnes', 'tonnes',
        'mass_weighted_grade', 'contained_metal_tonnes', 'tonnes_status']
    text = io.StringIO(newline='')
    writer = csv.DictWriter(text, fieldnames=fields)
    writer.writeheader(); writer.writerows(rows)
    rows_bytes = text.getvalue().encode('utf8')
    report_bytes = markdown.encode('utf8')
    expected_rows_sha = hashlib.sha256(rows_bytes).hexdigest()
    expected_report_sha = hashlib.sha256(report_bytes).hexdigest()
    json.dumps(result, ensure_ascii=False, allow_nan=False)

    if folder.exists():
        if not receipt_path.is_file() or not rows_path.is_file() or not report_path.is_file():
            raise ValueError('Interrupted or incomplete output exists; retain it and use a fresh report ID')
        old = json.loads(receipt_path.read_text(encoding='utf8'))
        if (
            old.get('binding') != binding
            or old.get('result') != result
            or old.get('rows_csv_sha256') != expected_rows_sha
            or old.get('report_sha256') != expected_report_sha
            or sha(report_path) != old.get('report_sha256')
            or sha(rows_path) != old.get('rows_csv_sha256')
        ):
            raise ValueError('Output binding, inputs or report files differ or were tampered with; use a fresh report ID')
        return dict(old, reused=True)

    folder.mkdir(parents=True, exist_ok=False)

    rows_path.write_bytes(rows_bytes)
    report_path.write_bytes(report_bytes)

    rows_sha = sha(rows_path)
    report_sha = sha(report_path)

    receipt = {
        'schema': 'surpac-block-report/v1',
        'report_id': report_id,
        'binding': binding,
        'result': result,
        'report': str(report_path),
        'rows_csv': str(rows_path),
        'result_json': str(receipt_path),
        'report_sha256': report_sha,
        'rows_csv_sha256': rows_sha,
    }
    receipt_path.write_text(json.dumps(receipt, ensure_ascii=False, indent=2, allow_nan=False), encoding='utf8')
    return receipt
