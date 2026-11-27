"""Generic Surpac GUI tools with inline image feedback for existing Agent chats."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Annotated, Literal

from mcp.server.fastmcp import Image
from mcp.server.fastmcp.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import BaseModel, ConfigDict, Field

from surpac_bridge.gui_control import GuiService


class SessionInput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    session_id: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{0,79}$")


class WindowInput(SessionInput):
    window_id: int = Field(gt=0, description="Exact hwnd returned by this session's GUI tools, never a guessed window")


class ObserveInput(SessionInput):
    window_id: int | None = Field(default=None, gt=0)


class ActionBase(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Click(ActionBase):
    kind: Literal["click"]
    x: int = Field(ge=0)
    y: int = Field(ge=0)
    button: Literal["left", "right", "middle"] = "left"
    count: Literal[1, 2] = 1


class Move(ActionBase):
    kind: Literal["move"]
    x: int = Field(ge=0)
    y: int = Field(ge=0)


class Text(ActionBase):
    kind: Literal["type_text"]
    text: str = Field(min_length=1, max_length=1000, description="Literal text in the currently observed focused field; key chords are separate actions")


class Key(ActionBase):
    kind: Literal["key"]
    key: str = Field(min_length=1, max_length=45, description="One named key or chord, e.g. ENTER, ESC, TAB, CTRL+A, CTRL+C. No Windows key or app-switch shortcuts")


class Scroll(Move):
    kind: Literal["scroll"]
    steps: int = Field(ge=-15, le=15)


class Drag(Move):
    kind: Literal["drag"]
    to_x: int = Field(ge=0)
    to_y: int = Field(ge=0)


class ActInput(SessionInput):
    observation_id: str = Field(pattern=r"^[0-9a-f]{32}$", description="Unconsumed observation of the exact window; coordinates use its displayed image pixels")
    command_id: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$", description="One new ID per intended input. Reuse the same ID only to reconcile, never to repeat a click")
    action: Annotated[Click | Move | Text | Key | Scroll | Drag, Field(discriminator="kind")]


class GetInput(SessionInput):
    command_id: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")


class EndInput(SessionInput):
    observation_id: str | None = Field(default=None, pattern=r"^[0-9a-f]{32}$", description="REQUIRED for a live session: call observe after the function returns and pass that final idle observation_id. Omit only after this exact owned process has exited.")


def register(mcp, root: Path, service=None):
    service = service or GuiService(root)

    def content(value):
        output = [json.dumps(value, ensure_ascii=False, allow_nan=False)]
        observation = value.get("observation", value)
        if not value.get("replayed") and isinstance(observation, dict) and observation.get("image"):
            path = (Path(root) / observation["image"]["path"]).resolve()
            if not path.is_relative_to(Path(root).resolve() / "runs/gui"):
                raise ValueError("Screenshot artifact escaped GUI evidence directory")
            output.append(Image(path=path))
        return output

    async def call(method, params, *, images=False):
        try:
            value = await asyncio.to_thread(method, **params.model_dump())
            return content(value) if images else value
        except (ValueError, OSError, KeyError) as error:
            raise ToolError(str(error)) from error

    write = ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=False)
    destructive = ToolAnnotations(readOnlyHint=False, destructiveHint=True, idempotentHint=False, openWorldHint=False)
    read = ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False)

    @mcp.tool(name="surpac_ui_begin", annotations=write)
    async def begin(params: SessionInput) -> dict:
        """Begin generic native GUI control of an owned Surpac work copy inside the configured isolated Windows worker. Host mouse/keyboard input is refused; no silent host fallback. Pauses our other native writers until ui_end. Returns actual PID-bound windows and worker generation. Provider setup/reconnect is separate and may affect host focus. GUI is not a filesystem sandbox; preserve originals and work only on copies."""
        return await call(service.begin, params)

    @mcp.tool(name="surpac_ui_observe", annotations=write)
    async def observe(params: ObserveInput):
        """See this Surpac window: returns inline screenshot, bounded Win32 controls, window identity and an observation_id. Use for unwrapped functions, menus, dialogs and viewport picking. Coordinates are displayed image pixels. Each observation is single-use for input and expires after120s. Weak controls require a vision-capable model; do not guess unseen UI."""
        return await call(service.observe, params, images=True)

    @mcp.tool(name="surpac_ui_focus", annotations=destructive)
    async def focus(params: WindowInput):
        """Bring an exact returned Surpac window to the foreground and return a fresh screenshot. Explicit foreground action; never switches to Codex, DSH, terminals or unrelated apps. Use before input if this window is not foreground."""
        return await call(service.focus, params, images=True)

    @mcp.tool(name="surpac_ui_act", annotations=destructive)
    async def act(params: ActInput):
        """Perform ONE screenshot-grounded Surpac click, literal text entry, key chord, scroll, move or drag, then return new visual feedback. No per-function macro is required. Rechecks PID generation, window bounds, focus and occlusion. INPUT_SENT proves delivery only; inspect next UI and verify artifacts. On unknown outcome inspect same command_id and observe; never blind-resend. No shell, arbitrary Tcl or app-switch actions."""
        return await call(service.act, params, images=True)

    @mcp.tool(name="surpac_ui_get_action", annotations=read)
    async def get_action(params: GetInput) -> dict:
        """Read the persisted receipt for the same GUI input without sending any input. An archived screenshot or INPUT_SENT is not current task success. Reobserve before further actions."""
        return await call(service.get_action, params)

    @mcp.tool(name="surpac_ui_end", annotations=destructive)
    async def end(params: EndInput) -> dict:
        """Release this GUI coordination lease after ending native selections/forms and observing idle UI, or after normally closing its owned process. Does not cancel native functions, undo or certify work. Resume native object/file readback with fresh digests. Never delete another lock to force release."""
        return await call(service.end, params)

    return service
