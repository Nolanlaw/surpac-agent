"""Typed block model engineering report MCP tool and CLI for verified jobs."""
from __future__ import annotations
import argparse
import asyncio
import csv
import json
import math
from pathlib import Path
import re
import sys
from typing import Any, Self

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from mcp.types import ToolAnnotations
from mcp.server.fastmcp.exceptions import ToolError

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(ROOT / 'src') not in sys.path:
    sys.path.insert(0, str(ROOT / 'src'))
if str(ROOT / 'tools') not in sys.path:
    sys.path.insert(0, str(ROOT / 'tools'))

from surpac_bridge.block_reporting import (
    sha, checked_id, cell_key, parse_density_csv,
    calculate_block_report, format_report_markdown, persist_block_report
)

try:
    import tools.deposit_validation_mcp as dep_val
except ImportError:
    import deposit_validation_mcp as dep_val


class StrictInput(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)


class BlockReportInput(StrictInput):
    run_id: str = Field(pattern=r'^[A-Za-z0-9][A-Za-z0-9_-]{0,79}$')
    report_id: str = Field(pattern=r'^[A-Za-z0-9][A-Za-z0-9_-]{0,79}$')
    cutoffs: list[float] = Field(min_length=1, max_length=100, description='1–100 explicit finite non-negative cutoffs in declared grade units; no silent default')
    density_csv: str | None = Field(default=None, description='Project-relative path under runs/ or deliverables/ to exact-cell-keyed dry bulk density CSV')
    density_provenance_artifact: str | None = Field(default=None, description='Project-relative path to companion plain text artifact detailing user-supplied density methodology, reading boundaries, and units')

    @field_validator('cutoffs')
    @classmethod
    def validate_cutoffs(cls, values: list[float]) -> list[float]:
        if not values:
            raise ValueError('cutoffs list cannot be empty')
        seen = set()
        for v in values:
            if not math.isfinite(v) or v < 0:
                raise ValueError(f'Cutoff values must be finite and non-negative, got {v}')
            if v in seen:
                raise ValueError(f'Duplicate cutoff value: {v}')
            seen.add(v)
        return values

    @model_validator(mode='after')
    def validate_density_pair(self) -> Self:
        if self.density_csv is not None and self.density_provenance_artifact is None:
            raise ValueError('Providing density_csv requires companion density_provenance_artifact plain text file')
        if self.density_provenance_artifact is not None and self.density_csv is None:
            raise ValueError('density_provenance_artifact supplied without density_csv')
        for name, value in (("density_csv", self.density_csv), ("density_provenance_artifact", self.density_provenance_artifact)):
            if value is not None:
                path = Path(value)
                allowed = {"runs", "deliverables"} if name == "density_csv" else {"runs", "deliverables", "docs"}
                if path.is_absolute() or not path.parts or ".." in path.parts or path.parts[0] not in allowed:
                    raise ValueError(name + ' must be project-relative under runs/ or deliverables/' +
                        (' or docs/' if name != 'density_csv' else '') + ', without traversal')
                if name == "density_csv" and path.suffix.lower() != ".csv":
                    raise ValueError('density_csv requires a .csv file')
                if name != "density_csv" and path.suffix.lower() not in {".txt", ".md", ".json"}:
                    raise ValueError('Density provenance must be a plain text .txt/.md/.json artifact')
        return self


