"""Read-only native CSV, MDL binary, legacy MDL probe and managed-reader tracks."""

from __future__ import annotations

from contextlib import contextmanager
import csv
from dataclasses import dataclass, field
import hashlib
import io
import math
import os
from pathlib import Path
import re
import struct
from types import MappingProxyType
from typing import Protocol

from .diagnostics import OperationRejected


NATIVE_CSV = "native_export_csv"
MDL_PROBE = "mdl_binary_probe"
MDL_BINARY_V1_V3_V4 = "mdl_binary_v1_v3_v4_verified"
MANAGED = "dotnet_bridge_contract"
UNREGISTERED = "UNREGISTERED_MDL_RECORD_LAYOUT"
MDL_V4_MAGIC = b"### Block Model ###\nVersion 4.0\n\x00"
INTERNAL_LAYOUT = "BlockModelDataHeaderV1_t"
INTERNAL_HEADER_SIZE = 0xE0
INTERNAL_SIGNATURE_SIZE = 21
_NATIVE_COLUMNS = {f"_{axis}cen": axis for axis in "xyz"} | {f"_{axis}ext": "d" + axis for axis in "xyz"}
_FLOAT_COLUMNS = {"x", "y", "z", "dx", "dy", "dz", "ore_fraction", "partial_fraction"}
_GEOMETRY_FIELDS = ("x", "y", "z", "dx", "dy", "dz")
_MDL_MAGIC = b"### Block Model ###\n"
_MDL_VERSIONS = {f"Version {version}\n".encode("ascii"): version for version in ("1.0", "3.0", "4.0")}
_MDL_AUDIT_MARKER = b"\xff\xff\xff\xf0"
_MDL_AUDIT_TAG = b"\r\n!AA!\r\n"
_U32 = struct.Struct(">I")
_KEY_STRUCTS = {4: _U32, 8: struct.Struct(">2I")}
_MDL_TYPES = {1: struct.Struct(">i"), 2: struct.Struct(">d"), 3: struct.Struct(">i"),
              4: struct.Struct(">i"), 18: struct.Struct(">f")}


def _mdl_problem(cause):
    return OperationRejected(UNREGISTERED, cause, remediation_steps=(
        "Use a native block export CSV (native_export_csv) or an independently verified managed reader.",))


def _file_identity(stat):
    identity = stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns
    # Windows path stat and descriptor stat can expose different ctime semantics.
    return identity if os.name == 'nt' else (*identity, stat.st_ctime_ns)


@dataclass(frozen=True)
class ImmutableArtifact:
    path: Path
    sha256: str
    identity: tuple[int, ...] = field(repr=False)

    @classmethod
    def pin(cls, path, sha256=None):
        path = Path(path).resolve(strict=True)
        if not path.is_file():
            raise ValueError("Select a regular artifact file")
        with path.open("rb") as stream:
            identity = _file_identity(os.fstat(stream.fileno()))
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
            if (identity != _file_identity(os.fstat(stream.fileno()))
                    or identity != _file_identity(path.stat()) or sha256 not in (None, digest)):
                raise ValueError("Artifact changed or differs from its SHA-256 pin")
        return cls(path, digest, identity)

    def check(self, stream):
        if (_file_identity(os.fstat(stream.fileno())) != self.identity
                or _file_identity(self.path.stat()) != self.identity):
            raise ValueError("Immutable artifact changed")

    @contextmanager
    def open_binary(self):
        with self.path.open("rb") as stream:
            self.check(stream)
            yield stream
            self.check(stream)


@dataclass(frozen=True)
class CsvColumn:
    kind: str = "text"
    null_values: tuple[str, ...] = ("",)
    default: str | None = None

    def __post_init__(self):
        if (self.kind not in {"text", "float", "int"} or not isinstance(self.null_values, tuple)
                or any(type(value) is not str for value in self.null_values)):
            raise ValueError("Invalid typed native CSV column")
        if self.default is not None:
            if type(self.default) is not str or self.default in self.null_values:
                raise ValueError("An explicit default must be a non-null CSV literal")
            self.decode(self.default)

    def decode(self, text):
        if text in self.null_values:
            if self.default is None:
                return None
            text = self.default
        if self.kind == "text":
            return text
        if self.kind == "int":
            return int(text)
        number = float(text)
        if not math.isfinite(number):
            raise ValueError("Nonfinite CSV value")
        return number


