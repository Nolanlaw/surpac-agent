"""Streaming LAS 1.2/1.4 XYZ and point attributes, with inert COPC detection."""

from __future__ import annotations

from dataclasses import dataclass
import math
import struct

import numpy as np

from .sidecar_blockmodel import ImmutableArtifact, xyz_bounds


_RECORD_LENGTHS = (20, 28, 26, 34, 57, 63, 30, 36, 38, 59, 67)
_GPS_OFFSET = {1: 20, 3: 20, 4: 20, 5: 20, 6: 22, 7: 22, 8: 22, 9: 22, 10: 22}
_RGB_OFFSET = {2: 20, 3: 28, 5: 28, 7: 30, 8: 30, 10: 30}
_WAVEFORM_OFFSET = {4: 28, 5: 34, 9: 30, 10: 38}
_LENGTH_UNITS = {9001: 'm', 9002: 'ft', 9003: 'us_survey_ft'}


@dataclass(frozen=True)
class LasHeader:
    version: str
    point_format: int
    count: int
    point_offset: int
    record_length: int
    scale: tuple[float, ...]
    offset: tuple[float, ...]
    bounds: tuple[tuple[float, ...], tuple[float, ...]]
    crs: str | None
    horizontal_unit: str | None
    vertical_unit: str | None
    crs_source: str | None
    horizontal_unit_source: str | None
    vertical_unit_source: str | None
    copc: bool
    compressed: bool


def _crs(records):
    wkt = records.get(2112)
    if wkt is not None:
        if not wkt.endswith(b'\0') or not wkt[:-1] or b'\0' in wkt[:-1]:
            raise ValueError('Invalid LAS coordinate-system WKT')
        return wkt[:-1].decode('utf-8'), None, None, 'LAS WKT'
    directory = records.get(34735)
    if directory is None:
        return None, None, None, None
    if len(directory) < 8 or len(directory) % 2:
        raise ValueError('Truncated LAS GeoKey directory')
    words = struct.unpack(f'<{len(directory) // 2}H', directory)
    if len(words) != 4 + 4 * words[3] or words[0] != 1:
        raise ValueError('Invalid LAS GeoKey directory')
    keys = {}
    for key, location, count, value in zip(*[iter(words[4:])] * 4):
        if key in keys:
            raise ValueError('Duplicate GeoKey')
        keys[key] = value if location == 0 and count == 1 else None
    epsg = keys.get(3072) or keys.get(2048)
    return (f'EPSG:{epsg}' if epsg and epsg != 32767 else None,
            _LENGTH_UNITS.get(keys.get(3076)), _LENGTH_UNITS.get(keys.get(4099)), 'LAS GeoKeys')


