"""Agent-facing discovery and asynchronous native form access."""
import asyncio
from pathlib import Path
from typing import Literal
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
    rows: list[list[str | int | float]] = Field(max_length=10000)


NativeFields = dict[str, str | int | float | NativeTable]


def public_record(value):
    """Keep process ports/fingerprints and executor bookkeeping in local receipts."""
    return {k: v for k, v in value.items() if k not in {"identity", "executor_pid", "macro_sha256", "owned_cwd", "before_files"}}


class CatalogInput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    query: str = Field(default="", max_length=120)
    limit: int = Field(default=8, ge=1, le=20)
    offset: int = Field(default=0, ge=0)
    expected_catalog_sha256: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$",
        description="Required after the first page; use the first response's catalog_sha256")
    parameter_source: ParameterSource | None = Field(default=None,
        description="For an exact function query, derive structured parameter definitions from this installed help citation.")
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
        description="Top-level literal parameters or {columns,rows} tables, declared by the exact official parameter_source.")
    parameter_source: ParameterSource | None = None
    command_source: ParameterSource | None = Field(default=None,
        description="The same hash-pinned installed help command citation used in catalog. Required again when the command is absent from legacy registries. Does not enable scripts or global settings.")
    mode: Literal["interactive", "apply"] = Field(default="interactive",
        description="apply submits explicit supplied data without mouse input; omitted known forms remain interactive. Native results still need readback.")


def register(mcp, root: Path, controls):
    service = NativeFunctionService(root, controls)

    @mcp.tool(name="surpac_function_catalog", annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False))
    async def catalog(params: CatalogInput) -> dict:
        """Discover installed native functions, form fields, literal choices, bounds and table columns. If a canonical command is absent from legacy defaults/menus, supply command_source={document_id,source_sha256} from installed help that explicitly names the exact command. That grants the name only; use actual interactive forms for undeclared fields. Exact SclFunction examples may separately add parameter_source. No Tcl evaluation. Metadata is not execution or licence proof. Global settings/scripts/database routes remain excluded."""
        values = params.model_dump()
        if values['command_source'] is None:
            values.pop('command_source')
        return await asyncio.to_thread(service.catalog, **values)

    @mcp.tool(name="surpac_function_open", annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=False))
    async def open_function(params: FunctionOpenInput) -> dict:
        """Invoke a discovered native function on an owned Java-enabled work copy. forms supports ordered repeated field maps; parameters supports literal scalar/table data pinned to parameter_source from official help. Use catalog with the same source to discover exact table columns. mode=apply submits supplied values without mouse input; omitted known forms remain interactive. Reconcile function_get before controls_end and native readback/save/reopen. SUBMITTED/return0 alone is not output proof. No arbitrary Tcl/shell, host input or global changes. UNKNOWN may have effects; never replay."""
        values = params.model_dump()
        if values['command_source'] is None:
            values.pop('command_source')
        return public_record(await asyncio.to_thread(service.open, **values))

    @mcp.tool(name="surpac_function_get", annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False))
    async def get_function(params: FunctionGetInput) -> dict:
        """Reconcile the original native function and independent receipt without resending. Includes changed top-level engineering/PNG file paths/bytes/SHA in the owned working copy. View a returned PNG with surpac_read_image_artifact and its SHA. File change metadata is not native reopening or geological proof. RETURNED_OK is only native return0; validate artifacts separately. RETURNED_ERROR_OR_CANCELLED includes cancellation. Observe and finish pending forms before ending controls."""
        return public_record(await asyncio.to_thread(service.get, params.session_id, params.command_id))

    return service
