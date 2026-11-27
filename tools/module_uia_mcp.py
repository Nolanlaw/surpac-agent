"""Windows UIA for owned native module windows, sharing the existing control lease."""
import asyncio
from pathlib import Path
from mcp.types import ToolAnnotations
from surpac_bridge.module_uia import ModuleControlService
from java_controls_mcp import ObserveInput, ActInput, WindowCaptureInput


def register(mcp, root: Path):
    service = ModuleControlService(root)

    @mcp.tool(name='surpac_module_observe', annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=False))
    async def observe(params: ObserveInput) -> dict:
        """Read real WPF/Win32 module controls of the exact owned Surpac and its verified direct ServiceController child on their private desktop. Uses Windows UI Automation, not Java or a physical cursor. Acquire/reuse controls_begin or a pending native-function lease. Returns actual runtime-bound nodes, enabled actions and editable values; password values are omitted. Select a current window_id when asked. Shared observations expire and are one-use."""
        return await asyncio.to_thread(service.observe, **params.model_dump())

    @mcp.tool(name='surpac_module_act', annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=True, idempotentHint=True, openWorldHint=False))
    async def act(params: ActInput) -> dict:
        """Invoke an advertised UIA click/expand/collapse, set an editable nonpassword value, or normally close an observed root module window. Requires a fresh module observation; verifies node runtime ID and process generation. Focus is limited to a verified component on the non-input private desktop, to commit native fields; no host foreground, coordinates, physical input or global settings. Paths remain in the owned copy. UNKNOWN can mean a modal dialog opened: observe and reconcile the same command using controls_get_action, never resend. After native function returns, use Java controls_observe/end to release the shared lease, then verify saved outputs."""
        return await asyncio.to_thread(service.act, **params.model_dump())

    @mcp.tool(name='surpac_module_capture', annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=False))
    async def capture(params: WindowCaptureInput) -> dict:
        """Capture the selected verified owned WPF/Win32 module window with PrintWindow, preserving the host desktop and cursor. Returns actual PNG artifact and SHA; use read_image_artifact to view it. Pixels do not replace a fresh actionable UIA observation, and custom renderer regions may need native export."""
        return await asyncio.to_thread(service.capture, **params.model_dump())
    return service
