"""Versioned native object commands; original layers are never overwritten.

The injected native callable is shared by tests and the actual Tcl adapter.
This is object recovery, not a universal native Undo implementation.
"""
from __future__ import annotations

import copy
import csv
import hashlib
import io
import json
import math
import re
import os
import shutil
import threading
import time
import uuid
from pathlib import Path
from typing import Callable

from .datasets import write_json
from .native import digest, identifier
from .native_lock import acquire_native_lock, release_native_lock


def normalize_geometry(rows: list[dict]) -> list[dict]:
    result = []
    identities = set()
    for row in rows:
        item = {}
        for k in ("string_id", "segment_index", "point_index"):
            value = row[k]
            if isinstance(value, bool) or str(value) != str(int(value)):
                raise ValueError("Native point indices must be integers")
            item[k] = int(value)
        key = tuple(item.values())
        if key in identities or item["string_id"] < 1 or min(key[1:]) < 0:
            raise ValueError("Invalid or duplicate native point identity")
        identities.add(key)
        for axis in "xyz":
            value = float(row[axis])
            if not math.isfinite(value):
                raise ValueError("Non-finite native coordinate")
            item[axis] = value
        for key in row:
            if re.fullmatch(r'd\d+',str(key)) and not 1<=int(key[1:])<=100:
                raise ValueError('Description field outside supported D1-D100 layout')
        for index in range(1,101):
            k='d'+str(index)
            value = str(row.get(k, ""))
            if "\n" in value or "\r" in value:
                raise ValueError("Multiline native attributes are outside this STR adapter")
            if index<=3 or value:
                item[k] = value
        last=max(int(key[1:]) for key in item if re.fullmatch(r'd\d+',key))
        if len(','.join(item.get('d'+str(i),'') for i in range(1,last+1)))>512:
            raise ValueError('Surpac point descriptions exceed the documented 512-character limit')
        result.append(item)
    return result


def read_native_string(path: Path) -> list[dict]:
    """Separate attribute-aware parser; the historical P0 parser stays strict."""
    return parse_native_string(Path(path).read_text(encoding="gb18030"))


def parse_native_string(text: str) -> list[dict]:
    lines = text.splitlines()
    if len(lines) < 4:
        raise ValueError("Truncated native STR")
    segments, active, index, ended = {}, None, 0, False
    result = []
    for fields in csv.reader(io.StringIO('\n'.join(lines[2:])+'\n'), skipinitialspace=True):
        if not fields:
            continue
        if ended:
            raise ValueError("STR data after END")
        sid = int(fields[0])
        if sid == 0:
            active = None
            ended = any(s.strip().upper() == "END" for s in fields[1:])
            continue
        if len(fields) < 4 or any(x.strip() for x in fields[104:]):
            raise ValueError("Unsupported STR coordinate/attribute layout")
        if active != sid:
            segments[sid] = segments.get(sid, -1) + 1
            active, index = sid, 0
        attrs = fields[4:104]
        result.append(dict(string_id=sid, segment_index=segments[sid], point_index=index,
            x=float(fields[2]), y=float(fields[1]), z=float(fields[3]), **dict(zip(('d'+str(i) for i in range(1,101)), attrs))))
        index += 1
    if not ended:
        raise ValueError("Native STR has no END")
    return normalize_geometry(result)


def write_native_string(path: Path, rows: list[dict], description: str = "explicit interpretation candidate",
                        *, source_header: tuple[str, str] | None = None) -> None:
    rows = normalize_geometry(rows)
    description_count=max((int(key[1:]) for row in rows for key in row if re.fullmatch(r'd\d+',key)),default=3)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="gb18030", newline="") as stream:
        writer = csv.writer(stream, lineterminator="\n")
        if source_header is None:
            writer.writerow(["Companion working copy", "", description])
            writer.writerow([0, 0, 0, 0, 0, 0, 0])
        else:
            stream.write('\n'.join(source_header) + '\n')
        previous = None
        for row in rows:
            group = (row["string_id"], row["segment_index"])
            if previous is not None and previous != group:
                writer.writerow([0, 0, 0, 0])
            # Surpac 2020 consumes the leading delimiter of a bare empty D1
            # and shifts D2+ left. Its own STR writer emits a space for this
            # first empty description; subsequent empty fields stay empty.
            descriptions = [row.get('d'+str(i),'') for i in range(1,description_count+1)]
            if not descriptions[0]:
                descriptions[0] = " "
            writer.writerow([row["string_id"], row["y"], row["x"], row["z"],
                             *descriptions])
            previous = group
        writer.writerow([0, 0, 0, 0])
        writer.writerow([0, 0, 0, 0, "END"])


def geometry_digest(rows: list[dict]) -> str:
    return digest({"geometry": normalize_geometry(rows)})


def restore_descriptions(target_rows: list[dict], source_rows: list[dict]) -> tuple[list[dict], dict]:
    """Copy supplied descriptions only across unchanged ordered point identities.

    CAD importers may retain XYZ and line IDs while replacing descriptions with
    CAD layer labels. Never use nearest-neighbour matching or fill unmatched
    points. Source and target are explicit native snapshots, not inferred data.
    """
    target, source = normalize_geometry(target_rows), normalize_geometry(source_rows)
    if len(target) != len(source):
        raise ValueError("Description restore requires the same point count")
    changed, maximum = 0, 0.0
    for dst, src in zip(target, source):
        if any(dst[key] != src[key] for key in ("string_id", "segment_index", "point_index")):
            raise ValueError("Description restore requires identical ordered string/segment/point identities")
        maximum = max(maximum, *(abs(dst[axis] - src[axis]) for axis in "xyz"))
        if maximum > .001:
            raise ValueError("Description restore refuses changed XYZ; maximum tolerance is0.001 project units")
        for index in range(1,101):
            key = 'd'+str(index)
            value = src.get(key, '')
            changed += dst.get(key, '') != value
            dst[key] = value
    return normalize_geometry(target), dict(point_count=len(target), changed_description_fields=changed,
        ordered_identities_verified=True, max_xyz_difference_project_units=maximum,
        tolerance_project_units=.001, target_coordinates_retained=True,
        source="EXPLICIT_NATIVE_SNAPSHOT_D1_D100", observations_inferred=False)


def _drawing_descriptions(value: dict) -> dict:
    result = {key: str(item) for key, item in value.items() if re.fullmatch(r"d\d+", str(key))}
    for key, item in value.get("additional_descriptions", {}).items():
        if not re.fullmatch(r"d(?:[4-9]|[1-9][0-9]|100)", str(key)) or not isinstance(item, str):
            raise ValueError("Additional descriptions must be explicit string values in D4-D100")
        result[key] = item
    return result