@dataclass(frozen=True)
class GridTransform:
    """Explicit local-centroid to world transform, in the same length unit."""

    matrix: tuple[tuple[float, float, float], ...]
    origin: tuple[float, float, float]

    def __post_init__(self):
        if len(self.matrix) != 3 or any(len(row) != 3 for row in self.matrix) or len(self.origin) != 3:
            raise ValueError("Use a 3x3 rotation matrix and XYZ origin")
        matrix = tuple(tuple(row) for row in self.matrix)
        object.__setattr__(self, "matrix", matrix)
        object.__setattr__(self, "origin", tuple(self.origin))
        if not all(math.isfinite(value) for row in (*matrix, self.origin) for value in row):
            raise ValueError("Transform contains nonfinite values")
        a, b, c = matrix
        determinant = (a[0] * (b[1] * c[2] - b[2] * c[1]) - a[1] * (b[0] * c[2] - b[2] * c[0])
                       + a[2] * (b[0] * c[1] - b[1] * c[0]))
        if (not math.isclose(determinant, 1, abs_tol=1e-9) or any(
                not math.isclose(sum(x * y for x, y in zip(left, right)), float(i == j), abs_tol=1e-9)
                for i, left in enumerate(matrix) for j, right in enumerate(matrix))):
            raise ValueError("The grid transform must be a proper rotation")

    def to_world(self, xyz):
        return tuple(origin + sum(a * b for a, b in zip(row, xyz)) for origin, row in zip(self.origin, self.matrix))


@dataclass(frozen=True)
class CsvLayout:
    columns: dict[str, CsvColumn] = field(default_factory=dict)
    attribute_aliases: dict[str, str] = field(default_factory=dict)
    grid_to_world: GridTransform | None = None
    encoding: str = 'utf-8-sig'

    def __post_init__(self):
        aliases = dict(self.attribute_aliases)
        if (any(not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9_]{1,4}", name)
                or (not isinstance(full, str) or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", full))
                or full in _FLOAT_COLUMNS for name, full in aliases.items())
                or len({name.casefold() for name in aliases}) != len(aliases)
                or len({name.casefold() for name in aliases.values()}) != len(aliases)):
            raise ValueError("Use a sourced, collision-free mapping of four-character attribute aliases")
        if any(not isinstance(spec, CsvColumn) or name in _FLOAT_COLUMNS and
               (spec.kind != 'float' or spec.default is not None) for name, spec in self.columns.items()):
            raise ValueError("Use typed CSV columns and require numeric geometry without default substitution")
        if self.encoding not in ('utf-8-sig', 'gb18030'):
            raise ValueError('Declare UTF-8 or GB18030 export encoding')
        object.__setattr__(self, "attribute_aliases", MappingProxyType(aliases))
        object.__setattr__(self, "columns", MappingProxyType(dict(self.columns)))


class ManagedReader(Protocol):
    fingerprint: str

    def scan(self, artifact: ImmutableArtifact, *, projection, bounds, filter_fn, batch_rows): ...


