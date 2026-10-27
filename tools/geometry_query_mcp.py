"""Source-bound geometric addressing without graphics input or selection state."""
from __future__ import annotations

import asyncio
from typing import Annotated, Literal

from mcp.types import ToolAnnotations
from pydantic import BaseModel, ConfigDict, Field, model_validator

from surpac_bridge.geometry_query import query_session_geometry


Coordinate = Annotated[float, Field(allow_inf_nan=False)]
DescriptionKey = Annotated[str, Field(pattern=r"^d(?:[1-9]|[1-9][0-9]|100)$")]


class StrictInput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Bounds(StrictInput):
    min: list[Coordinate] = Field(min_length=3, max_length=3)
    max: list[Coordinate] = Field(min_length=3, max_length=3)

    @model_validator(mode="after")
    def ordered(self):
        if any(a > b for a, b in zip(self.min, self.max)):
            raise ValueError("Bounding-box minima must not exceed maxima")
        return self


class Near(StrictInput):
    position: list[Coordinate] = Field(min_length=3, max_length=3)
    radius: Coordinate = Field(ge=0)


class GeometryQueryInput(StrictInput):
    session_id: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{0,79}$")
    layer: str = Field(min_length=1, max_length=120)
    kind: Literal["point", "segment", "string"] = "point"
    string_ids: list[Annotated[int, Field(ge=1)]] | None = Field(default=None, max_length=200)
    segment_index: int | None = Field(default=None, ge=0)
    bbox: Bounds | None = None
    near: Near | None = None
    descriptions: dict[DescriptionKey, Annotated[str, Field(max_length=512)]] | None = Field(default=None, max_length=100)
    offset: int = Field(default=0, ge=0)
    limit: int = Field(default=20, ge=1, le=200)
    expect_count: int | None = Field(default=None, ge=0)
    expected_digest: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")

    @model_validator(mode="after")
    def page_is_bound(self):
        if self.offset and self.expected_digest is None:
            raise ValueError("Later pages require expected_digest from the first page; re-query after an edit")
        return self


def perform_query(params: GeometryQueryInput, sessions) -> dict:
    return query_session_geometry(params.model_dump(exclude_none=True), sessions)


def register(mcp, sessions):
    @mcp.tool(name="surpac_query_geometry", annotations=ToolAnnotations(
        readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False))
    async def query(params: GeometryQueryInput) -> dict:
        """Find real String points, segments or strings by native ID, XYZ box, 3D proximity and/or exact D1-D100 values. Reads all native geometry, returns a bounded page and a fresh edit target digest. Filters are combined with AND; expect_count checks the complete match count before pagination. Point indices are SEGMENT-LOCAL and can be used with move/insert/remove together with string_id and segment_index. Later pages require the first digest. This addresses objects without moving the mouse or changing native selection/highlight. Use declared project coordinate units; it does not georeference data or inspect DTM triangles."""
        return await asyncio.to_thread(perform_query, params, sessions)