def _is_closed_segment(rows: list[dict]) -> bool:
    # Closure is a distance test; relative tolerance would grow with map origin.
    return len(rows) >= 4 and all(math.isclose(rows[0][axis], rows[-1][axis],
        rel_tol=0.0, abs_tol=1e-4) for axis in "xyz")


def build_drawing_rows(
    polylines: list[dict] | None = None,
    points: list[dict] | None = None,
    rows: list[dict] | None = None,
    geometry_label: str = "USER_SUPPLIED_GEOMETRY",
) -> list[dict]:
    """Build normalized native geometry rows from CAD drawing definitions.

    Enforces explicit label (USER_SUPPLIED_GEOMETRY or SYNTHETIC) to prevent
    synthetic fixtures from ever masquerading as geological observations.
    """
    if geometry_label not in {"USER_SUPPLIED_GEOMETRY", "SYNTHETIC"}:
        raise ValueError("Generated geometry must be labelled USER_SUPPLIED_GEOMETRY or SYNTHETIC engineering fixture, never measured geological samples")
    if not polylines and not points and not rows:
        raise ValueError("No geometry supplied")

    result: list[dict] = []
    if rows:
        for r in rows:
            result.append(dict(r))

    if polylines:
        for poly in polylines:
            sid = int(poly.get("string_id", 1))
            seg = int(poly.get("segment_index", 0))
            raw_pts = poly.get("points", [])
            if not raw_pts:
                continue
            closed = bool(poly.get("closed", False))
            pts: list[tuple[float, float, float]] = []
            for p in raw_pts:
                if isinstance(p, (list, tuple)):
                    if len(p) != 3:
                        raise ValueError("Point coordinates must have exactly X, Y, Z components")
                    coords = (float(p[0]), float(p[1]), float(p[2]))
                elif isinstance(p, dict):
                    coords = (float(p["x"]), float(p["y"]), float(p["z"]))
                else:
                    raise ValueError(f"Invalid coordinate representation: {p}")
                if not all(math.isfinite(c) for c in coords):
                    raise ValueError("Non-finite coordinates in polyline")
                pts.append(coords)

            if closed:
                if len(set(pts)) < 3:
                    raise ValueError("Closed polyline must have at least 3 distinct vertices")
                first_pt = pts[0]
                last_pt = pts[-1]
                if first_pt != last_pt:
                    pts.append(first_pt)
            if any(a == b for a, b in zip(pts, pts[1:])):
                raise ValueError("A polyline cannot introduce coincident consecutive vertices")

            for idx, pt in enumerate(pts):
                item = {
                    "string_id": sid,
                    "segment_index": seg,
                    "point_index": idx,
                    "x": pt[0],
                    "y": pt[1],
                    "z": pt[2],
                }
                item.update(_drawing_descriptions(poly))
                result.append(item)

    if points:
        point_seq: dict[tuple[int, int], int] = {}
        for pt in points:
            sid = int(pt.get("string_id", 1))
            seg = int(pt.get("segment_index", 0))
            key = (sid, seg)
            pidx = pt.get("point_index")
            if pidx is None:
                pidx = point_seq.get(key, 0)
                point_seq[key] = pidx + 1
            else:
                pidx = int(pidx)
                point_seq[key] = max(point_seq.get(key, 0), pidx + 1)
            px = float(pt["x"])
            py = float(pt["y"])
            pz = float(pt["z"])
            if not (math.isfinite(px) and math.isfinite(py) and math.isfinite(pz)):
                raise ValueError("Non-finite coordinates in point")
            item = {
                "string_id": sid,
                "segment_index": seg,
                "point_index": pidx,
                "x": px,
                "y": py,
                "z": pz,
            }
            item.update(_drawing_descriptions(pt))
            result.append(item)
    result = normalize_geometry(result)
    counts, next_segment, finished = {}, {}, set()
    previous = None
    for item in result:
        sid, seg = item["string_id"], item["segment_index"]
        group = sid, seg
        if group != previous:
            if group in finished or seg != next_segment.get(sid, 0):
                raise ValueError("Drawing segments must be contiguous and numbered from zero per string")
            if previous is not None:
                finished.add(previous)
            next_segment[sid] = seg + 1
        if item["point_index"] != counts.get(group, 0):
            raise ValueError("Drawing point indices must be contiguous and numbered from zero")
        counts[group] = item["point_index"] + 1
        previous = group
    # Native String collections enumerate strings by numeric ID, even when a
    # new ASCII input interleaves point and polyline definitions. Canonicalise
    # only newly generated drawings before writing; vertex/segment order and
    # verification of user-provided original STR files remain strict.
    return sorted(result, key=lambda row: (row['string_id'], row['segment_index'], row['point_index']))


def verify_geometry(expected: list[dict], actual: list[dict], tolerance: float = 0.001) -> dict:
    a, b = normalize_geometry(expected), normalize_geometry(actual)
    if len(a) != len(b):
        raise ValueError("Native point count differs")
    error = 0.0
    for left, right in zip(a, b):
        for k in ("string_id", "segment_index", "point_index"):
            if left[k] != right[k]:
                raise ValueError(f"Native identity/attribute differs: {k}")
        for index in range(1,101):
            k='d'+str(index)
            if left.get(k,'')!=right.get(k,''):
                raise ValueError(f'Native identity/attribute differs: {k}')
        error = max(error, *(abs(left[k] - right[k]) for k in "xyz"))
    if error > tolerance:
        raise ValueError(f"Native coordinate error {error} exceeds {tolerance}")
    return {"point_count": len(a), "max_xyz_error_project_units": error,
            "tolerance_project_units": tolerance, "coordinate_units": "PROJECT_UNITS",
            "attributes_and_order_verified": True}


MAX_NATIVE_MESH_BYTES = 128 * 1024 * 1024


def mesh_snapshot_bytes(path: Path) -> bytes:
    """Bound the exact native CSV snapshot before parsing or hashing it."""
    with Path(path).open("rb") as stream:
        data = stream.read(MAX_NATIVE_MESH_BYTES + 1)
    if len(data) > MAX_NATIVE_MESH_BYTES:
        raise ValueError("Mesh CSV exceeds the 128 MiB snapshot limit")
    return data


def mesh_rows(path: Path) -> list[tuple]:
    with Path(path).open(encoding="utf-8-sig", newline="") as stream:
        return _mesh_rows_from_stream(stream)


def mesh_rows_bytes(data: bytes) -> list[tuple]:
    """Parse the exact byte snapshot whose digest is reported to callers."""
    with io.StringIO(data.decode("utf-8-sig"), newline="") as stream:
        return _mesh_rows_from_stream(stream)