@dataclass(frozen=True)
class BlockModelReader:
    artifact: ImmutableArtifact
    track: str
    layout: CsvLayout = field(default_factory=CsvLayout)
    managed_reader: ManagedReader | None = None
    world_coordinates: bool = True

    @classmethod
    def open(cls, immutable_artifact, adapter_fingerprint, *, layout=None, managed_reader=None,
             world_coordinates=True):
        if adapter_fingerprint not in {NATIVE_CSV, MDL_PROBE, MDL_BINARY_V1_V3_V4}:
            if (not isinstance(adapter_fingerprint, str)
                    or not re.fullmatch(r"dotnet_bridge_contract@sha256:[a-f0-9]{64}", adapter_fingerprint)
                    or managed_reader is None or managed_reader.fingerprint != adapter_fingerprint):
                raise ValueError("The managed reader must match the registered version fingerprint")
        try:
            artifact = (immutable_artifact if isinstance(immutable_artifact, ImmutableArtifact)
                        else ImmutableArtifact.pin(immutable_artifact))
        except (ValueError, OSError) as issue:
            if adapter_fingerprint in (MDL_PROBE, MDL_BINARY_V1_V3_V4):
                raise _mdl_problem('The selected MDL artifact could not be verified.') from issue
            raise
        if adapter_fingerprint == MDL_PROBE:
            mdl_binary_probe(artifact)
        elif adapter_fingerprint == MDL_BINARY_V1_V3_V4:
            with artifact.open_binary() as stream:
                _checked_mdl_header(stream)
        return cls(artifact, adapter_fingerprint, layout or CsvLayout(), managed_reader, world_coordinates)

    def probe(self):
        """Inspect the legacy header or verify the complete record section for the direct track."""
        if self.track == MDL_PROBE:
            return mdl_binary_probe(self.artifact)
        if self.track == MDL_BINARY_V1_V3_V4:
            with self.artifact.open_binary() as stream:
                header = _checked_mdl_header(stream)
                records = _mdl_records(stream, header)
                while True:
                    try:
                        next(records)
                    except StopIteration as end:
                        offset, has_audit = end.value
                        return dict(header.metadata(), sha256=self.artifact.sha256, record_layout=self.track,
                                    record_end=offset, has_audit_trail=has_audit)
        raise ValueError("Select an MDL track for an MDL header")

    def scan(self, projection=None, bounds=None, filter_fn=None, batch_rows=50_000):
        """Yield ordered batches. Bounds select world XYZ centroids inclusively."""
        if self.track == MDL_PROBE:
            raise _mdl_problem("The .mdl block record offsets are unregistered for this adapter.")
        if type(batch_rows) is not int or not 1 <= batch_rows <= 50_000:
            raise ValueError("batch_rows must be in 1..50000")
        if bounds is not None:
            bounds = xyz_bounds(bounds)
        if projection is not None:
            if (not isinstance(projection, (list, tuple)) or not projection
                    or any(type(name) is not str for name in projection) or len(set(projection)) != len(projection)):
                raise ValueError("Use unique named projection fields")
            projection = tuple(projection)
        if self.track == NATIVE_CSV:
            yield from self._scan_csv(projection, bounds, filter_fn, batch_rows)
        elif self.track == MDL_BINARY_V1_V3_V4:
            yield from self._scan_mdl(projection, bounds, filter_fn, batch_rows)
        else:
            if self.managed_reader.fingerprint != self.track:
                raise ValueError("Managed reader version changed")
            with self.artifact.open_binary() as stream:
                for batch in self.managed_reader.scan(self.artifact, projection=projection, bounds=bounds,
                                                      filter_fn=filter_fn, batch_rows=batch_rows):
                    self.artifact.check(stream)
                    if not isinstance(batch, (list, tuple)) or not 1 <= len(batch) <= batch_rows:
                        raise ValueError("Managed reader violated the batch contract")
                    yield batch

    def _scan_mdl(self, projection, bounds, filter_fn, batch_rows):
        with self.artifact.open_binary() as stream:
            header = _checked_mdl_header(stream)
            names = (*_GEOMETRY_FIELDS, *(attribute["name"] for attribute in header.attributes))
            if projection is not None and not set(projection) <= set(names):
                raise ValueError("Unknown projection field")
            batch = []
            for local, world, extents, attributes in _mdl_records(stream, header):
                if bounds is not None and any(value < lo or value > hi for value, lo, hi in zip(world, *bounds)):
                    continue
                row = dict(zip(names, (*(world if self.world_coordinates else local), *extents, *attributes)))
                if filter_fn is not None and not filter_fn(MappingProxyType(row)):
                    continue
                batch.append(row if projection is None else {key: row[key] for key in projection})
                if len(batch) == batch_rows:
                    self.artifact.check(stream)
                    yield batch
                    self.artifact.check(stream)
                    batch = []
            if batch:
                self.artifact.check(stream)
                yield batch

    def _scan_csv(self, projection, bounds, filter_fn, batch_rows):
        with self.artifact.open_binary() as binary:
            stream = io.TextIOWrapper(binary, encoding=self.layout.encoding, newline="")
            reader = csv.reader(stream, strict=True)
            try:
                yield from self._csv_batches(reader, binary, projection, bounds, filter_fn, batch_rows)
            except (csv.Error, UnicodeError, ValueError) as issue:
                raise ValueError(f"Invalid native block CSV at line {reader.line_num}: {issue}") from issue
            finally:
                stream.detach()

    def _csv_batches(self, reader, binary, projection, bounds, filter_fn, batch_rows):
        header = [column.strip() for column in next(reader, ())]
        if (not header or len(header) > 1024 or any(not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key) for key in header)
                or not set(self.layout.attribute_aliases) <= set(header)):
            raise ValueError("Invalid header or missing declared attribute aliases")
        names = tuple(_NATIVE_COLUMNS.get(key.casefold(), self.layout.attribute_aliases.get(key, key)) for key in header)
        if (len({key.casefold() for key in names}) != len(names) or not {"x", "y", "z"} <= set(names)
                or set(names) & {"dx", "dy", "dz"} and not {"dx", "dy", "dz"} <= set(names)
                or not set(self.layout.columns) <= set(names)):
            raise ValueError("Duplicate fields, incomplete XYZ/extent layout or missing declared columns")
        if projection is not None and not set(projection) <= set(names):
            raise ValueError("Unknown projection field")
        selected = [names.index(key) for key in projection] if projection is not None else []
        default_float, default_text = CsvColumn("float"), CsvColumn()
        converters = [self.layout.columns.get(name, default_float if name in _FLOAT_COLUMNS else default_text).decode
                      for name in names]
        x, y, z = [names.index(axis) for axis in "xyz"]
        extents = [names.index(key) for key in ("dx", "dy", "dz") if key in names]
        fractions = [names.index(key) for key in ("partial_fraction", "ore_fraction") if key in names]
        batch = []
        for raw in reader:
            if len(raw) != len(names) or any("\0" in value for value in raw):
                raise ValueError("Ragged row or embedded NUL")
            values = [decode(value) for decode, value in zip(converters, raw)]
            xyz = values[x], values[y], values[z]
            if None in xyz:
                raise ValueError("Centroids must be finite numbers")
            if self.layout.grid_to_world:
                xyz = self.layout.grid_to_world.to_world(xyz)
                if any(not math.isfinite(value) for value in xyz):
                    raise ValueError("Transformed centroid is nonfinite")
                values[x], values[y], values[z] = xyz
            if any(values[index] is None or values[index] <= 0 for index in extents):
                raise ValueError("Subblock extents must be positive")
            if any(values[index] is None or not 0 <= values[index] <= 1 for index in fractions):
                raise ValueError("Partial fractions must be in [0,1]")
            if bounds is not None and any(value < lo or value > hi for value, lo, hi in zip(xyz, *bounds)):
                continue
            if filter_fn is not None and not filter_fn(MappingProxyType(dict(zip(names, values)))):
                continue
            batch.append(dict(zip(names, values)) if projection is None else
                         dict(zip(projection, [values[index] for index in selected])))
            if len(batch) == batch_rows:
                self.artifact.check(binary)
                yield batch
                batch = []
        if batch:
            self.artifact.check(binary)
            yield batch