def _read_records(stream, offset, count, limit, *, extended, records):
    header = struct.Struct('<H16sHQ32s' if extended else '<H16sHH32s')
    if count > min(100_000, (limit - offset) // header.size):
        raise ValueError('Truncated or oversized LAS record directory')
    stream.seek(offset)
    for index in range(count):
        raw = stream.read(header.size)
        if len(raw) != header.size:
            raise ValueError('Truncated LAS VLR/EVLR header')
        _, user, record_id, length, _ = header.unpack(raw)
        start = stream.tell()
        if start + length > limit:
            raise ValueError('Truncated LAS VLR/EVLR payload')
        user = user.rstrip(b'\0 ')
        key = ('copc' if user == b'copc' and record_id == 1 else
               record_id if user == b'LASF_Projection' and record_id in (2112, 34735) else None)
        if key is not None:
            if key in records or length > 1024**2:
                raise ValueError('Duplicate or oversized LAS spatial metadata record')
            if key == 'copc' and (extended or index != 0 or length != 160):
                raise ValueError('Invalid COPC information VLR')
            records[key] = stream.read(length)
        stream.seek(start + length)


def _header(stream, size, *, crs, horizontal_unit, vertical_unit):
    data = stream.read(375)
    if len(data) < 227 or data[:4] != b'LASF' or tuple(data[24:26]) not in ((1, 2), (1, 4)):
        raise ValueError('Expected an intact LAS 1.2 or 1.4 public header')
    minor = data[25]
    header_len, offset, vlrs = struct.unpack_from('<HII', data, 94)
    if not (375 if minor == 4 else 227) <= header_len <= offset <= size:
        raise ValueError('LAS header/point offsets do not fit this file')
    raw_format, record_len, legacy_count = struct.unpack_from('<BHI', data, 104)
    point_format, compressed = raw_format & 63, bool(raw_format & 128)
    if (raw_format & 64 or point_format > (10 if minor == 4 else 3)
            or record_len < _RECORD_LENGTHS[point_format]):
        raise ValueError('Invalid LAS point record format or record length')
    scale = struct.unpack_from('<3d', data, 131)
    base = struct.unpack_from('<3d', data, 155)
    extrema = struct.unpack_from('<6d', data, 179)
    bounds = xyz_bounds((extrema[1::2], extrema[::2]))
    if any(not math.isfinite(value) or value <= 0 for value in scale) or not all(map(math.isfinite, base)):
        raise ValueError('Invalid LAS coordinate scale or offset')
    count, wave_offset, evlr_start, evlr_count = legacy_count, 0, 0, 0
    if minor == 4:
        wave_offset, evlr_start, evlr_count, count = struct.unpack_from('<QQIQ', data, 227)
        if (point_format >= 6 and legacy_count or legacy_count and count and legacy_count != count
                or bool(evlr_count) != bool(evlr_start)):
            raise ValueError('Conflicting LAS 1.4 record offsets or counts')
        if not count and point_format < 6:
            count = legacy_count
    points_end = offset if compressed else offset + count * record_len
    if (points_end > size or compressed and count and offset == size or any(location and not points_end <= location < size
                                 for location in (wave_offset, evlr_start))):
        raise ValueError('Truncated LAS point records or invalid waveform/EVLR offset')
    records = {}
    _read_records(stream, header_len, vlrs, offset, extended=False, records=records)
    if evlr_count:
        _read_records(stream, evlr_start, evlr_count, size, extended=True, records=records)
    copc = 'copc' in records
    if copc:
        root_offset, root_size = struct.unpack_from('<QQ', records['copc'], 40)
        if (minor != 4 or point_format not in (6, 7, 8) or not compressed or not count
                or not root_size or root_offset < offset or root_offset + root_size > size):
            raise ValueError('Invalid or truncated COPC hierarchy reference')
    embedded_crs, embedded_horizontal, embedded_vertical, source = _crs(records)
    selected, sources = [], []
    for explicit, embedded in zip((crs, horizontal_unit, vertical_unit),
                                  (embedded_crs, embedded_horizontal, embedded_vertical)):
        if explicit is not None and (type(explicit) is not str or not explicit.strip()
                                     or embedded is not None and embedded != explicit):
            raise ValueError('Explicit CRS or units conflict with the LAS metadata')
        selected.append(embedded if embedded is not None else explicit)
        sources.append(source if embedded is not None else 'caller declaration' if explicit is not None else None)
    return LasHeader(f'1.{minor}', point_format, count, offset, record_len, scale, base,
                     bounds, *selected, *sources, copc, compressed)


def _point_dtype(point_format, record_length):
    fields = [('raw_x', '<i4', 0), ('raw_y', '<i4', 4), ('raw_z', '<i4', 8), ('intensity', '<u2', 12),
              ('return_bits', 'u1', 14)]
    if point_format < 6:
        fields += [('class_bits', 'u1', 15), ('scan_angle', 'i1', 16), ('user_data', 'u1', 17),
                   ('point_source_id', '<u2', 18)]
    else:
        fields += [('flag_bits', 'u1', 15), ('classification', 'u1', 16), ('user_data', 'u1', 17),
                   ('scan_angle', '<i2', 18), ('point_source_id', '<u2', 20)]
    if point_format in _GPS_OFFSET:
        fields.append(('gps_time', '<f8', _GPS_OFFSET[point_format]))
    if point_format in _RGB_OFFSET:
        start = _RGB_OFFSET[point_format]
        fields += [(key, '<u2', start + 2 * i) for i, key in enumerate(('red', 'green', 'blue'))]
    if point_format in (8, 10):
        fields.append(('nir', '<u2', _RGB_OFFSET[point_format] + 6))
    if point_format in _WAVEFORM_OFFSET:
        start = _WAVEFORM_OFFSET[point_format]
        fields += [(key, dtype, start + at) for key, dtype, at in (
            ('wave_packet_index', 'u1', 0), ('wave_byte_offset', '<u8', 1), ('wave_size', '<u4', 9),
            ('wave_return_location', '<f4', 13), ('wave_xt', '<f4', 17), ('wave_yt', '<f4', 21), ('wave_zt', '<f4', 25))]
    names, formats, offsets = zip(*fields)
    return np.dtype(dict(names=names, formats=formats, offsets=offsets, itemsize=record_length))


class PointCloudReader:
    def __init__(self, artifact, *, crs=None, horizontal_unit=None, vertical_unit=None):
        self.artifact = artifact if isinstance(artifact, ImmutableArtifact) else ImmutableArtifact.pin(artifact)
        with self.artifact.open_binary() as stream:
            self.header = _header(stream, self.artifact.identity[2], crs=crs,
                                  horizontal_unit=horizontal_unit, vertical_unit=vertical_unit)

    @classmethod
    def open(cls, artifact, **spatial_reference):
        return cls(artifact, **spatial_reference)

    def scan(self, bounds=None, *, projection=None, batch_rows=50_000):
        """Yield array columns in point-record order, filtered by inclusive world XYZ bounds."""
        if type(batch_rows) is not int or not 1 <= batch_rows <= 500_000:
            raise ValueError('batch_rows must be in 1..500000')
        header = self.header
        if header.compressed:
            raise ValueError('Use a verified LAZ/COPC decoder or an uncompressed LAS export')
        bounds = xyz_bounds(bounds) if bounds is not None else None
        point_format = header.point_format
        dtype = _point_dtype(point_format, header.record_length)
        decoded = ('x', 'y', 'z', 'classification_flags', 'scan_direction', 'edge_of_flight_line',
                   'return_number', 'number_of_returns')
        if point_format >= 6:
            decoded += ('scanner_channel',)
        else:
            decoded += ('classification',)
        visible = decoded + tuple(name for name in dtype.names if name not in
                                  {'raw_x', 'raw_y', 'raw_z', 'return_bits', 'class_bits', 'flag_bits'})
        if projection is not None and (not isinstance(projection, (list, tuple)) or not projection
                or any(type(name) is not str or name not in visible for name in projection)
                or len(projection) != len(set(projection))):
            raise ValueError('Use unique LAS projection fields present in the selected point format')
        with self.artifact.open_binary() as stream:
            stream.seek(header.point_offset)
            # Bound the byte buffer as well as the row count, including extra bytes.
            batch_rows = min(batch_rows, max(1, (16 * 1024**2) // header.record_length))
            for start in range(0, header.count, batch_rows):
                n = min(batch_rows, header.count - start)
                raw = stream.read(n * header.record_length)
                if len(raw) != n * header.record_length:
                    raise ValueError('Truncated LAS point records')
                points = np.frombuffer(raw, dtype=dtype)
                columns = {axis: points['raw_' + axis] * scale + offset
                           for axis, scale, offset in zip('xyz', header.scale, header.offset)}
                if not all(np.isfinite(values).all() for values in columns.values()):
                    raise ValueError('Nonfinite scaled LAS coordinates')
                mask = None
                if bounds is not None:
                    mask = np.ones(n, dtype=bool)
                    for axis, lo, hi in zip('xyz', *bounds):
                        mask &= (columns[axis] >= lo) & (columns[axis] <= hi)
                    if not mask.any():
                        continue
                modern = point_format >= 6
                return_bits = points['return_bits']
                flags = points['flag_bits'] if modern else return_bits
                columns.update({name: points[name] for name in visible if name in dtype.names})
                columns.update(classification_flags=(flags & 15) if modern else points['class_bits'] >> 5,
                               scan_direction=(flags >> 6) & 1, edge_of_flight_line=flags >> 7,
                               return_number=return_bits & (15 if modern else 7),
                               number_of_returns=(return_bits >> (4 if modern else 3)) & (15 if modern else 7))
                if modern:
                    columns.update(scanner_channel=(flags >> 4) & 3, scan_angle=points['scan_angle'] * 0.006)
                else:
                    columns['classification'] = points['class_bits'] & 31
                self.artifact.check(stream)
                yield {name: columns[name] if mask is None else columns[name][mask] for name in projection or visible}


def cms_signed_deviation(observed, design, outward_normals, *, length_unit, tolerance=0.0):
    """Summarise matched point pairs projected onto the design's outward normals."""
    measured, reference, normals = (np.asarray(array, dtype=float) for array in (observed, design, outward_normals))
    if (measured.ndim != 2 or measured.shape[1] != 3 or measured.shape != reference.shape
            or measured.shape != normals.shape or not measured.size or not isinstance(length_unit, str)
            or not length_unit.strip() or not math.isfinite(tolerance) or tolerance < 0
            or not all(np.isfinite(array).all() for array in (measured, reference, normals))):
        raise ValueError('Supply finite paired XYZ, nonnegative tolerance and the design length unit')
    length = np.linalg.norm(normals, axis=1)
    if not np.isfinite(length).all() or (length == 0).any():
        raise ValueError('Each design normal must specify an outward direction')
    deviation = np.einsum('ij,ij->i', measured - reference, normals / length[:, None])
    rms = float(np.sqrt(np.mean(np.square(deviation))))
    mean = float(np.mean(deviation))
    if not (math.isfinite(rms) and math.isfinite(mean)):
        raise ValueError('The signed deviations exceed finite numeric range')
    over, under = deviation > tolerance, deviation < -tolerance
    return dict(length_unit=length_unit, count=len(deviation), overbreak=int(over.sum()), underbreak=int(under.sum()),
                within_tolerance=int((~(over | under)).sum()), minimum=float(deviation.min()),
                maximum=float(deviation.max()), mean=mean, rms=rms)
