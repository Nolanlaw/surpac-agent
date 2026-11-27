"""Host MCP controller. Native execution only in the prepared isolated Windows worker."""
from __future__ import annotations

import asyncio
import base64
from contextlib import asynccontextmanager
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sys
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "tools"), str(ROOT / "src"), str(ROOT)]
from mcp.server.fastmcp import FastMCP
from mcp.types import CallToolResult, TextContent, Tool, ToolAnnotations
from surpac_bridge import PRODUCT_VERSION
from surpac_bridge.commit_boundary import NOT_SUBMITTED, OUTCOME_UNKNOWN, atomic_write_json
from surpac_bridge.isolated_executor import execution_status, inside, load_controller
from surpac_bridge.isolated_transport import IsolatedConnection, ExecutionUnavailable
from surpac_bridge.guest_worker import TOOLS as GUEST_TOOLS

# In the source repository the portable worker has a different filename from
# the historical development server. The bundle retains the portable filename.
import product_mcp_server as catalog


def result(value, *, error=False):
    return CallToolResult(isError=error, structuredContent=value,
        content=[TextContent(type="text", text=json.dumps(value, ensure_ascii=False, allow_nan=False))])


def verify_guest_images(root, returned):
    """Decode actual selected files here; guest startup needs no Pillow DLL."""
    images = [part for part in returned.content if part.type == "image"]
    if returned.isError or not images:
        return
    if len(images) != 1 or images[0].mimeType != "image/png":
        raise ValueError("Expected one source-bound guest PNG")
    value = returned.structuredContent or {}
    metadata = value.get("observation", value).get("image", {})
    artifact = metadata.get("artifact", metadata.get("path"))
    if not artifact or not metadata.get("sha256"):
        raise ValueError("Guest image lacks its selected artifact and SHA256")
    from surpac_bridge.image_artifacts import MAX_FILE_BYTES, read_png
    if len(images[0].data) > 4 * ((MAX_FILE_BYTES + 2) // 3):
        raise ValueError("Guest PNG transport exceeds the image size limit")
    confirmed, pixels = read_png(inside(root, "isolated/worker"), artifact, metadata["sha256"])
    if base64.b64decode(images[0].data, validate=True) != pixels:
        raise ValueError("Guest image bytes differ from the selected artifact")
    if any(metadata.get(key, confirmed[key]) != confirmed[key] for key in ("width", "height")):
        raise ValueError("Guest image dimensions differ from its decoded pixels")


def receipt_result(returned):
    summary = returned.model_dump(mode='json', exclude={'content'}, exclude_none=True)
    summary['content'] = []
    for part in returned.content:
        if part.type == 'image':
            data = base64.b64decode(part.data, validate=True)
            summary['content'].append(dict(mimeType=part.mimeType, bytes=len(data), sha256=hashlib.sha256(data).hexdigest()))
        else:
            summary['content'].append(part.model_dump(mode='json', exclude_none=True))
    return summary


def forwarded_tool(tool):
    tool = tool.model_copy(deep=True)
    if tool.annotations is not None and tool.annotations.readOnlyHint is False:
        # Every controller call creates a new receipt, even if the guest
        # returns an existing native command or the staging layer reuses files.
        tool.annotations.idempotentHint = False
    return tool


class ControllerMCP(FastMCP):
    def __init__(self, root: Path, native_catalog=catalog, connection=None):
        self.root = root
        self.catalog = native_catalog
        self.connection = connection or IsolatedConnection(root)

        @asynccontextmanager
        async def lifespan(server):
            try:
                yield {}
            finally:
                await self.connection.close()

        super().__init__("surpac_agent", lifespan=lifespan, instructions=catalog.INSTRUCTIONS + "\n"
            "This is the isolated controller. Call surpac_get_execution_status before native tasks. "
            "This private controller is used only for explicitly requested isolated GUI work. Its forwarded native tools operate on guest copies, separate from the default host-native context. "
            "Stage explicitly selected host inputs with surpac_stage_inputs. Outputs are in this installation's isolated/worker/runs. "
            "Setup/reconnect is a separate operator action and can briefly affect focus. Do not request it silently during work. "
            "After connection loss reconcile existing IDs; never replay a write or assume a saved native file exists.")
        @self.resource("surpac://workflow", mime_type="text/markdown")
        def workflow():
            return self.instructions

    async def list_tools(self):
        listed = await self.catalog.mcp.list_tools()
        # Heavy data/model tasks stay on the host-native route. Do not advertise
        # them on the private guest controller and fail after submission.
        listed = [forwarded_tool(tool) for tool in listed if tool.name in GUEST_TOOLS | {"surpac_stage_inputs"}]
        return listed + [Tool(name="surpac_get_execution_status",
            description="Inspect the isolated worker without starting or reconnecting Sandbox, moving host focus, or opening Surpac. Does not prove native module availability.",
            inputSchema={"type": "object", "properties": {}, "additionalProperties": False},
            annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False))]

    async def call_tool(self, name, arguments):
        arguments = arguments or {}
        if name == "surpac_get_execution_status":
            if arguments:
                return result(dict(state="NOT_SUBMITTED", reason="This tool accepts no arguments"), error=True)
            status = await asyncio.to_thread(execution_status, self.root)
            return result(dict(status, connection=self.connection.state, connection_error=self.connection.error))
        if name not in GUEST_TOOLS | {"surpac_stage_inputs"}:
            return result(dict(state="NOT_SUBMITTED", reason="Use the host-native route for this operation; inspect the current guest catalog"), error=True)
        tool = self.catalog.mcp._tool_manager.get_tool(name)
        if tool is None:
            return result(dict(state="NOT_SUBMITTED", reason="Unknown tool; inspect the current catalog"), error=True)
        try:
            arguments = tool.fn_metadata.arg_model.model_validate(arguments).model_dump(mode="json")
        except Exception as error:
            return result(dict(state="NOT_SUBMITTED", reason=str(error)), error=True)
        if name == "surpac_get_capabilities":
            return result(dict(product="Surpac Agent", version=PRODUCT_VERSION, mode="isolated_controller",
                target="Surpac 2020 Windows x64", native_tools="Prepared isolated worker only",
                generic_window_tools="Observe, focus, click, drag, scroll, literal text and allowlisted keys in the guest",
                tool_count=len(await self.list_tools()), host_input_enabled=False,
                execution=await asyncio.to_thread(execution_status, self.root),
                licence_and_modules="NOT_VERIFIED_IN_GUEST", expert_feature_coverage="NOT_ALL_SURPAC_FUNCTIONS_VERIFIED",
                next="Inspect status, stage selected files, then compose the advertised tools. Missing professional data remain missing."))
        call_id = uuid4().hex
        ledger = self.root / "runs" / "isolated-calls"
        if not ledger.resolve().is_relative_to(self.root.resolve() / "runs"):
            return result(dict(state="NOT_SUBMITTED", reason="Receipt directory redirected outside installation"), error=True)
        ledger.mkdir(parents=True, exist_ok=True)
        receipt = ledger / (call_id + ".json")
        record = dict(schema="surpac-isolated-call/v1", call_id=call_id, tool=name,
            arguments=arguments, started_at=datetime.now(timezone.utc).isoformat(), state="NOT_SUBMITTED")
        atomic_write_json(receipt, record)
        try:
            if name == "surpac_stage_inputs":
                config = await asyncio.to_thread(load_controller, self.root)
                params = self.catalog.StageInput.model_validate(arguments["params"])
                value = await asyncio.to_thread(self.catalog.stage_files, params, config["worker"])
                returned = result(dict(value, host_worker_root=str(config["worker"])))
            else:
                record["state"] = "SUBMITTING"
                atomic_write_json(receipt, record)
                returned = await self.connection.call(name, arguments)
                await asyncio.to_thread(verify_guest_images, self.root, returned)
            record.update(state="RETURNED", result=receipt_result(returned))
            return returned
        except ExecutionUnavailable as error:
            record.update(state=error.state, reason=str(error))
            return result(dict(state=error.state, reason=str(error), receipt=str(receipt),
                next="Preserve existing native run/command IDs. Inspect status and reconcile those IDs before retrying any uncertain write."), error=True)
        except asyncio.CancelledError as error:
            state = getattr(error, 'state', OUTCOME_UNKNOWN)
            reason = ('Caller cancelled before guest dispatch' if state == NOT_SUBMITTED else
                      'Caller stopped waiting after dispatch may have begun. Reconcile the original command IDs.')
            record.update(state=state, reason=reason)
            raise
        except Exception as error:
            record.update(state="NOT_SUBMITTED" if name == "surpac_stage_inputs" else "OUTCOME_UNKNOWN", reason=str(error))
            return result(dict(state=record["state"], reason=str(error), receipt=str(receipt)), error=True)
        finally:
            record["completed_at"] = datetime.now(timezone.utc).isoformat()
            atomic_write_json(receipt, record)


mcp = ControllerMCP(ROOT)

if __name__ == "__main__":
    mcp.run(transport="stdio")
