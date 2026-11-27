"""Typed workflow tools for independent projects; no SciPy in the MCP host."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Annotated, Literal
from uuid import uuid4

from mcp.server.fastmcp.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import BaseModel, ConfigDict, Field, model_validator

ElementName = Annotated[str, Field(pattern=r'^[a-z][a-z0-9_]{0,17}$')]


class StrictInput(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)


class CsvTable(StrictInput):
    path: str = Field(description='Existing project-local CSV copy; source stays unchanged')
    fields: dict[str,str] = Field(description='Canonical meaning -> exact source header. collar: hole_id,x,y,z, optional max_depth; survey: hole_id,depth,dip,azimuth; assay: hole_id,from,to,optional sample_id, declared element names; lithology: hole_id,from,to,lithology.')


class Conventions(StrictInput):
    length_unit: Literal['m','ft']
    dip: Literal['negative_down','positive_down']
    azimuth: Literal['clockwise_from_north']
    crs: str = Field(description='Source-declared CRS, or UNKNOWN; coordinate conversion is not reprojection')
    vertical_datum: str
    north_reference: str = Field(description='true, magnetic, grid or UNKNOWN, with source evidence')
    evidence: str = Field(min_length=10,description='Actual source supporting units/sign/axis choices; do not guess')


class InspectInput(StrictInput):
    profile_id: str = Field(pattern=r'^[A-Za-z0-9][A-Za-z0-9_-]{0,79}$')
    name: str = Field(min_length=1,max_length=180)
    tables: dict[str,CsvTable]
    conventions: Conventions
    element_units: dict[ElementName,Literal['percent','ppm','gpt','ppb','source_unit']] = Field(description='Lowercase canonical element aliases, e.g. cu mapped to source CU in assay.fields; use source_unit if physical grade unit is unverified')
    provenance: str = Field(min_length=10,description='Source identity/read boundary, licence and missing lab ID/QAQC/density/geology/EOH conditions')
    missing_sentinels: dict[str,list[str]] = Field(default_factory=dict,description='Only exact source-declared missing tokens per element; never infer negative means below detection')


class Anisotropy(StrictInput):
    axis: Literal['iso','x','y','z'] | None = None
    ratio: float | None = Field(default=None,ge=1,le=100)
    rotation: list[float] | None = Field(default=None,min_length=3,max_length=3,description='Signed native [bearing,plunge,dip] degrees, Surpac ZXY LRL; major Y, semi X, minor Z. Explicit scenario, never inferred fabric.')
    semi_ratio: float | None = Field(default=None,ge=1,le=100)
    minor_ratio: float | None = Field(default=None,ge=1,le=100)

    @model_validator(mode='after')
    def check_alternative(self):
        if self.rotation is None:
            if self.axis is None or self.ratio is None or self.semi_ratio is not None or self.minor_ratio is not None:
                raise ValueError('Supply axis+ratio OR rotation+semi_ratio+minor_ratio')
        elif self.axis is not None or self.ratio is not None or self.semi_ratio is None or self.minor_ratio is None or self.minor_ratio < self.semi_ratio:
            raise ValueError('Rotated ratios require 1 <= semi_ratio <= minor_ratio, without legacy axis/ratio')
        return self


class VariogramStructure(StrictInput):
    range_m: float = Field(gt=0)
    partial_sill_fraction: float = Field(gt=0,le=1,description='Share of NON-NUGGET sill; all structure fractions sum to1')


class Variogram(StrictInput):
    model: Literal['spherical','nested_spherical']
    range_m: float | None = Field(default=None,gt=0)
    structures: list[VariogramStructure] | None = Field(default=None,min_length=2,max_length=5)
    total_sill: float = Field(gt=0,description='Explicit total sill in declared grade-unit squared. Never silently fitted from all data.')
    nugget_fraction: float = Field(ge=0,lt=1)
    evidence: str = Field(min_length=10,description='Actual source or explicitly labelled engineering scenario; not an automatic fitted/optimal variogram claim.')


class Parameters(StrictInput):
    cell_size_m: float = Field(gt=0)
    composite_length_m: float = Field(gt=0)
    minimum_coverage_fraction: float = Field(gt=0,le=1)
    radius_m: float = Field(gt=0)
    power: float = Field(gt=0,description='IDW exponent; has no effect on ordinary kriging')
    minimum_samples: int = Field(ge=1,le=100)
    maximum_samples: int = Field(ge=1,le=100)
    per_hole: int = Field(ge=1,le=100)
    minimum_holes: int = Field(ge=1,le=100)
    cap: float | None = Field(default=None,gt=0,description='Explicit tested grade cap in source grade unit; no automatic winsorisation')
    method: Literal['idw','ordinary_kriging'] = 'idw'
    anisotropy: Anisotropy | None = None
    variogram: Variogram | None = None


class Interpretation(StrictInput):
    kind: Literal['imported_mesh','contact_loft']
    evidence: str = Field(min_length=10,description='Source/interpretation identity, correspondence to this project and disputed assumptions')
    path: str | None = Field(default=None,description='For imported_mesh: source STL or CSV x0,y0,z0,...,x2,y2,z2')
    length_unit: Literal['m','ft'] | None = None
    codes: list[str] | None = Field(default=None,description='For contact_loft: explicit correlated lithology codes; exactly one interval per selected hole')


class PlanInput(StrictInput):
    profile_id: str
    profile_sha256: str = Field(pattern=r'^[a-f0-9]{64}$')
    run_id: str = Field(pattern=r'^[A-Za-z0-9][A-Za-z0-9_-]{0,79}$')
    element: ElementName
    interpretation: Interpretation
    parameters: Parameters


class RunInput(StrictInput):
    run_id: str = Field(pattern=r'^[A-Za-z0-9][A-Za-z0-9_-]{0,79}$')


class SubmitInput(RunInput):
    plan_sha256: str = Field(pattern=r'^[a-f0-9]{64}$')


class ReportInput(RunInput):
    report_id: str = Field(pattern=r'^[A-Za-z0-9][A-Za-z0-9_-]{0,79}$')

class ReassayInput(StrictInput):
    path:str=Field(description='Staged CSV copy, with explicit interval or source-provided sample identity')
    fields:dict[str,str]
    identity:Literal['sample_id','interval']
    element_units:dict[ElementName,Literal['percent','ppm','gpt','ppb','source_unit']]
    length_unit:Literal['m']
    evidence:str=Field(min_length=10,description='Source supporting the exact identity and units, or an explicitly labelled synthetic engineering scenario')

class UpdateProfileInput(StrictInput):
    update_id:str=Field(pattern=r'^[A-Za-z0-9][A-Za-z0-9_-]{0,79}$')
    profile_id:str=Field(pattern=r'^[A-Za-z0-9][A-Za-z0-9_-]{0,79}$')
    name:str=Field(min_length=1,max_length=180)
    provenance:str=Field(min_length=10)
    base_profile_id:str
    base_profile_sha256:str=Field(pattern=r'^[a-f0-9]{64}$')
    new_holes_profile_id:str|None=None
    new_holes_profile_sha256:str|None=Field(default=None,pattern=r'^[a-f0-9]{64}$')
    reassay:ReassayInput|None=None
    frame_evidence:str|None=Field(default=None,min_length=10,description='Actual common-frame evidence for added holes; UNKNOWN remains unknown, no implicit reprojection')


def register(mcp, root: Path):
    root=Path(root).resolve()
    from surpac_bridge.runtime import scientific_python
    annotations=ToolAnnotations(readOnlyHint=False,destructiveHint=False,idempotentHint=False,openWorldHint=False)

    async def invoke(action, params):
        directory=root/'runs/deposit-requests'
        directory.mkdir(parents=True,exist_ok=True)
        request=directory/(uuid4().hex+'.json')
        values=params.model_dump(exclude_none=True) if action=='update' else params.model_dump()
        request.write_text(json.dumps(values,ensure_ascii=False,allow_nan=False),encoding='utf8')
        argv=([str(root/'tools/deposit_update.py'),'--arguments-file',str(request),'--root',str(root)] if action=='update' else
              [str(root/'tools/deposit_workflow.py'),action,'--arguments-file',str(request)])
        process=await asyncio.create_subprocess_exec(
            str(scientific_python(root)),'-X','utf8','-B',
            *argv,
            cwd=root,stdin=asyncio.subprocess.DEVNULL,stdout=asyncio.subprocess.PIPE,stderr=asyncio.subprocess.PIPE)
        stdout,stderr=await process.communicate()
        (request.with_suffix('.stderr.txt')).write_bytes(stderr)
        try:
            result=json.loads(stdout.decode('utf8'))
        except (ValueError,UnicodeDecodeError) as error:
            if process.returncode and action=='update':
                raise ToolError(stderr.decode('utf8',errors='replace').strip()[:1800]+'. Evidence: '+str(request)) from error
            raise ToolError('New-deposit backend has no valid JSON; inspect '+str(request)+'. Reconcile the same profile/run before any new write.') from error
        if process.returncode:
            raise ToolError(str(result.get('error',result))+'. Preserve this run and inspect its evidence; never replay an unknown submission.')
        if len(stdout)>100000:
            raise ToolError('Result exceeds response budget; read scoped evidence in the same project run')
        return result

    @mcp.tool(name='surpac_inspect_deposit',annotations=annotations)
    async def inspect(params: InspectInput) -> dict:
        """Inspect unrelated project CSV copies with explicit field meanings,
        element units and survey conventions. Preserves NULL/zero/raw qualifiers;
        hashes originals and canonical views, checks joins/overlap/depth. Missing
        EOH becomes a labelled coverage bound; absent lab IDs become technical
        source-row references. No native launch, invented survey/density or QAQC.
        Returns profile SHA, counts, gaps and eligibility for explicit planning.
        """
        return await invoke('inspect',params)

    @mcp.tool(name='surpac_plan_deposit_model',annotations=annotations)
    async def plan(params: PlanInput) -> dict:
        """Plan a new independent deposit from the exact inspected profile. Choose
        an explicitly sourced closed single-body mesh or correlated lithology
        contact hypothesis, element and finite grid/composite/search parameters.
        Native IDW or spherical ordinary kriging use explicit parameters;
        axis-aligned anisotropy is a scenario, not an inferred geological fabric.
        Uses only intervals bracketed by actual survey stations, excludes missing
        and qualified grades, creates native database copies and exact-hash plan.
        Source/canonical drift, ambiguous lenses and nonmanifold meshes refuse.
        No Surpac launch. No density/tonnage assumption or optimality claim.
        """
        return await invoke('plan',params)

    @mcp.tool(name='surpac_update_deposit_profile',annotations=annotations)
    async def update(params:UpdateProfileInput)->dict:
        """Merge a frozen base profile with disjoint new-hole data and/or explicit uniquely matched reassays into a new source-bound profile. Preserve raw qualifiers, nulls, zero, actual supplied identity, missing EOH and per-row lineage; no implicit CRS conversion. Old profiles and models remain unchanged. Then use ordinary plan/submit/reconcile/report tools for a separate full rebuild and version comparison, never claim an unverified local recalculation."""
        return await invoke('update',params)

    @mcp.tool(name='surpac_submit_deposit_model',annotations=annotations)
    async def submit(params: SubmitInput) -> dict:
        """Submit the exact new-deposit plan once to real Surpac 2020, using the
        shared writer lock and run-local display defaults. Same run never launches
        twice. Returns RUNNING/owned PID; query that run for actual completion.
        Preserves originals and global configuration; no arbitrary native script.
        """
        return await invoke('submit',params)

    @mcp.tool(name='surpac_get_deposit_job',annotations=annotations)
    async def status(params: RunInput) -> dict:
        """Reconcile the same independent native run. SUCCEEDED requires native
        database content/trajectory, saved-reopened solid and model plus independent
        volume/IDW checks. Existing success rechecks fingerprints without rerunning.
        FAILED/UNKNOWN is not completion and never causes automatic resubmission.
        """
        return await invoke('status',params)

    @mcp.tool(name='surpac_write_deposit_report',annotations=annotations)
    async def report(params: ReportInput) -> dict:
        """Write a standalone source-bound Markdown/JSON/composite/native-manifest
        report only after verified native completion. Reports estimated coverage,
        volume-weighted source-unit grade and gaps; absent density means null
        tonnes/metal. Keeps edited reports and original/interpretation branches.
        """
        return await invoke('report',params)

    return invoke