def xyz_bounds(bounds):
    if (not isinstance(bounds, (list, tuple)) or len(bounds) != 2
            or any(not isinstance(row, (list, tuple)) or len(row) != 3 for row in bounds)
            or any(type(value) not in (int, float) or not -1.7976931348623157e308 <= value <= 1.7976931348623157e308
                   for row in bounds for value in row)
            or any(lo > hi for lo, hi in zip(*bounds))):
        raise ValueError("Use finite ordered XYZ lower and upper bounds")
    return tuple(tuple(row) for row in bounds)


def parse_blockmodel_data_header(header, *, layout, signature_size):
    """Read the registered six fields at the start of an identified internal stream."""
    if (layout != INTERNAL_LAYOUT or signature_size != INTERNAL_SIGNATURE_SIZE
            or not isinstance(header, bytes) or len(header) != INTERNAL_HEADER_SIZE):
        raise _mdl_problem("The attribute stream header does not match the registered V1 layout.")
    fields = struct.unpack_from("<6I", header)
    store, size, cols, rows, levels, by_level = fields
    if not (size and cols and rows and levels and by_level in (0, 1)):
        raise _mdl_problem("Invalid dimensions, element size or StoreByLevel in the attribute stream header.")
    return dict(zip(("StoreType", "StoreTypeSize", "Cols", "Rows", "Levels", "StoreByLevel"), fields))


