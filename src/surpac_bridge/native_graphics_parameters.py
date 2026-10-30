"""Literal SclFunction graphical input; no OS input or executable client text.

The shared interaction groups are present in shipped tutorials and the 2020
native parameter reader. Entity references are resolved under the function's
exclusive control lease before its native call, rather than using cached XYZ.
"""
from __future__ import annotations

import math
import re

from .native_parameters import literal_scalar

XYZ = ("objectx", "objecty", "objectz")
REF = ("layer", "digest", "string_id", "segment_index", "point_index")
DELTA = ("dx", "dy", "dz")
OPTIONS = {"snap_mode", "snap_projection"}
WINDOW_XYZ = tuple(axis + end for end in ("1", "2") for axis in XYZ)
WINDOW_XY = ("winx1", "winy1", "winx2", "winy2")
KINDS = {"select_point", "digitise_point", "window_drag", "world_drag", "select_triangle"}


def describe_graphics_parameters():
    return dict(input="parameters.<kind> = {columns: [...], rows: [[...], ...]}",
        entity_reference_columns=list(REF),
        optional_columns={"snap_mode": ["off", "on"], "snap_projection": ["off", "on"]},
        kinds={"select_point": [list(REF), list(XYZ)],
               "digitise_point": [list(XYZ)],
               "window_drag": [list(WINDOW_XYZ), list(WINDOW_XY)],
               "world_drag": [list(REF + DELTA), list(XYZ + DELTA)],
               "select_triangle": [list(XYZ)]},
        coordinates="PROJECT_UNITS; window coordinates are native normalised coordinates, not desktop pixels. window_drag endpoints follow the session's native window_in_method (e.g. centre to corner); do not assume two opposite corners or alter global preferences.",
        execution="Literal native interaction tables, no mouse/keyboard; reconcile the same command if a function requests further input",
        target_resolution="References are read from the named live String layer under the control lease; stale digest refuses before native function submission",
        selection="Prepare active working-layer visibility AND actual viewport framing that includes the target XYZ. Use the public set_view tool (preset is converted to native operation), then inspect capture_view framing/pixels. Function return is not proof of selected object or requested result. Read objects and save/reopen afterwards.",
        protocol_evidence="Installed Tcl tutorials and 2020 native parameter-reader analysis; verify each requested operation on its work copy")


def _number(value, name):
    if type(value) not in (int, float, str) or isinstance(value, str) and not value.strip():
        raise ValueError("A graphical " + name + " needs a finite number")
    try:
        number = float(value)
    except (ValueError, OverflowError) as exc:
        raise ValueError("A graphical " + name + " needs a finite number") from exc
    if not math.isfinite(number):
        raise ValueError("A graphical " + name + " needs a finite number")
    if name.startswith("win") and not -1 <= number <= 1:
        raise ValueError("Native window coordinates must be within -1..1, not desktop pixels")
    return number


class GraphicsParameters:
    def __init__(self, parameters):
        self.normal = dict(parameters or {})
        self.groups = {}
        self.requires_readback = False
        cells = 0
        for kind in sorted(KINDS & self.normal.keys()):
            table = self.normal.pop(kind)
            if not isinstance(table, dict) or set(table) != {"columns", "rows"}:
                raise ValueError("A graphical input needs exactly columns and rows")
            columns, rows = table["columns"], table["rows"]
            if (not isinstance(columns, list) or not columns or any(not isinstance(c, str) for c in columns)
                    or len(set(columns)) != len(columns) or len(columns) > 12):
                raise ValueError("Use unique supported graphical column names")
            names = set(columns)
            basic_names = names - OPTIONS
            reference = kind in {"select_point", "world_drag"} and basic_names == set(REF + (DELTA if kind == "world_drag" else ()))
            if not reference:
                allowed = ({frozenset(WINDOW_XYZ), frozenset(WINDOW_XY)} if kind == "window_drag" else
                    {frozenset(XYZ + DELTA)} if kind == "world_drag" else
                    {frozenset(XYZ), frozenset(("winx", "winy") + XYZ),
                     frozenset(("winx", "winy") + XYZ + ("snap_projection",))})
                if frozenset(basic_names) not in allowed:
                    raise ValueError("Unsupported graphical columns; use the common schema returned by function_catalog")
            if not isinstance(rows, list) or not 1 <= len(rows) <= 10000:
                raise ValueError("Provide 1..10000 explicit graphical rows")
            normalized = []
            for row in rows:
                if not isinstance(row, list) or len(row) != len(columns):
                    raise ValueError("Each graphical row must match its column count")
                cells += len(row)
                if cells > 100000:
                    raise ValueError("Split graphical input above 100000 cells")
                values = dict(zip(columns, row))
                if reference:
                    if (not isinstance(values["layer"], str) or not values["layer"] or len(values["layer"]) > 1023
                            or not isinstance(values["digest"], str) or not re.fullmatch(r"[0-9a-f]{64}", values["digest"])):
                        raise ValueError("Use an exact layer and fresh native object digest")
                    if any(type(values[k]) is not int or values[k] < (1 if k == "string_id" else 0)
                           for k in ("string_id", "segment_index", "point_index")):
                        raise ValueError("Use exact integer String/Segment/Point identities")
                for name, value in list(values.items()):
                    if name in REF and reference:
                        continue
                    if name in OPTIONS:
                        if value not in {"on", "off"}:
                            raise ValueError("Native snap options need on or off")
                    else:
                        values[name] = _number(value, name)
                normalized.append(values)
            self.groups[kind] = dict(reference=reference, rows=normalized)
            self.requires_readback |= reference

    def render(self, reader=None):
        lines, resolved, snapshots = [], [], {}
        for kind, group in self.groups.items():
            instances, columns = [], None
            for values in group["rows"]:
                values = dict(values)
                if group["reference"]:
                    if reader is None:
                        raise ValueError("Native entity references need an owned live object reader")
                    layer = values["layer"]
                    if layer not in snapshots:
                        snapshots[layer] = reader(layer)
                    snapshot = snapshots[layer]
                    if snapshot.get("layer") != layer or snapshot.get("digest") != values["digest"]:
                        raise ValueError("Stale graphical target; read the native object and plan a new command")
                    identity = {k: values[k] for k in ("string_id", "segment_index", "point_index")}
                    hits = [p for p in snapshot["geometry"] if all(p.get(k) == v for k, v in identity.items())]
                    if len(hits) != 1:
                        raise ValueError("Graphical point identity is missing or ambiguous in the live layer")
                    point = hits[0]
                    resolved.append(dict(kind=kind, layer=layer, digest=values["digest"], **identity,
                        xyz=[point[k] for k in "xyz"], resolution="BEFORE_NATIVE_FUNCTION_NOT_GUI_SELECTION"))
                    values = dict(zip(XYZ, (point[k] for k in "xyz")),
                                  **{k: values[k] for k in (*DELTA, *sorted(OPTIONS)) if k in values})
                if columns is None:
                    columns = list(values)
                instances.append("{" + " ".join('"' + literal_scalar(values[name]) + '"'
                                                for name in columns) + "}")
            # Use the shipped tutorial protocol exactly. Graphical input is a
            # table, not a repeating Guido form; form action sentinels change
            # native exhaustion behaviour and may leave the selector waiting.
            lines.append(kind + "=table {" + " ".join(columns) + "} {" + " ".join(instances) + "}")
        text = "\n".join(lines)
        if len(text.encode("utf8")) > 2 * 1024 * 1024:
            raise ValueError("Split graphical arguments above 2MiB")
        return text, resolved