def report_blocks_impl(root: Path, params: dict[str, Any] | BlockReportInput) -> dict[str, Any]:
    if isinstance(params, dict):
        input_obj = BlockReportInput(**params)
    else:
        input_obj = params

    run_id = input_obj.run_id
    report_id = input_obj.report_id
    cutoffs = input_obj.cutoffs

    run_dir, plan, proof = dep_val.successful(root, run_id, reconcile=False)

    blocks_path = run_dir / 'blocks_reread.csv'
    if not blocks_path.is_file():
        raise ValueError(f'Missing blocks_reread.csv in deposit job: {run_id}')

    current_blocks_sha = sha(blocks_path)
    expected_sha = proof.get('output_sha256', {}).get('blocks_reread.csv')
    if not expected_sha or current_blocks_sha != expected_sha:
        raise ValueError(
            f'blocks_reread.csv hash does not match verified output hash ({current_blocks_sha} vs {expected_sha})'
        )

    element = plan.get('request', {}).get('element')
    grade_unit = proof.get('result', {}).get('grade_unit')
    declared_unit = plan.get('summary', {}).get('element_units', {}).get(element)
    if not isinstance(element, str) or not element.strip():
        raise ValueError('Missing explicit selected element metadata in native plan')
    if grade_unit not in {'percent', 'ppm', 'gpt', 'ppb', 'source_unit'} or declared_unit != grade_unit:
        raise ValueError('Missing or conflicting declared grade unit metadata; no unit is inferred')

    # Read blocks_reread.csv
    cells = []
    with blocks_path.open('r', encoding='utf-8-sig', newline='') as stream:
        reader = csv.DictReader(stream)
        if not reader.fieldnames:
            raise ValueError('Empty or invalid header in blocks_reread.csv')
        for row in reader:
            cells.append(row)

    if not cells:
        raise ValueError('No block model cells found in blocks_reread.csv')

    # Allowed keys for density mapping
    allowed_keys = {cell_key(c) for c in cells}

    density_map = None
    density_csv_sha = None
    density_prov_sha = None
    if input_obj.density_csv is not None:
        density_path = (root / input_obj.density_csv).resolve()
        root_resolved = root.resolve()
        allowed_density_roots = [(root_resolved / 'runs'), (root_resolved / 'deliverables')]
        if not any(density_path.is_relative_to(r) for r in allowed_density_roots):
            raise ValueError(
                f'density_csv must be project-relative under runs/ or deliverables/: {input_obj.density_csv}'
            )
        if not density_path.is_file():
            raise ValueError(f'density_csv file does not exist: {input_obj.density_csv}')

        assert input_obj.density_provenance_artifact is not None
        prov_path = (root / input_obj.density_provenance_artifact).resolve()
        if not prov_path.is_relative_to(root_resolved):
            raise ValueError(
                f'density_provenance_artifact must be project-relative: {input_obj.density_provenance_artifact}'
            )
        if not prov_path.is_file():
            raise ValueError(
                f'density_provenance_artifact file does not exist: {input_obj.density_provenance_artifact}'
            )
        if prov_path.stat().st_size > 131072:
            raise ValueError('Keep density provenance as a compact plain-text evidence artifact')
        provenance = prov_path.read_text(encoding='utf-8-sig')
        if len(provenance.strip()) < 10 or '\x00' in provenance:
            raise ValueError('Density provenance must contain actual readable source/method/units limitations')

        density_csv_sha = sha(density_path)
        density_prov_sha = sha(prov_path)
        density_map = parse_density_csv(density_path, allowed_keys=allowed_keys)

    report_calc = calculate_block_report(
        cells=cells,
        cutoffs=cutoffs,
        grade_unit=grade_unit,
        density_map=density_map,
    )

    binding = {
        'run_id': run_id,
        'report_id': report_id,
        'element': element,
        'grade_unit': grade_unit,
        'cutoffs': [r['cutoff'] for r in report_calc['cutoff_rows']],
        'blocks_reread_sha256': current_blocks_sha,
        'verified_sha256': sha(run_dir / 'verified.json'),
        'plan_sha256': sha(run_dir / 'plan.json'),
        'density_csv': input_obj.density_csv,
        'density_csv_sha256': density_csv_sha,
        'density_provenance_artifact': input_obj.density_provenance_artifact,
        'density_provenance_sha256': density_prov_sha,
        'implementation_sha256': {'tool': sha(__file__),
            'calculation': sha(Path(calculate_block_report.__code__.co_filename))},
    }
    if sha(blocks_path) != current_blocks_sha or (input_obj.density_csv is not None and
        (sha(density_path) != density_csv_sha or sha(prov_path) != density_prov_sha)):
        raise ValueError('A source file changed while the report was being calculated; retain inputs and reconcile')

    markdown = format_report_markdown(
        run_id=run_id,
        report_id=report_id,
        element=element,
        grade_unit=grade_unit,
        whole_support=report_calc['whole_support'],
        density_summary=report_calc['density_summary'],
        cutoff_rows=report_calc['cutoff_rows'],
        scope_limitations=report_calc['scope_limitations'],
    )

    receipt = persist_block_report(
        root=root,
        report_id=report_id,
        binding=binding,
        result={
            'run_id': run_id,
            'report_id': report_id,
            'element': element,
            'grade_unit': grade_unit,
            'whole_support': report_calc['whole_support'],
            'density_summary': report_calc['density_summary'],
            'cutoff_summary': [
                {
                    'cutoff': r['cutoff'],
                    'selected_cells': r['selected_cells'],
                    'volume_m3': r['volume_m3'],
                    'volume_weighted_grade': r['volume_weighted_grade'],
                    'tonnes_status': r['tonnes_status'],
                    'tonnes': r['tonnes'],
                    'mass_weighted_grade': r['mass_weighted_grade'],
                    'contained_metal_tonnes': r['contained_metal_tonnes'],
                }
                for r in report_calc['cutoff_rows']
            ],
        },
        rows=report_calc['cutoff_rows'],
        markdown=markdown,
    )

    return {
        'schema': 'surpac-block-report/v1',
        'run_id': run_id,
        'report_id': report_id,
        'element': element,
        'grade_unit': grade_unit,
        'whole_support': report_calc['whole_support'],
        'density_summary': report_calc['density_summary'],
        'cutoff_rows_count': len(report_calc['cutoff_rows']),
        'report': receipt['report'],
        'rows_csv': receipt['rows_csv'],
        'result_json': receipt['result_json'],
        'report_sha256': receipt['report_sha256'],
        'rows_csv_sha256': receipt['rows_csv_sha256'],
        'reused': receipt.get('reused', False),
    }