def _unpack_mdl(stream, field_format):
    raw = stream.read(field_format.size)
    if len(raw) != field_format.size:
        raise ValueError("Truncated MDL field")
    return field_format.unpack(raw)


def _mdl_text(stream, *, label=False):
    raw = bytearray()
    while chunk := stream.peek(1):
        end = chunk.find(b"\0")
        if end >= 0:
            raw.extend(stream.read(end + 1)[:-1])
            break
        raw.extend(stream.read(len(chunk)))
    else:
        raise ValueError("Unterminated MDL text")
    if label and any(byte < 32 for byte in raw):
        raise ValueError("MDL name or description contains a control byte")
    try:
        return raw.decode("gb18030")
    except UnicodeDecodeError:
        return raw.decode("utf-8")


@dataclass(frozen=True)
class _MdlHeader:
    version: str
    model_name: str
    description: str
    flags: int | None
    user_lvl: int
    max_lvls: tuple[int, int, int]
    key_size: int
    origin: tuple[float, float, float]
    root_ext: tuple[float, float, float]
    user_ext: tuple[float, float, float]
    matrix: tuple[float, ...] | None
    rotation: GridTransform | None
    extra: int | None
    attributes: tuple[dict, ...]
    calculated_attributes: tuple[dict, ...]
    attribute_groups: tuple[tuple[str, ...], ...]
    record_offset: int

    def metadata(self):
        return dict(magic="### Block Model ###", version=self.version, model_name=self.model_name,
                    description=self.description, flags=self.flags, user_lvl=self.user_lvl, max_lvls=self.max_lvls,
                    key_size=self.key_size, origin=self.origin, root_ext=self.root_ext, user_ext=self.user_ext,
                    rotated=self.rotation is not None, rotation_matrix=self.matrix, extra=self.extra,
                    nattr=len(self.attributes) + len(self.calculated_attributes), attributes=self.attributes,
                    calculated_attributes=self.calculated_attributes, attribute_groups=self.attribute_groups,
                    record_offset=self.record_offset)


