# Edit from a Surpac view

Surpac Agent can address String vertices in a native orthographic screenshot and
use that address to edit a point or translate its Segment. Surpac creates the
candidate, exports it and reopens the saved STR. No physical cursor, foreground
window or Sandbox is involved.

You can ask your Agent:

> Open a working copy of this interpretation. Move the vertex marked B to the
> right in the current view, keeping Z fixed. Keep the original and save a new
> editable STR. Check its coordinates and descriptions after reopening it.

The Agent resolves the target and asks for a distance or position if the request
does not establish one. Screen pixels refer to the original native image, not a
resized chat preview. Absent physical units remain unknown.

## Tool sequence

1. Open the selected source copy and read `surpac_get_object_state`.
2. Set an orthographic view with `surpac_set_view`. Show the intended layer and
   handle other visible layers explicitly.
3. Call `surpac_capture_view` with a new command ID, `layer` and its fresh
   `expected_digest`. Native geometry is checked before and after rendering.
4. Call `surpac_query_view_vertices` with that target, capture ID, image SHA256
   and original-image pixel. Check `candidates`, `total_hits`, `truncated` and
   `ambiguous`; overlapping vertices retain separate identities.
5. Use `surpac_preview_change` with `drag_point_in_view` or
   `drag_segment_in_view`. Supply the chosen String/Segment/Point identity, the
   same capture proof, destination `end_pixel` and constraint: `VIEW_PLANE`,
   `X`, `Y`, `Z`, `XY`, `YZ` or `XZ`. A Segment uses that point as its anchor.
6. Inspect the candidate and returned `view_drag`, then call
   `surpac_apply_change` and `surpac_save_copy`. Deliver its actual saved-file
   reopen result and artifact path.

An axis-constrained drag follows that axis's projection. `end_pixel_actual` and
`screen_residual_pixels` describe a destination component the constraint cannot
achieve. An edge-on axis or plane requires another view or explicit XYZ.

## Preservation and recovery

The original file and layer remain available. The editor shares the existing
native command journal, digest checks, candidate/apply checks and saved-file
reopen verification. An identical command ID returns its original receipt. A
different request cannot reuse that ID. Reconcile uncertain writes before retry.

The save receipt includes `persistence`: its error and tolerance are in project
coordinate units. Use `reopened.geometry` for the coordinates actually stored.
Native ASCII export can round coordinates; `native_reopen_verified` means the
declared tolerance and attribute checks passed, while
`exact_coordinate_roundtrip` separately states whether coordinates were exact.
Do not describe a nonzero rounding error as a lossless coordinate roundtrip.

Locked coordinates and D1–D100 remain unchanged. Moving a closed Segment's first
or last vertex updates both closing coordinates while retaining each record's
descriptions. Segment translation preserves vertex order and shape.

The query addresses geometry in the named layer; it does not change interactive
selection/highlight or evaluate other-layer occlusion and clipping. DTM triangle
queries use the separate ray tools. Perspective images are rejected in this
revision.

## Implementation and sources

The view comes from installed Surpac 2020 `SclViewport viewToWorld`, native
camera and pixel dimensions. A projected basis converts screen displacement to
constrained XYZ. The existing native writer/readback supplies the editable
result; private binary addresses and synthesized mouse events are not used.

[FreeCAD MCP's execution documentation](https://github.com/neka-nat/freecad-mcp/blob/main/docs/execution.md)
separates native document execution, background jobs and headless geometry, and
explains why a returned timeout can leave an operation running. This bridge
likewise keeps the original command ID for reconciliation.

[Rhino's troubleshooting guide](https://mcneel.github.io/RhinoAI/docs/troubleshooting/)
identifies wrong windows and hidden layers as causes of apparently missing
results. Here an image address belongs to a specific session, layer, geometry
digest and capture, rather than the global desktop.

A [FreeCAD AI user report](https://github.com/ghbalf/freecad-ai/issues/17)
describes apparent loss of editable history, including a later multi-step case.
The thread includes a maintainer's AI-authored diagnosis; it has not been
independently reproduced here. Native save/reopen checks address the relevant
product requirement instead of accepting an image alone.