def _mesh_rows_from_stream(stream) -> list[tuple]:
    fields = [f"{axis}{vertex}" for vertex in range(3) for axis in "xyz"]
    rows = []
    for row in csv.DictReader(stream):
        ids = tuple(int(row[k]) for k in ("object_id", "trisolation_id", "triangle_id"))
        xyz = tuple(float(row[k]) for k in fields)
        if not all(math.isfinite(v) for v in xyz):
            raise ValueError("Mesh verification has non-finite coordinates")
        rows.append(ids + xyz)
        if len(rows) > 200000:
            raise ValueError("Mesh exceeds this adapter's verified triangle limit")
    if not rows:
        raise ValueError("Mesh verification CSV contains no triangles")
    return rows


class SessionCommands:
    def __init__(self, project: Path, session_id: str, invoke: Callable):
        self.project = Path(project).resolve()
        self.session_id = identifier(session_id)
        self.directory = self.project / "runs/surpac-session" / self.session_id
        self.directory.mkdir(parents=True, exist_ok=True)
        if not self.directory.resolve().is_relative_to(self.project):
            raise ValueError("Session directory escapes project")
        self.invoke = invoke
        self._threads = {}
        self._thread_guard = threading.Lock()

    def _path(self, command_id: str) -> Path:
        path = self.directory / identifier(command_id)
        if not path.resolve().is_relative_to(self.directory.resolve()):
            raise ValueError("Command directory escapes session")
        return path

    def _native(self, action: str, args: dict, directory: Path) -> dict:
        directory.mkdir(parents=True, exist_ok=True)
        receipt = directory / ("receipt-" + action + "-" + uuid.uuid4().hex + ".json")
        inflight_path = directory / ("inflight-" + str(time.time_ns()) + "-" + uuid.uuid4().hex + ".json")
        write_json(inflight_path, {"action": action, "arguments": args,
                   "receipt": receipt.name, "phase": "DISPATCHING"})
        try:
            response = self.invoke(action, args, receipt)
        except Exception as error:
            # A parser/transport ValueError may happen after native side effects.
            raise RuntimeError(f"Native result needs reconciliation: {error}") from error
        if action == "pick_segment" and response.get("status") == "ENDED_WITHOUT_SELECTION":
            return response
        if response.get("status") not in ("OK", "SUCCEEDED"):
            raise RuntimeError("Native action needs reconciliation: " + str(response.get("error", response)))
        return response

    def _object(self, layer: str, directory: Path) -> dict:
        result = self._native("inspect_string", {"layer": layer}, directory)
        rows = normalize_geometry(result["geometry"])
        if not rows:
            raise ValueError("Native object has no supported String points")
        return {"session_id": self.session_id, "layer": result.get("layer", layer),
                "digest": geometry_digest(rows), "geometry": rows}

    def object_state(self, layer: str) -> dict:
        return self.query(lambda path: self._object(layer, path))

    def query(self, read: Callable) -> dict:
        owner = "sr-" + uuid.uuid4().hex
        acquire_native_lock(self.project, {"run_id": owner, "token": owner, "session_id": self.session_id})
        try:
            return read(self.directory / "reads")
        finally:
            release_native_lock(self.project, owner, owner)

    def session_state(self) -> dict:
        return self.query(lambda path: self._native("state", {}, path))

    def view(self, command_id: str, action: str, **arguments) -> dict:
        if action not in {"display", "camera"}:
            raise ValueError("Unsupported view action")
        return self._command(command_id, {"action": action, "arguments": arguments},
            lambda path: {"native": self._native(action, arguments, path)})

    def capture_view(self, command_id: str, layer: str | None = None,
                     expected_digest: str | None = None) -> dict:
        """Persist one native viewport image in this command's reserved directory."""
        if (layer is None) != (expected_digest is None):
            raise ValueError("Supply both layer and expected_digest to bind a geometry capture")
        intent = {"action": "capture_view", "scope": "active_3d_viewport_png"}
        if layer is not None:
            intent["target"] = dict(session_id=self.session_id, layer=layer, digest=expected_digest)
        def work(path):
            from .image_artifacts import MAX_FILE_BYTES, read_png, read_png_transport
            if (self.project / "execution.local.json").exists():
                from .execution_environment import require_isolated_gui
                from .gui_control import GuiService
                require_isolated_gui(self.project)
                GuiService(self.project)._binding(self.session_id)
                reader = read_png_transport
            else:
                from .java_controls import owned_binding
                owned_binding(self.project, self.session_id)
                reader = read_png
            before = self._object(layer, path) if layer is not None else None
            if before is not None and before["digest"] != expected_digest:
                raise ValueError("Stale geometry digest; read the object before capturing")
            image = path / "viewport.png"
            if not image.resolve().is_relative_to(path.resolve()) or image.exists():
                raise ValueError("Capture image reservation changed; reconcile without overwriting")
            native = self._native("capture_view", {"path": str(image)}, path)
            outputs = native.get("outputs", {})
            if (not outputs.get("working_directory_restored")
                    or outputs.get("source") != "SURPAC_NATIVE_GIF_DUMP"
                    or Path(outputs.get("image_path", "")).resolve() != image.resolve()):
                raise ValueError("Native capture did not confirm its reserved image and restored directory")
            with image.open("rb") as stream:
                data = stream.read(MAX_FILE_BYTES + 1)
            if len(data) > MAX_FILE_BYTES:
                raise ValueError("Native viewport PNG exceeds the image transport limit; retained for inspection")
            image_sha = hashlib.sha256(data).hexdigest()
            metadata, _ = reader(self.project, image.relative_to(self.project).as_posix(), image_sha)
            result = dict(image=metadata, viewport=outputs,
                observation_scope="SURPAC_NATIVE_ACTIVE_3D_VIEWPORT", geometry_modified=False)
            if before is not None:
                after = self._object(layer, path)
                if after["digest"] != before["digest"]:
                    raise ValueError("Geometry changed during capture; preserve this image and take a fresh capture")
                result["captured_object"] = {key: before[key] for key in ("session_id", "layer", "digest")}
            return result
        return self._command(command_id, intent, work)

    def load_copy(self, command_id: str, source: Path) -> dict:
        source = Path(source).resolve()
        if not source.is_relative_to(self.project) or not source.is_file():
            raise ValueError("Registered source must be a project file")
        rows = read_native_string(source)
        source_hash = hashlib.sha256(source.read_bytes()).hexdigest()
        layer = "sc_l_" + hashlib.sha256((self.session_id + command_id).encode()).hexdigest()[:12]
        return self._command(command_id, {"action": "load_copy", "source": str(source), "sha256": source_hash},
            lambda path: {"loaded": self._load_verify(layer, rows, path), "original_preserved": True})

    def load_mesh_copy(self, command_id: str, source: Path) -> dict:
        source = Path(source).resolve()
        files = [source, source.with_suffix(".str"), source.parent / "triangles.csv"]
        if source.suffix.lower() != ".dtm" or any(not f.resolve().is_relative_to(self.project) or not f.is_file() for f in files):
            raise ValueError("A project DTM requires its paired STR and exported triangles.csv for independent verification")
        expected = mesh_rows(files[2])
        hashes = {f.name: hashlib.sha256(f.read_bytes()).hexdigest() for f in files}
        layer = "sc_m_" + hashlib.sha256((self.session_id + command_id).encode()).hexdigest()[:12]
        def work(path):
            for f in files[:2]:
                target = path / f.name
                if target.exists():
                    raise ValueError("Mesh destination already exists; reconcile this command")
                shutil.copyfile(f, target)
                if hashlib.sha256(target.read_bytes()).hexdigest() != hashes[f.name]:
                    raise ValueError("Mesh input changed while copying")
            exported = path / "native-triangles.csv"
            native = self._native("create_mesh", {"layer":layer,"input_path":str(path / source.name),
                "export_path":str(exported)}, path)
            actual = mesh_rows(exported)
            if len(expected) != len(actual) or any(a[:3] != b[:3] for a,b in zip(expected,actual)):
                raise ValueError("Native triangle identity/count differs from source")
            error = max(abs(a-b) for left,right in zip(expected,actual) for a,b in zip(left[3:],right[3:]))
            if error > .001:
                raise ValueError("Native triangle coordinates differ from source")
            if any(hashlib.sha256(f.read_bytes()).hexdigest() != hashes[f.name] for f in files):
                raise ValueError("Mesh source changed during import")
            return {"loaded":{"session_id":self.session_id,"layer":native["layer"],
                "triangle_count":len(actual),"exported":str(exported.relative_to(self.project)),
                "checks":{"triangle_ids_verified":True,"max_xyz_error_project_units":error,
                          "tolerance_project_units":.001,"coordinate_units":"PROJECT_UNITS"}},
                "original_preserved":True,"source_hashes":hashes}
        return self._command(command_id,{"action":"load_mesh_copy","source":str(source),"hashes":hashes},work)

    def inspect_mesh_copy(self, command_id: str, source: Path, expected_sha256: str) -> dict:
        """First inspection of a new native DTM, without inventing reference triangles."""
        import math
        source = Path(source).resolve()
        pair = source.with_suffix(".str")
        if source.suffix.lower() != ".dtm" or any(not p.is_relative_to(self.project) or not p.is_file() for p in (source, pair)):
            raise ValueError("Inspect a project DTM with its actual paired STR")
        hashes = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in (source, pair)}
        if hashes[source.name] != expected_sha256:
            raise ValueError("DTM fingerprint changed; inspect the original function/artifact receipt")
        paired_str_note = "ASCII paired STR bounds read independently"
        try:
            input_points = read_native_string(pair)
            source_bounds = {axis: (min(p[axis] for p in input_points), max(p[axis] for p in input_points)) for axis in "xyz"} if input_points else None
        except (ValueError, UnicodeError) as error:
            source_bounds = None
            paired_str_note = "ASCII metadata unavailable; native engine must inspect the actual paired STR: " + str(error)[:300]
        layer = "sc_i_" + hashlib.sha256((self.session_id + command_id).encode()).hexdigest()[:12]
        def work(path):
            for original in (source, pair):
                target = path / original.name
                if target.exists():
                    raise ValueError("Inspection copy already exists; reconcile the original command")
                shutil.copyfile(original, target)
                if hashlib.sha256(target.read_bytes()).hexdigest() != hashes[original.name]:
                    raise ValueError("Mesh changed while creating an inspection copy")
            exported = path / "native-triangles.csv"
            native = self._native("create_mesh", {"layer": layer, "input_path": str(path / source.name),
                "export_path": str(exported)}, path)
            triangle_bytes = mesh_snapshot_bytes(exported)
            triangles = mesh_rows_bytes(triangle_bytes)
            if not triangles:
                raise ValueError("Native DTM reopening returned no triangles")
            bounds = {a: [math.inf, -math.inf] for a in "xyz"}
            area3d = area_xy = 0.
            degenerate = 0
            for row in triangles:
                vertices = [row[i:i+3] for i in (3, 6, 9)]
                if not all(math.isfinite(v) for point in vertices for v in point):
                    raise ValueError("Native mesh contains nonfinite coordinates")
                for point in vertices:
                    for axis, value in zip("xyz", point):
                        bounds[axis][0] = min(bounds[axis][0], value)
                        bounds[axis][1] = max(bounds[axis][1], value)
                a, b, c = vertices
                u, v = [b[i]-a[i] for i in range(3)], [c[i]-a[i] for i in range(3)]
                cross = [u[1]*v[2]-u[2]*v[1], u[2]*v[0]-u[0]*v[2], u[0]*v[1]-u[1]*v[0]]
                area = math.hypot(*cross) / 2
                area3d += area
                area_xy += abs(cross[2]) / 2
                degenerate += int(area == 0)
            preserved = all(hashlib.sha256(p.read_bytes()).hexdigest() == hashes[p.name] for p in (source, pair))
            if not preserved:
                raise ValueError("Source mesh changed during native inspection")
            return dict(inspection=dict(session_id=self.session_id, layer=layer, native_reopen_verified=True,
                verification_mode="FIRST_NATIVE_INSPECTION_WITHOUT_REFERENCE_TRIANGLES", triangle_count=len(triangles),
                triangles_artifact=exported.relative_to(self.project).as_posix(),
                triangles_sha256=hashlib.sha256(triangle_bytes).hexdigest(), bounds=bounds, paired_str_bounds=source_bounds,
                paired_str_metadata_note=paired_str_note,
                surface_area_3d=area3d, summed_projected_xy_area=area_xy, degenerate_triangles=degenerate,
                units="Current project coordinate units; no CRS/unit conversion inferred", reference_triangle_match_verified=False,
                geological_validity_verified=False), original_preserved=True, source_hashes=hashes, native=native)
        return self._command(command_id, {"action": "inspect_mesh_copy", "source": str(source), "hashes": hashes}, work)

    def build_surface(self, command_id: str, target: dict, *, coordinate_convention: str,
                      breaklines: bool, check_distance_m: float, contours: dict | None = None) -> dict:
        """Native XY triangulation in an exclusive command copy, never on a source file."""
        from surpac_bridge.surface import validate_surface_input, verify_surface

        if target.get("session_id") != self.session_id:
            raise ValueError("Object reference belongs to another session")
        if coordinate_convention != "LOCAL_METRE_XYZ" or type(breaklines) is not bool:
            raise ValueError("Explicit local metre XYZ and boolean breakline choice required")
        if not math.isfinite(check_distance_m) or not .0005 <= check_distance_m <= .02:
            raise ValueError("Native common-point check distance must be 0.0005–0.02 metres")
        if contours is not None:
            if set(contours) != {"min_z", "max_z", "interval_m"}:
                raise ValueError("Explicit min_z, max_z and interval_m required")
            lo, hi, step = (contours[k] for k in ("min_z", "max_z", "interval_m"))
            if not all(math.isfinite(v) for v in (lo, hi, step)) or step <= 0 or hi < lo or (hi-lo)/step > 999:
                raise ValueError("Invalid finite contour range/interval or more than 1000 levels")
        intent = dict(action="build_surface", target=target,
                      coordinate_convention=coordinate_convention, breaklines=breaklines,
                      check_distance_m=check_distance_m, contours=contours)

        def work(path):
            base = self._object(target["layer"], path)
            if base["digest"] != target["digest"]:
                raise ValueError("Stale target: native source object changed")
            rows = base["geometry"]
            validate_surface_input(rows, breaklines=breaklines, tolerance_m=check_distance_m)
            snapshot, working = path / "source-input.str", path / "surface.str"
            if snapshot.exists() or working.exists():
                raise ValueError("Surface reservation has files; reconcile, never overwrite")
            write_native_string(snapshot, rows, description="SOURCE_COPY_NOT_GEOLOGICAL_APPROVAL")
            shutil.copyfile(snapshot, working)
            source_sha = hashlib.sha256(snapshot.read_bytes()).hexdigest()
            layer = "sc_t_" + hashlib.sha256((self.session_id + command_id).encode()).hexdigest()[:12]
            args = dict(directory=str(path), layer=layer, breaklines="Y" if breaklines else "N",
                        check_distance_m=check_distance_m, make_contours="N")
            if contours:
                zmin, zmax = min(r["z"] for r in rows), max(r["z"] for r in rows)
                levels = [contours["min_z"] + i * contours["interval_m"]
                          for i in range(int(math.floor((contours["max_z"] - contours["min_z"]) / contours["interval_m"])) + 1)]
                # Touching an isolated extremum need not form a contour segment.
                if any(zmin < level < zmax for level in levels):
                    args.update(make_contours="Y", **contours)
            native = self._native("build_surface", args, path)
            if not native.get("outputs", {}).get("native_reopen_verified"):
                raise ValueError("Native surface reopen not verified")
            files = {"str": working, "dtm": path / "surface.dtm", "triangles": path / "triangles.csv"}
            if any(not p.resolve().is_relative_to(path.resolve()) or not p.is_file() for p in files.values()):
                raise ValueError("Native surface artifacts missing or redirected")
            contour_rows = None
            contours_created = native.get("outputs", {}).get("contours_created", False)
            if contours_created:
                if not contours:
                    raise ValueError("Native returned unrequested contours")
                files["contours"] = path / "contours.str"
                if not files["contours"].resolve().is_relative_to(path.resolve()):
                    raise ValueError("Contour artifact is redirected")
                contour_rows = read_native_string(files["contours"])
            verify_geometry(rows, read_native_string(working))
            checks = verify_surface(rows, mesh_rows(files["triangles"]), breaklines=breaklines,
                tolerance_m=check_distance_m, contour_rows=contour_rows, contour_spec=contours)
            if hashlib.sha256(snapshot.read_bytes()).hexdigest() != source_sha:
                raise ValueError("Surface source snapshot changed")
            after = self._object(target["layer"], path)
            if after["digest"] != base["digest"]:
                raise ValueError("Native source changed during surface generation")
            verify_geometry(rows, after["geometry"])
            return dict(source_preserved=True, source_digest=base["digest"],
                source_snapshot=str(snapshot.relative_to(self.project)), source_snapshot_sha256=source_sha,
                surface=dict(session_id=self.session_id, layer=layer,
                    native_reopen_verified=True, checks=checks,
                    artifacts={k: str(v.relative_to(self.project)) for k,v in files.items()},
                    sha256={k: hashlib.sha256(v.read_bytes()).hexdigest() for k,v in files.items()},
                    contours_status="EXPORTED" if contours_created else "NO_INTERIOR_LEVELS" if contours else "NOT_REQUESTED",
                    scope="Native XY convex-hull terrain; geometric verification is not geological approval"))
        return self._command(command_id, intent, work)

    def start_pick(self, command_id: str) -> dict:
        path = self._path(command_id)
        if (path / "command.json").exists():
            return self.get_command(command_id)
        with self._thread_guard:
            if command_id not in self._threads:
                def run():
                    try:
                        def select(directory):
                            result = self._native("pick_segment", {}, directory)
                            return {"selection": result, "_terminal_state": (
                                "ENDED_WITHOUT_SELECTION" if result["status"] == "ENDED_WITHOUT_SELECTION" else "SUCCEEDED")}
                        self._command(command_id, {"action": "pick_segment"},
                            select)
                    except Exception as error:
                        if not (path / "command.json").exists():
                            path.mkdir(exist_ok=True)
                            write_json(path / "command.json", {"command_id": command_id,
                                "session_id": self.session_id, "state": "FAILED", "error": str(error),
                                "intent": {"action": "pick_segment"},
                                "intent_digest": digest({"action": "pick_segment"})})
                thread = threading.Thread(target=run, daemon=True, name="surpac-pick-" + command_id)
                self._threads[command_id] = thread
                thread.start()
        for _ in range(100):
            if (path / "command.json").exists():
                return self.get_command(command_id)
            time.sleep(0.01)
        return {"command_id": command_id, "session_id": self.session_id, "state": "STARTING_SELECTION"}

    def get_command(self, command_id: str) -> dict:
        path = self._path(command_id)
        if not (path/'command.json').exists():
            native_function = self.project/'runs/java-controls'/self.session_id/'functions'/identifier(command_id)/'command.json'
            if native_function.resolve().is_relative_to(self.project) and native_function.is_file():
                raise ValueError('NATIVE_FUNCTION_COMMAND: use surpac_function_get with the same session_id and command_id '
                                 'to reconcile this native function. Do not reopen or replay it; surpac_get_command reads typed editing/saving receipts.')
        record = json.loads((path / "command.json").read_text(encoding="utf-8"))
        if record["state"] in {"RUNNING", "UNKNOWN_REQUIRES_RECONCILIATION"}:
            binding_file = self.directory / "binding.json"
            if binding_file.is_file():
                from .native import process_alive
                from .session import _process_identity
                binding = json.loads(binding_file.read_text(encoding="utf8"))["identity"]
                alive = process_alive(binding["pid"])
                current = _process_identity(binding["pid"]) if alive is True else None
                ended = alive is False or (current is not None and current[1] != binding["start_time"])
                if ended:
                    record.update(state="RECONCILED_SESSION_ENDED_PARTIAL_PRESERVED",
                                  next_action="Session ended; inspect saved artifacts and use a new bound session. Never replay this command.")
                    write_json(path / "command.json", record)
                    release_native_lock(self.project, record["lock_owner"], record["intent_digest"])
                    return record
        inflights = sorted(path.glob("inflight-*.json"))
        if record["state"] == "UNKNOWN_REQUIRES_RECONCILIATION" and inflights:
            inflight = json.loads(inflights[-1].read_text(encoding="utf-8"))
            receipt = path / inflight["receipt"]
            if receipt.resolve().parent == path.resolve() and receipt.exists():
                native = json.loads(receipt.read_text(encoding="utf-8"))
                if native.get("status") in ("OK", "SUCCEEDED", "ERROR", "FAILED"):
                    if command_id in self._threads and self._threads[command_id].is_alive():
                        return record
                    # The last native action ended; never replay the unfinished business command.
                    record.update(state="RECONCILED_PARTIAL_PRESERVED", native_receipt=str(receipt),
                                  next_action="Inspect preserved objects; use a new command for remaining work")
                    write_json(path / "command.json", record)
                    release_native_lock(self.project, record["lock_owner"], record["intent_digest"])
        return record

    def _command(self, command_id: str, intent: dict, work: Callable) -> dict:
        path = self._path(command_id)
        signature = digest(intent)
        if (path / "command.json").exists():
            previous = self.get_command(command_id)
            if previous["intent_digest"] != signature:
                raise ValueError("Command ID already belongs to different input")
            return previous
        path.mkdir(exist_ok=True)
        owner = "sc-" + hashlib.sha256((self.session_id + command_id).encode()).hexdigest()[:30]
        token = signature
        acquire_native_lock(self.project, {"run_id": owner, "token": token,
            "session_id": self.session_id, "command_id": command_id})
        if (path / "command.json").exists():
            previous = self.get_command(command_id)
            release_native_lock(self.project, owner, token)
            if previous["intent_digest"] != signature:
                raise ValueError("Command ID already belongs to different input")
            return previous
        record = dict(command_id=command_id, session_id=self.session_id,
            state="RUNNING", intent=intent, intent_digest=signature, lock_owner=owner,
            executor_pid=os.getpid(), recorded_at=time.time())
        write_json(path / "command.json", record)
        try:
            record.update(work(path))
            record["state"] = record.pop("_terminal_state", "SUCCEEDED")
        except ValueError as error:
            record.update(state="FAILED", error=str(error))
            write_json(path / "command.json", record)
            release_native_lock(self.project, owner, token)
            raise
        except Exception as error:
            record.update(state="UNKNOWN_REQUIRES_RECONCILIATION", error=f"{type(error).__name__}: {error}")
        write_json(path / "command.json", record)
        if record["state"] != "UNKNOWN_REQUIRES_RECONCILIATION":
            release_native_lock(self.project, owner, token)
        return record

    def _load_verify(self, layer: str, rows: list[dict], path: Path) -> dict:
        source = path / (layer + "-input.str")
        exported = path / (layer + "-native.str")
        write_native_string(source, rows)
        result = self._native("create_string", {"layer": layer, "path": str(source)}, path)
        actual_layer = result.get("layer", layer)
        loaded = self._object(actual_layer, path)
        check = verify_geometry(rows, loaded["geometry"])
        self._native("export_string", {"layer": actual_layer, "path": str(exported)}, path)
        check["independent_export"] = verify_geometry(rows, read_native_string(exported))
        loaded.update(checks=check, exported=str(exported.relative_to(self.project)))
        return loaded

    def preview(self, command_id: str, target: dict, operation: str, **parameters) -> dict:
        if target.get("session_id") != self.session_id:
            raise ValueError("Object reference belongs to another session")
        intent = {"action": "preview", "target": target, "operation": operation, "parameters": parameters}
        def work(path):
            base = self._object(target["layer"], path)
            if base["digest"] != target["digest"]:
                raise ValueError("Stale target: native object changed")
            rows = copy.deepcopy(base["geometry"])
            sid = int(parameters.get("string_id", rows[0]["string_id"]))
            seg = int(parameters.get("segment_index", 0))
            selected = [r for r in rows if r["string_id"] == sid and r["segment_index"] == seg]
            if not selected:
                raise ValueError("Segment not found")
            view_drag = None
            attribute_source = description_restore = None
            movement = parameters
            if operation in {"drag_point_in_view", "drag_segment_in_view"}:
                from .viewport_editing import capture_context
                from .viewport_geometry import drag_vertex
                viewport, image_size = capture_context(self, target,
                    parameters["capture_command_id"], parameters["expected_image_sha256"])
                view_drag = drag_vertex(rows, viewport, image_size,
                    dict(string_id=sid, segment_index=seg, point_index=parameters["point_index"]),
                    parameters["end_pixel"], constraint=parameters.get("constraint", "VIEW_PLANE"))
                movement = view_drag["change"]
                view_drag["scope"] = "segment" if operation == "drag_segment_in_view" else "point"
            if operation == "drag_segment_in_view":
                for point in selected:
                    for axis, displacement in zip("xyz", view_drag["delta_xyz"]):
                        value = point[axis] + displacement
                        if not math.isfinite(value):
                            raise ValueError("Translated segment coordinates are not finite")
                        point[axis] = value
            elif operation in {"move_point", "drag_point_in_view"}:
                index = int(parameters["point_index"])
                points = [r for r in selected if r["point_index"] == index]
                if len(points) != 1:
                    raise ValueError("Point identity is ambiguous or absent")
                # A ring has two stored closing vertices; move their coordinates
                # together while retaining each vertex's own descriptions.
                if _is_closed_segment(selected) and index in {selected[0]["point_index"], selected[-1]["point_index"]}:
                    points = [selected[0], selected[-1]]
                for axis in "xyz":
                    value = float(movement[axis])
                    if not math.isfinite(value):
                        raise ValueError("Non-finite coordinate")
                    for point in points:
                        point[axis] = value
            elif operation == "extend_open_segment":
                if len(selected) < 2 or all(selected[0][k] == selected[-1][k] for k in "xyz"):
                    raise ValueError("Only non-degenerate open segments can be extended")
                if parameters.get("coordinate_convention") != "X_E_Y_N_Z_UP_M" or parameters.get("direction") != "east":
                    raise ValueError("Confirmed metre XYZ/Easting convention required")
                distance = float(parameters["distance"])
                if not math.isfinite(distance) or distance <= 0:
                    raise ValueError("Distance must be finite and positive")
                if parameters.get("endpoint") != "end":
                    raise ValueError("This capability supports the explicit end endpoint")
                if parameters.get("section_constrained", False):
                    raise ValueError("Constrained section extension is not yet verified")
                endpoint = dict(selected[-1])
                endpoint.update(x=endpoint["x"] + distance, point_index=endpoint["point_index"] + 1,
                                d1="", d2="", d3="")
                for index in range(4,101):
                    endpoint.pop('d'+str(index),None)
                rows.insert(rows.index(selected[-1]) + 1, endpoint)
            elif operation == "translate_segment":
                if parameters.get("coordinate_convention") not in {"LOCAL_METRE_XYZ", "X_E_Y_N_Z_UP_M"}:
                    raise ValueError("Explicit coordinate convention / local metre basis required")
                if parameters.get("section_constrained", False):
                    raise ValueError("Unsupported section constraint")
                dx = float(parameters["dx"])
                dy = float(parameters["dy"])
                dz = float(parameters["dz"])
                if not (math.isfinite(dx) and math.isfinite(dy) and math.isfinite(dz)):
                    raise ValueError("Non-finite displacement coordinates")
                if dx == 0.0 and dy == 0.0 and dz == 0.0:
                    raise ValueError("Degenerate translation: displacement is zero")
                for r in selected:
                    r["x"] += dx
                    r["y"] += dy
                    r["z"] += dz
            elif operation == "rotate_segment":
                if parameters.get("coordinate_convention") not in {"LOCAL_METRE_XYZ", "X_E_Y_N_Z_UP_M"}:
                    raise ValueError("Explicit coordinate convention required")
                if parameters.get("section_constrained", False):
                    raise ValueError("Unsupported section constraint")
                axis = str(parameters.get("axis", "")).upper()
                if axis not in {"X", "Y", "Z"}:
                    raise ValueError(f"Invalid rotation axis: {axis}; must be X, Y, or Z")
                angle = float(parameters["angle_degrees"])
                if not math.isfinite(angle):
                    raise ValueError("Non-finite rotation angle")
                if abs(angle) < 1e-9:
                    raise ValueError("Degenerate rotation: angle is zero")
                px = float(parameters["pivot_x"])
                py = float(parameters["pivot_y"])
                pz = float(parameters["pivot_z"])
                if not (math.isfinite(px) and math.isfinite(py) and math.isfinite(pz)):
                    raise ValueError("Non-finite pivot coordinates")
                theta = math.radians(angle)
                cos_t = math.cos(theta)
                sin_t = math.sin(theta)
                for r in selected:
                    u = r["x"] - px
                    v = r["y"] - py
                    w = r["z"] - pz
                    if axis == "X":
                        u_p = u
                        v_p = v * cos_t - w * sin_t
                        w_p = v * sin_t + w * cos_t
                    elif axis == "Y":
                        u_p = u * cos_t + w * sin_t
                        v_p = v
                        w_p = -u * sin_t + w * cos_t
                    else:
                        u_p = u * cos_t - v * sin_t
                        v_p = u * sin_t + v * cos_t
                        w_p = w
                    r["x"] = u_p + px
                    r["y"] = v_p + py
                    r["z"] = w_p + pz
            elif operation == "reverse_segment":
                if len(selected) < 2:
                    raise ValueError("insufficient vertices to reverse")
                is_closed = _is_closed_segment(selected)
                if is_closed:
                    interior = copy.deepcopy(selected[1:-1][::-1])
                    reversed_pts = [copy.deepcopy(selected[0])] + interior + [copy.deepcopy(selected[-1])]
                else:
                    reversed_pts = copy.deepcopy(selected[::-1])
                for idx, pt in enumerate(reversed_pts):
                    pt["point_index"] = idx
                first_idx = rows.index(selected[0])
                rows[first_idx:first_idx + len(selected)] = reversed_pts
            elif operation == "insert_point":
                is_closed = _is_closed_segment(selected)
                pt_idx = int(parameters["point_index"])
                position = str(parameters.get("position", "after")).lower()
                if position not in {"before", "after"}:
                    raise ValueError("Position must be 'before' or 'after'")
                target_matches = [(i, r) for i, r in enumerate(selected) if r["point_index"] == pt_idx]
                if len(target_matches) != 1:
                    raise ValueError("Target point identity is ambiguous or absent")
                s_idx, target_row = target_matches[0]
                if is_closed:
                    if (s_idx == 0 and position == "before") or (s_idx == len(selected) - 1 and position == "after"):
                        raise ValueError("Cannot insert outside closed segment boundary; use interior insertion")
                nx = float(parameters["x"])
                ny = float(parameters["y"])
                nz = float(parameters["z"])
                if not (math.isfinite(nx) and math.isfinite(ny) and math.isfinite(nz)):
                    raise ValueError("Non-finite coordinates for inserted point")
                new_pt = {
                    "string_id": sid,
                    "segment_index": seg,
                    "point_index": 0,
                    "x": nx,
                    "y": ny,
                    "z": nz,
                    "d1": str(parameters.get("d1", "")),
                    "d2": str(parameters.get("d2", "")),
                    "d3": str(parameters.get("d3", "")),
                }
                new_pt.update(_drawing_descriptions(parameters))
                insertion = s_idx if position == "before" else s_idx + 1
                if any(all(new_pt[axis] == neighbour[axis] for axis in "xyz")
                       for neighbour in selected[max(0, insertion - 1):insertion + 1]):
                    raise ValueError("Inserted point would create coincident consecutive vertices")
                target_row_idx = rows.index(target_row)
                insert_row_idx = target_row_idx if position == "before" else target_row_idx + 1
                rows.insert(insert_row_idx, new_pt)
                for i, r in enumerate(r for r in rows if r["string_id"] == sid and r["segment_index"] == seg):
                    r["point_index"] = i
            elif operation == "remove_point":
                is_closed = _is_closed_segment(selected)
                pt_idx = int(parameters["point_index"])
                target_matches = [(i, r) for i, r in enumerate(selected) if r["point_index"] == pt_idx]
                if len(target_matches) != 1:
                    raise ValueError("Target point identity is ambiguous or absent")
                s_idx, target_row = target_matches[0]
                if is_closed:
                    if s_idx == 0 or s_idx == len(selected) - 1:
                        raise ValueError("Cannot remove closing endpoint from closed segment")
                    if len(selected) <= 4:
                        raise ValueError("A closed segment must have at least 3 distinct vertices")
                else:
                    if len(selected) <= 2:
                        raise ValueError("An open segment must have at least 2 vertices")
                if 0 < s_idx < len(selected) - 1 and all(
                        selected[s_idx - 1][axis] == selected[s_idx + 1][axis] for axis in "xyz"):
                    raise ValueError("Removing this point would create a degenerate edge")
                rows.remove(target_row)
                for i, r in enumerate(r for r in rows if r["string_id"] == sid and r["segment_index"] == seg):
                    r["point_index"] = i
            elif operation == "restore_descriptions":
                source_ref = parameters["source"]
                if source_ref.get("session_id") != self.session_id:
                    raise ValueError("Description source belongs to another session")
                attribute_source = self._object(source_ref["layer"], path)
                if attribute_source["digest"] != source_ref["digest"]:
                    raise ValueError("Stale description source: refresh before preview")
                rows, description_restore = restore_descriptions(rows, attribute_source["geometry"])
            else:
                raise ValueError("Unsupported explicit geometry operation")
            layer = "sc_p_" + hashlib.sha256((self.session_id + command_id).encode()).hexdigest()[:12]
            candidate = self._load_verify(layer, rows, path)
            result = dict(base=base, candidate=candidate, preview_id=command_id,
                          geological_status="INTERPRETATION_CANDIDATE_NOT_REVIEWED")
            if attribute_source is not None:
                result.update(attribute_source=attribute_source, description_restore=description_restore)
            if view_drag is not None:
                result["view_drag"] = dict(view_drag, capture_command_id=parameters["capture_command_id"],
                    image_sha256=parameters["expected_image_sha256"], physical_input_used=False)
            return result
        return self._command(command_id, intent, work)

    def apply(self, command_id: str, preview_id: str) -> dict:
        def work(path):
            preview = self.get_command(preview_id)
            if preview["state"] != "SUCCEEDED" or "candidate" not in preview:
                raise ValueError("Preview is not verified")
            for key in ("base", "candidate", "attribute_source"):
                if key not in preview:
                    continue
                expected = preview[key]
                current = self._object(expected["layer"], path)
                if current["digest"] != expected["digest"]:
                    raise ValueError("Preview changed; refresh before applying")
            layer = "sc_a_" + hashlib.sha256((self.session_id + command_id).encode()).hexdigest()[:12]
            applied = self._load_verify(layer, preview["candidate"]["geometry"], path)
            return dict(applied=applied, base=preview["base"], preview_id=preview_id,
                        original_preserved=True, checkpoint_id=preview_id)
        return self._command(command_id, {"action": "apply", "preview_id": preview_id}, work)

    def restore(self, command_id: str, checkpoint_id: str) -> dict:
        def work(path):
            old = self.get_command(checkpoint_id)
            if "base" not in old:
                raise ValueError("No geometry checkpoint in this command")
            layer = "sc_r_" + hashlib.sha256((self.session_id + command_id).encode()).hexdigest()[:12]
            restored = self._load_verify(layer, old["base"]["geometry"], path)
            return dict(restored=restored, recovery_mode="NEW_BRANCH_PRESERVE_LATER_EDITS",
                        newer_objects_preserved=True, checkpoint_id=checkpoint_id)
        return self._command(command_id, {"action": "restore", "checkpoint_id": checkpoint_id}, work)

    def save_copy(self, command_id: str, target: dict) -> dict:
        def work(path):
            if target.get("session_id") != self.session_id:
                raise ValueError("Object reference belongs to another session")
            current = self._object(target["layer"], path)
            if current["digest"] != target["digest"]:
                raise ValueError("Stale target: refresh before saving")
            layer = "sc_s_" + hashlib.sha256((self.session_id + command_id).encode()).hexdigest()[:12]
            saved = self._load_verify(layer, current["geometry"], path)
            exported = self.project / saved["exported"]
            exported_sha = hashlib.sha256(exported.read_bytes()).hexdigest()
            reopen_layer = "sc_r_" + hashlib.sha256((self.session_id + command_id).encode()).hexdigest()[:12]
            native = self._native("create_string", {"layer": reopen_layer, "path": str(exported)}, path)
            reopened = self._object(native.get("layer", reopen_layer), path)
            reopened["checks"] = verify_geometry(current["geometry"], reopened["geometry"])
            if hashlib.sha256(exported.read_bytes()).hexdigest() != exported_sha:
                raise ValueError("Saved native file changed during reopening")
            reopened.update(source=saved["exported"], source_sha256=exported_sha)
            error = reopened["checks"]["max_xyz_error_project_units"]
            persistence = dict(coordinate_units="PROJECT_UNITS", physical_unit="NOT_PROVIDED",
                exact_coordinate_roundtrip=error == 0., max_xyz_error_project_units=error,
                tolerance_project_units=reopened["checks"]["tolerance_project_units"],
                authoritative_coordinates="reopened.geometry",
                attributes_and_order_verified=True,
                report_text=(f"Saved and natively reopened {len(reopened['geometry'])} points. "
                    f"Maximum coordinate roundtrip error: {error:.12g} project coordinate units. "
                    "Descriptions and point order verified. Use reopened.geometry for persisted coordinates. "
                    + ("Coordinates were retained exactly." if error == 0. else
                       "Coordinate rounding occurred; do not report an exact or lossless coordinate roundtrip.")))
            return dict(saved=saved, reopened=reopened,
                        persistence=persistence, original_preserved=True, native_reopen_verified=True)
        return self._command(command_id, {"action": "save_copy", "target": target}, work)


