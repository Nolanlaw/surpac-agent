"""Agent-facing discovery and asynchronous native form access."""
import asyncio
from pathlib import Path
from typing import Literal
from typing import Any
from mcp.types import ToolAnnotations
from pydantic import BaseModel, ConfigDict, Field
from surpac_bridge.native_functions import NativeFunctionService


class ParameterSource(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    document_id: str = Field(min_length=1, max_length=256)
    source_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


class NativeTable(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)
    columns: list[str] = Field(min_length=1, max_length=64)
    rows: list[list[str | int | float | None]] = Field(max_length=10000)


class NativeRecords(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)
    records: list[dict[str, str | int | float | None]] = Field(max_length=10000)


NativeFields = dict[str, str | int | float | bool | NativeTable | NativeRecords]


def public_record(value):
    """Keep process ports/fingerprints and executor bookkeeping in local receipts."""
    return {k: v for k, v in value.items() if k not in {"identity", "executor_pid", "macro_sha256", "owned_cwd", "before_files"}}


class CatalogInput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    query: str = Field(default="", max_length=120,
        description="Native function keywords, or form:filename-keywords to discover installed composite Guido form citations.")
    limit: int = Field(default=8, ge=1, le=20)
    offset: int = Field(default=0, ge=0)
    expected_catalog_sha256: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$",
        description="Required after the first page; use the first response's catalog_sha256")
    parameter_source: ParameterSource | None = Field(default=None,
        description="For an exact function query, derive literal fields/tables from installed help or a Forms/name.tcl citation returned by form: discovery. Form hashes bind the root and every literal include.")
    command_source: ParameterSource | None = Field(default=None,
        description="Admit an exact command absent from the legacy registry only when pinned installed help explicitly names it under Function Name or Function Chooser. This does not declare parameter fields.")


class FunctionGetInput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    session_id: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{0,99}$")
    command_id: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{0,79}$")


class FunctionOpenInput(FunctionGetInput):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)
    function_name: str = Field(min_length=1, max_length=120)
    catalog_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    forms: dict[str, NativeFields | list[NativeFields]] | None = Field(default=None,
        description="Form ID to literal fields, or an ordered list of field maps for repeating forms. Nested tables need parameter_source.")
    parameters: NativeFields | None = Field(default=None,
        description="Top-level literal parameters/tables from parameter_source, or common graphical tables from function_catalog (select_point, digitise_point, window_drag, world_drag, select_triangle).")
    parameter_source: ParameterSource | None = None
    command_source: ParameterSource | None = Field(default=None,
        description="The same hash-pinned installed help command citation used in catalog. Required again when the command is absent from legacy registries. Does not enable scripts or global settings.")
    mode: Literal["interactive", "apply"] = Field(default="interactive",
        description="apply submits explicit supplied data without mouse input; omitted known forms remain interactive. Native results still need readback.")


