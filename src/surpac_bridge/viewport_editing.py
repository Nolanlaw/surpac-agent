"""Bind image-based geometry addresses to an unchanged native String snapshot."""
from __future__ import annotations

from .image_artifacts import read_png


def capture_context(manager, target, capture_command_id, expected_image_sha256):
    """Read a capture that explicitly observed this object before and after rendering.

    This is a geometry address in a saved view, not a claim about a GUI selection
    or visibility through other layers. The caller separately reads live geometry.
    """
    record = manager.get_command(capture_command_id)
    if (record.get("state") != "SUCCEEDED"
            or record.get("session_id") != manager.session_id
            or record.get("command_id") != capture_command_id
            or record.get("intent", {}).get("action") != "capture_view"):
        raise ValueError("Use a completed native capture from this session")
    reference = {key: target[key] for key in ("session_id", "layer", "digest")}
    if record.get("captured_object") != reference:
        raise ValueError("Capture is not bound to this object digest; capture again with layer and expected_digest")
    image = record.get("image", {})
    if image.get("sha256") != expected_image_sha256:
        raise ValueError("Captured image SHA256 differs; use the original capture receipt")
    expected_path = manager.directory / capture_command_id / "viewport.png"
    artifact = image.get("artifact")
    if not isinstance(artifact, str) or (manager.project / artifact).resolve() != expected_path.resolve():
        raise ValueError("Captured image path differs from its owning command")
    metadata, _ = read_png(manager.project, artifact, expected_image_sha256)
    return record["viewport"], [metadata["width"], metadata["height"]]


def query_view_vertices(manager, target, capture_command_id, expected_image_sha256,
                        pixel, *, tolerance_pixels=8.0, max_hits=20):
    from .viewport_geometry import pick_vertices

    if target.get("session_id") != manager.session_id:
        raise ValueError("Target belongs to another session")

    def read(directory):
        state = manager._object(target["layer"], directory)
        if state["digest"] != target["digest"]:
            raise ValueError("Stale geometry digest; read and capture the current object again")
        viewport, image_size = capture_context(manager, target, capture_command_id, expected_image_sha256)
        result = pick_vertices(state["geometry"], viewport, image_size, pixel,
                               tolerance_pixels=tolerance_pixels, max_hits=max_hits)
        return dict(result, target={key: state[key] for key in ("session_id", "layer", "digest")},
                    capture_command_id=capture_command_id, image_sha256=expected_image_sha256,
                    coordinate_units="PROJECT_UNITS", physical_input_used=False,
                    native_gui_selection_changed=False,
                    scope="Vertices of the named unchanged String layer projected into the bound capture",
                    visibility="OTHER_LAYER_OCCLUSION_AND_CLIPPING_NOT_TESTED")

    return manager.query(read)
