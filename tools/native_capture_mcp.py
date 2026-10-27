"""Native viewport pixels and selected image artifacts for the existing Agent chat."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path

from mcp.server.fastmcp import Image
from mcp.server.fastmcp.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import BaseModel, ConfigDict, Field

from session_mcp_tools import CommandInput
from surpac_bridge.image_artifacts import read_png


class ImageArtifactInput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    artifact: str = Field(min_length=1, max_length=512)
    expected_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


def image_content(root, metadata, record):
    confirmed, pixels = read_png(root, metadata["artifact"], metadata["sha256"])
    return [json.dumps(dict(record, image=confirmed), ensure_ascii=False, allow_nan=False), Image(data=pixels, format="png")]


def register(mcp, root: Path, sessions):
    @mcp.tool(name="surpac_capture_view", annotations=ToolAnnotations(
        readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=False))
    async def capture(params: CommandInput):
        """See the actual active Surpac 3D viewport as inline native PNG, with source hash, pixel dimensions and viewport-plane framing. Camera fields alone omit orthographic zoom; compare framing.world_width/world_height and actual images. Plane coordinates are not surface intersections. Uses documented GIF DUMP in an owned work-copy session without Java forms, focus, physical input or Sandbox. Creates an immutable command image without editing geometry. New command_id means new pixels; the same ID returns the original snapshot. Does not show dialogs or enable host input. Reconcile unknown outcomes before another capture."""
        try:
            result = await asyncio.to_thread(sessions.get(params.session_id).capture_view, params.command_id)
            if result.get("state") != "SUCCEEDED":
                return [json.dumps(result, ensure_ascii=False, allow_nan=False)]
            public = {key: result[key] for key in ("command_id", "session_id", "state", "recorded_at", "viewport", "observation_scope", "geometry_modified") if key in result}
            return await asyncio.to_thread(image_content, root, result["image"], public)
        except (ValueError, OSError) as error:
            raise ToolError(str(error)) from error

    @mcp.tool(name="surpac_read_image_artifact", annotations=ToolAnnotations(
        readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False))
    async def read(params: ImageArtifactInput):
        """View one already generated PNG under project runs/ or deliverables/ using its exact SHA256. Returns the unchanged actual image and dimensions; no reconstruction, resizing, capture or application input. Supports native graph/map/image outputs from composed workflows. Maximum3MiB, axis4096 and16million pixels; other formats, animation, corruption and escaped paths are rejected. Old pixels are an artifact snapshot, not the current desktop or an actionable GUI observation."""
        try:
            return await asyncio.to_thread(image_content, root,
                {"artifact": params.artifact, "sha256": params.expected_sha256}, {"scope": "SELECTED_IMAGE_ARTIFACT"})
        except (ValueError, OSError) as error:
            raise ToolError(str(error)) from error