class WorkspaceFile(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    source: str = Field(min_length=1, max_length=1024, description="Explicitly selected absolute source data file; preserved unchanged.")
    source_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    name: str = Field(min_length=1, max_length=512,
        description="Explicit relative ASCII data path, up to8 components. Use forward slashes to retain selected cache/material/image dependencies. No recursive source scan or reference rewriting. DTM/STR pairs keep original filenames.")


class WorkspaceInput(FunctionGetInput):
    files: list[WorkspaceFile] = Field(min_length=1, max_length=64)
    ddb_encoding: Literal["utf-8", "gb18030"] | None = Field(default=None,
        description="Required for a local Access DDB/database pair; only copied database name/directory headers are relocated. Select same-named same-directory DDB and MDB(access2000) or MDB/ACCDB(access); ambiguous pairs are refused.")
    dxf_coordinate_unit: Literal["unitless", "inch", "foot", "millimetre", "centimetre", "metre", "kilometre"] | None = Field(default=None,
        description="Optional declaration of the ACTUAL existing coordinate unit in a NEW copied ASCII DXF2000+ file. Changes HEADER INSUNITS only; does not scale coordinates or infer units. Raw source is retained. Requires dxf_unit_evidence. Up to32MiB; binary/ambiguous DXF refuses.")
    dxf_unit_evidence: str | None = Field(default=None, min_length=1, max_length=1024,
        description="Explicit project/user/source evidence for the actual coordinate unit. Never use the default DXF header itself as evidence that mine coordinates are inches or metres.")


class SclProgramInput(FunctionGetInput):
    program: list[dict[str, Any]] = Field(min_length=1, max_length=100,
        description='Data-only ordered calls: {id,command,args} OR {id,receiver:{ref:alias},method,args} OR {id,receiver:"documented_class",method,args}. Example: {id:"count",receiver:"sclDatabases",method:"SclCountItems",args:[]}. Args are scalars or {literal:scalar/list}, {out:new_alias}, {ref:alias}, {var:existing_alias}. Optional store_result:new_alias and expect:exact_scalar. Refs exist only within THIS program; resolve native objects afresh each call. An expect failure can follow a successful mutation: reconcile actual state before continuing.')
    sources: list[ParameterSource] = Field(min_length=1, max_length=20,
        description="Installed Content/Surpac/scl/ help citations naming every command/method, read with the exact SHA256. These admit names, not invented argument signatures.")
    expected_targets: list[dict[str, str]] | None = Field(default=None, max_length=20,
        description="For existing String geometry, supply fresh {layer,digest} targets. Native snapshots are checked under the writer lease BEFORE any program API call.")


class AppCatalogInput(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    query: str = Field(default='', max_length=120)
    limit: int = Field(default=8, ge=1, le=20)


class AppCallInput(FunctionGetInput):
    model_config = ConfigDict(extra='forbid', strict=True, allow_inf_nan=False)
    function_name: str = Field(min_length=1, max_length=120)
    script: str = Field(min_length=1, max_length=512)
    source_sha256: str = Field(pattern=r'^[0-9a-f]{64}$')
    parameters: dict[str, str | int | float | bool | list[str | int | float | bool]]
    database_definition: str | None = Field(default=None, max_length=1024,
        description='Exact selected staged/created DDB or SDB path, required for database apps. Actual native connection identity is checked before invoking.')


def register(mcp, root: Path, controls):
    service = NativeFunctionService(root, controls)

    @mcp.tool(name='surpac_app_catalog', annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False))
    async def app_catalog(params: AppCatalogInput) -> dict:
        """Find modern native GuidoApp entry points and literal setParam fields in the installed vendor scripts. This covers menus whose modern script bypasses obsolete legacy forms, such as survey network adjustment. Returns exact script/SHA and scalar/indexed parameter names. No vendor script is executed. Read the official workflow and native angle conventions before invocation."""
        return await asyncio.to_thread(service.app_catalog, **params.model_dump())

    @mcp.tool(name='surpac_app_call', annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=True, idempotentHint=False, openWorldHint=False))
    async def app_call(params: AppCallInput) -> dict:
        """Invoke a modern native application using a hash-pinned app_catalog declaration. Supply literal scalars; indexed fields accept lists expanded to name(0)..name(n-1). Read each field's native input format; do not infer it from a saved output format. Surpac2020 SURVEY NETWORK ADJUSTMENT accepts angles as ddd.mmss through this route, while its saved SNA stores radians. Select the actual staged database definition for database tasks. Reconcile function_get, observe/end controls, then independently verify native report/database outputs. No arbitrary Tcl, script sourcing, host input, remote connections or global configuration."""
        return public_record(await asyncio.to_thread(service.app_call, **params.model_dump()))

    @mcp.tool(name="surpac_scl_call", annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=True, idempotentHint=False, openWorldHint=False))
    async def scl_call(params: SclProgramInput) -> dict:
        """Compose documented native SCL APIs without prewritten per-function macros. Read exact installed API help and supply SHA-bound citations. Refs/out/var/store_result are scoped to this ONE program; re-resolve objects in every later call. For existing String edits pass expected_targets and use expect on resolved layer/string IDs before writes. Stops on an actual API error or expect mismatch and preserves partial step receipts. Poll the SAME ID with function_get, observe/end controls, verify native objects and save/reopen. API success does not prove the requested geological result. Database access requires a staged local copy. No arbitrary Tcl/scripts, global settings, external connections or physical input; selectors use function_open coordinate tables."""
        return public_record(await asyncio.to_thread(service.scl_call, **params.model_dump()))

    @mcp.tool(name="surpac_session_stage_inputs", annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=False))
    async def stage_inputs(params: WorkspaceInput) -> dict:
        """Copy explicitly selected, SHA-bound data into this owned Surpac session. Preserve selected relative cache/material/image paths; no recursive scan. DTM keeps its original filename and same-named STR. Local Access pairs relocate copied connection headers with explicit DDB encoding. Optional dxf_coordinate_unit plus dxf_unit_evidence declares the known coordinate unit in a new ASCII DXF copy without scaling XYZ; original bytes remain unchanged. Use returned native paths and fingerprints. Scripts, global settings and remote connections are excluded. Staging does not validate a native import; reopen and read actual results."""
        return public_record(await asyncio.to_thread(service.stage_inputs, **params.model_dump()))

    @mcp.tool(name="surpac_function_catalog", annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False))
    async def catalog(params: CatalogInput) -> dict:
        """Discover installed native functions, fields, choices, bounds, table columns and common graphical-input tables. Use query='form:stope' to find installed composite form citations; pass a matching citation as parameter_source with an exact command to inspect its literal fields, including included parameter panels. A form citation adds data definitions only, never command authority. Missing canonical names need pinned installed command_source. Database functions require a staged local DDB/MDB. No Tcl evaluation, executable scripts or global settings. Discovery is not execution proof."""
        values = params.model_dump()
        if values['command_source'] is None:
            values.pop('command_source')
        return await asyncio.to_thread(service.catalog, **values)

    @mcp.tool(name="surpac_function_open", annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=True, idempotentHint=False, openWorldHint=False))
    async def open_function(params: FunctionOpenInput) -> dict:
        """Invoke a discovered native function on an owned Java-enabled work copy. forms supports repeated field maps; parameter_source accepts installed help or a Forms/name.tcl declaration citation. Use catalog with the same citation to discover exact form ID, fields and table columns. Composite forms are read without running their callbacks. Begin unfamiliar forms in interactive mode with explicit values and inspect the actual window. apply submits supplied values without mouse input; omitted forms stay interactive. Reconcile function_get, finish controls and verify native readback/save/reopen. Return0 alone is not output proof. No arbitrary Tcl/shell, host input or global changes. UNKNOWN may have effects; never replay."""
        values = params.model_dump()
        if values['command_source'] is None:
            values.pop('command_source')
        return public_record(await asyncio.to_thread(service.open, **values))

    @mcp.tool(name="surpac_function_get", annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=False))
    async def get_function(params: FunctionGetInput) -> dict:
        """Reconcile the original native function and independent receipt without resending. Includes changed top-level engineering/PNG file paths/bytes/SHA in the owned working copy. View a returned PNG with surpac_read_image_artifact and its SHA. File change metadata is not native reopening or geological proof. RETURNED_OK is only native return0; validate artifacts separately. RETURNED_ERROR_OR_CANCELLED includes cancellation. Observe and finish pending forms before ending controls."""
        return public_record(await asyncio.to_thread(service.get, params.session_id, params.command_id))

    return service