def _read_mdl_header(stream):
    if stream.read(len(_MDL_MAGIC)) != _MDL_MAGIC:
        raise ValueError("Unrecognised MDL magic")
    version = _MDL_VERSIONS.get(stream.readline(len(b"Version 4.0\n")))
    if version is None:
        raise ValueError("Unrecognised MDL version")
    suffix = stream.read(1)
    rotated = suffix == b"R"
    if (rotated and stream.read(len(b"otated\n\0")) != b"otated\n\0") or (not rotated and suffix != b"\0"):
        raise ValueError("Invalid MDL version terminator")
    model_name, description = _mdl_text(stream, label=True), _mdl_text(stream, label=True)
    if not model_name:
        raise ValueError("Missing MDL model name")

    flags = _unpack_mdl(stream, _U32)[0] if version == "4.0" else None
    if version == "4.0" and flags not in (1, 2):
        raise ValueError("Unrecognised MDL 4.0 geometry flags")
    if flags == 2:
        user_lvl, *levels = _unpack_mdl(stream, struct.Struct(">4I"))
        max_lvls, key_size = tuple(levels), 8
    else:
        user_lvl, level = _unpack_mdl(stream, struct.Struct(">2I"))
        max_lvls, key_size = (level, level, level), 4
    if max(max_lvls) > 15 or 4 + sum(max_lvls) > 8 * key_size:
        raise ValueError("MDL axis levels exceed the key width")

    xyz = struct.Struct(">3d")
    origin, root_ext = _unpack_mdl(stream, xyz), _unpack_mdl(stream, xyz)
    user_ext = _unpack_mdl(stream, xyz) if version == "4.0" else root_ext
    if not all(map(math.isfinite, (*origin, *root_ext, *user_ext))) or min(*root_ext, *user_ext) <= 0:
        raise ValueError("MDL geometry requires a finite origin and finite positive extents")
    matrix = rotation = None
    if rotated:
        matrix = _unpack_mdl(stream, struct.Struct(">16d"))
        if not all(map(math.isfinite, matrix)):
            raise ValueError("Nonfinite MDL rotation matrix")
        rotation = GridTransform(tuple(matrix[i:i + 3] for i in (0, 4, 8)), origin)
    extra = _unpack_mdl(stream, _U32)[0] if version == "4.0" else None
    nattr, = _unpack_mdl(stream, _U32)

    attributes, calculated_attributes = [], []
    names = set(_GEOMETRY_FIELDS)
    flag_and_decimals = struct.Struct(">Ii")
    for _ in range(nattr):
        name = _mdl_text(stream, label=True)
        canonical = name.casefold()
        if not name or canonical in names:
            raise ValueError("MDL attributes require unique names distinct from geometry fields")
        names.add(canonical)
        aflags, adec = (0, 0) if version == "1.0" else _unpack_mdl(stream, flag_and_decimals)
        if aflags == 1:
            calculated_attributes.append(dict(name=name, adec=adec, expression=_mdl_text(stream)))
            continue
        if aflags != 0:
            raise ValueError("Unrecognised MDL attribute flags")
        atype, = _unpack_mdl(stream, _U32)
        if atype not in _MDL_TYPES:
            raise ValueError("Unrecognised MDL attribute type")
        default = _mdl_text(stream) if atype == 3 else _unpack_mdl(stream, _MDL_TYPES[atype])[0]
        attr_description = "" if version == "1.0" else _mdl_text(stream)
        attributes.append(dict(name=name, atype=atype, adec=adec, default=default, description=attr_description))

    groups = ()
    if version == "4.0":
        ngroups, = _unpack_mdl(stream, _U32)
        groups = tuple(tuple(_mdl_text(stream, label=True) for _ in range(_unpack_mdl(stream, _U32)[0]))
                       for _ in range(ngroups))
    return _MdlHeader(version, model_name, description, flags, user_lvl, max_lvls, key_size,
                      origin, root_ext, user_ext, matrix, rotation, extra, tuple(attributes),
                      tuple(calculated_attributes), groups, stream.tell())


def _checked_mdl_header(stream):
    try:
        return _read_mdl_header(stream)
    except (ValueError, OSError) as issue:
        raise _mdl_problem(f"Invalid MDL binary header ({issue}).") from issue


def _mdl_indices(key, depth, header):
    mx, my, mz = header.max_lvls
    ix = iy = iz = 0
    if header.version == "4.0":
        bit = 4
        for level in range(1, depth + 1):
            if level <= mz:
                iz = (iz << 1) | ((key >> bit) & 1)
                bit += 1
            if level <= my:
                iy = (iy << 1) | ((key >> bit) & 1)
                bit += 1
            if level <= mx:
                ix = (ix << 1) | ((key >> bit) & 1)
                bit += 1
    else:
        for level in range(1, depth + 1):
            octant = (key >> (4 + 3 * (mx - level))) & 7
            ix = (ix << 1) | (octant >> 2)
            iy = (iy << 1) | ((octant >> 1) & 1)
            iz = (iz << 1) | (octant & 1)
    return ix, iy, iz


def _mdl_attribute_values(stream, types, string_table):
    for field_format, atype in types:
        value, = _unpack_mdl(stream, field_format)
        if atype == 3:
            if value == -len(string_table) - 1:
                value = _mdl_text(stream)
                string_table.append(value)
            elif 1 <= value <= len(string_table):
                value = string_table[value - 1]
            else:
                raise ValueError("Invalid MDL string table index")
        yield value