def register(mcp, root: Path):
    annotations = ToolAnnotations(
        readOnlyHint=False,
        destructiveHint=False,
        idempotentHint=True,
        openWorldHint=False,
    )

    @mcp.tool(name='surpac_report_blocks', annotations=annotations)
    async def report_blocks(params: BlockReportInput) -> dict[str, Any]:
        """Report conditioned block model support and cutoff grade distributions for a verified DepositEngine run.
        Calculates positive-support cell volume, volume-weighted grade, and unestimated missing support across cutoffs.
        Requires explicit per-cell dry bulk density with user provenance for tonnage/contained metal; never invents density.
        Engineering block distribution report only; does not certify mineral resources or reserves."""
        # This read/aggregate operation has no native calculation to isolate.
        # Reuse the complete MCP/product runtime instead of requiring MCP again
        # in a separately configured scientific interpreter.
        try:
            return await asyncio.to_thread(report_blocks_impl, root, params)
        except ImportError as error:
            raise ToolError('Block reports require the complete bundled product runtime: ' + str(error)) from error
        except (ValueError, OSError) as error:
            raise ToolError(str(error)) from error


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('action', choices=('report',))
    parser.add_argument('--params-json', required=True)
    args = parser.parse_args()
    try:
        values = json.loads(args.params_json)
        params_obj = BlockReportInput(**values)
        res = report_blocks_impl(ROOT, params_obj)
        print(json.dumps(res, ensure_ascii=False, indent=2, allow_nan=False))
    except Exception as err:
        print(json.dumps({'error': str(err)}, ensure_ascii=False))
        sys.exit(1)