def dispatcher_invoker(client, project: Path):
    """Internal adapter: only fixed dispatcher actions, never a public Tcl tool."""
    dispatch = (Path(project) / "surpac/session/dispatch.tcl").resolve()
    allowed = {"state", "inspect_string", "create_string", "create_mesh", "build_surface", "export_string", "display", "camera", "capture_view", "pick_segment", "plot_section"}
    def literal(value):
        return "[encoding convertfrom utf-8 [binary format H* {" + str(value).encode("utf-8").hex() + "}]]"
    def invoke(action, arguments, receipt):
        if action not in allowed:
            raise ValueError("Unregistered native action")
        receipt = Path(receipt).resolve()
        if not receipt.is_relative_to(Path(project).resolve() / "runs/surpac-session"):
            raise ValueError("Receipt must be inside the session runtime")
        args = dict(arguments)
        if "path" in args:
            args["input_path" if action == "create_string" else "output_path"] = args.pop("path")
        lines = ["set ::sc_project " + literal(Path(project).resolve().as_posix()),
                 "set ::sc_root_parts [file split [file normalize $::sc_project]]",
                 "set ::sc_cwd_parts [file split [file normalize [pwd]]]",
                 'if {![string equal -nocase $::sc_root_parts [lrange $::sc_cwd_parts 0 [expr {[llength $::sc_root_parts]-1}]]]} {error {Native cwd is outside the bound project}}',
                 "set ::sc_action " + literal(action), "set ::sc_receipt " + literal(receipt.as_posix()),
                 "catch {array unset ::sc_arg}"]
        for key, value in args.items():
            if not key.replace("_", "").isalnum():
                raise ValueError("Invalid dispatcher argument key")
            lines.append("set ::sc_arg(" + key + ") {" + str(value).encode("utf-8").hex() + "}")
        lines.append("source " + literal(dispatch.as_posix()))
        # Geometry is already written atomically as UTF-8 in the owned receipt.
        # Returning it a second time over RCTL exceeds that diagnostic channel's
        # bound for ordinary meshes and may truncate CP936 text. Keep the same
        # native execution and receipt; return only a fixed acknowledgement.
        lines.append("set ::sc_dispatch_ack {SURPAC_RECEIPT_WRITTEN}")
        response = client.request("\n".join(lines))
        if not receipt.is_file():
            raise RuntimeError("Native dispatcher returned no receipt; reconcile the command. " + str(response)[-1600:])
        return json.loads(receipt.read_text(encoding="utf-8"))
    return invoke