def _mdl_records(stream, header):
    """Read complete records and return the record-end byte offset and audit flag."""
    key_format = _KEY_STRUCTS[header.key_size]
    types = tuple((_MDL_TYPES[attr["atype"]], attr["atype"]) for attr in header.attributes)
    fixed = (struct.Struct(">" + "".join(field_format.format[1:] for field_format, _ in types))
             if all(atype != 3 for _, atype in types) else None)
    max_level = max(header.max_lvls)
    sizes = [tuple(ext / (1 << min(depth, level)) for ext, level in zip(header.root_ext, header.max_lvls))
             for depth in range(max_level + 1)]
    string_table = []
    try:
        while raw_key := stream.read(header.key_size):
            # Inspect only the next key position, even for records with inline strings.
            if raw_key.startswith(_MDL_AUDIT_MARKER):
                record_end = stream.tell() - len(raw_key)
                suffix = raw_key[len(_MDL_AUDIT_MARKER):]
                if header.key_size == 8 and suffix == b"\xff\xff\xff\xff":
                    suffix = b""
                suffix += stream.read(1 + len(_MDL_AUDIT_TAG) - len(suffix))
                if suffix.startswith(_MDL_AUDIT_TAG) or suffix[1:].startswith(_MDL_AUDIT_TAG):
                    return record_end, True
                raise ValueError("Invalid MDL audit trailer marker")
            if len(raw_key) != key_format.size:
                raise ValueError("Truncated MDL block key")
            words = key_format.unpack(raw_key)
            key = words[0] if header.key_size == 4 else words[0] | (words[1] << 32)
            depth = key & 15
            if depth > max_level:
                raise ValueError("MDL block depth exceeds the declared axis levels")
            extents = sizes[depth]
            indices = _mdl_indices(key, depth, header)
            local = tuple(origin + (index + 0.5) * extent for origin, index, extent in
                          zip(header.origin, indices, extents))
            world = (local if header.rotation is None else
                     header.rotation.to_world(tuple(coord - origin for coord, origin in zip(local, header.origin))))
            if min(extents) <= 0 or not all(map(math.isfinite, (*local, *world))):
                raise ValueError("Invalid MDL block extents or centroid")
            values = (_unpack_mdl(stream, fixed) if fixed is not None else
                      tuple(_mdl_attribute_values(stream, types, string_table)))
            yield local, world, extents, values
    except (ValueError, OSError) as issue:
        raise _mdl_problem(f"Invalid MDL block data at byte {stream.tell()} ({issue}).") from issue
    return stream.tell(), False


def mdl_binary_probe(artifact, *, registered_stream_header=None):
    """Inspect the public header and retain the legacy, unregistered record-layout marker."""
    try:
        if not isinstance(artifact, ImmutableArtifact):
            artifact = ImmutableArtifact.pin(artifact)
        with artifact.open_binary() as stream:
            try:
                meta = _read_mdl_header(stream).metadata()
            except ValueError:
                # V4 prefix-only probing also supports unregistered layouts.
                stream.seek(0)
                raw = stream.read(len(MDL_V4_MAGIC) + 16_384)
                if not raw.startswith(MDL_V4_MAGIC):
                    raise
                name, description, payload = raw[len(MDL_V4_MAGIC):].split(b"\x00", 2)
                if not name or not payload or any(byte < 32 for byte in name + description):
                    raise ValueError("Invalid MDL model name or description")
                meta = dict(magic="### Block Model ###", version="4.0", model_name=name.decode("gb18030"),
                            description=description.decode("gb18030"))
        meta.update(sha256=artifact.sha256, record_layout="UNREGISTERED")
    except (ValueError, OSError) as issue:
        raise _mdl_problem("The model lacks a complete, registered MDL 4.0 public header.") from issue
    if registered_stream_header is not None:
        meta["attribute_stream_header"] = parse_blockmodel_data_header(
            registered_stream_header, layout=INTERNAL_LAYOUT, signature_size=INTERNAL_SIGNATURE_SIZE)
    return meta
