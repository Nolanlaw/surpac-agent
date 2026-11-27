"""Loft geological section rings and repair indexed triangular meshes."""

from collections import Counter, defaultdict, deque
from itertools import product
from math import dist, floor, fsum

import numpy as np
from shapely.geometry import Polygon

from .phase3_inputs import integer, positive, vector
from .solid_topology import inspect_solid_topology, mesh_arrays


def _project_polygon(points, tolerance):
    local = points - points[0]
    centered = local - local.mean(axis=0)
    axes = np.linalg.svd(centered, full_matrices=False)[2][:2]
    projected = centered @ axes.T
    polygon = Polygon(projected)
    edges = np.roll(projected, -1, axis=0) - projected
    if not polygon.is_valid or polygon.area <= tolerance * np.linalg.norm(edges, axis=1).max():
        raise ValueError("A polygon must have a simple projection with positive area")
    normal = np.cross(*axes)
    return projected, normal if polygon.exterior.is_ccw else -normal


def _cross_2d(first, second):
    return first[..., 0] * second[..., 1] - first[..., 1] * second[..., 0]


def _ear_clip(points, tolerance):
    projected, _ = _project_polygon(points, tolerance)
    winding = 1 if fsum(_cross_2d(projected, np.roll(projected, -1, axis=0))) > 0 else -1
    active = list(range(len(projected)))
    triangles = []

    def convex(a, b, c):
        longest_edge = max(np.linalg.norm(b-a), np.linalg.norm(c-b), np.linalg.norm(a-c))
        return winding * _cross_2d(b-a, c-a) > tolerance * longest_edge

    while len(active) > 3:
        for index, middle in enumerate(active):
            triangle = (active[index-1], middle, active[(index+1) % len(active)])
            a, b, c = projected[list(triangle)]
            if not convex(a, b, c):
                continue
            others = projected[[vertex for vertex in active if vertex not in triangle]]
            inside = np.ones(len(others), dtype=bool)
            for start, end in ((a, b), (b, c), (c, a)):
                edge = end - start
                inside &= winding * _cross_2d(edge, others-start) >= -tolerance * np.linalg.norm(edge)
            if not inside.any():
                triangles.append(triangle)
                active.pop(index)
                break
        else:
            raise ValueError("Polygon cannot be triangulated within the selected tolerance")
    if not convex(*projected[active]):
        raise ValueError("Polygon has a degenerate final triangle")
    triangles.append(tuple(active))
    return triangles


def _section_ring(section, tolerance):
    points = [vector(point, "section xyz") for point in section]
    while len(points) > 1 and dist(points[0], points[-1]) <= tolerance:
        points.pop()
    if len(points) < 3 or any(dist(a, b) <= tolerance for a, b in zip(points, points[1:] + points[:1])):
        raise ValueError("A section needs at least three vertices and distinct consecutive points")
    return np.asarray(points, dtype=float)


def _resample_ring(points, count):
    closed = np.concatenate((points, points[:1]))
    lengths = np.linalg.norm(np.diff(closed, axis=0), axis=1)
    positions = np.concatenate(([0.0], np.cumsum(lengths)))
    samples = np.linspace(0, positions[-1], count, endpoint=False)
    return np.column_stack([np.interp(samples, positions, coordinate) for coordinate in closed.T])


def _reverse(face):
    return (face[0], face[2], face[1])


def _signed_volume(points, faces):
    local = points[np.asarray(faces)] - points[faces[0][0]]
    a, b, c = local.transpose(1, 0, 2)
    return fsum(np.einsum("ij,ij->i", a, np.cross(b, c))) / 6.0


def loft_geological_sections(sections, *, cap_ends=True, resample_points=None, tolerance_m=1e-9):
    """Loft ordered XYZ section rings using an integer cyclic correspondence."""
    if not isinstance(cap_ends, bool):
        raise ValueError("cap_ends must be a boolean")
    tolerance = positive(tolerance_m, "loft tolerance")
    rings = [_section_ring(section, tolerance) for section in sections]
    if len(rings) < 2:
        raise ValueError("Supply at least two ordered sections")
    counts = {len(ring) for ring in rings}
    resample = resample_points is not None or len(counts) > 1
    count = (integer(resample_points, "resample points", minimum=3)
             if resample_points is not None else max(counts))
    centers = [ring[0] + (ring-ring[0]).mean(axis=0) for ring in rings]
    for i, ring in enumerate(rings):
        _, normal = _project_polygon(ring, tolerance)
        progression = centers[min(i+1, len(rings)-1)] - centers[max(i-1, 0)]
        if normal @ progression < 0:
            ring = np.concatenate((ring[:1], ring[:0:-1]))
        if resample:
            ring = _resample_ring(ring, count)
            _project_polygon(ring, tolerance)
        if i:
            previous = rings[i-1]
            shift = min(range(count), key=lambda k: np.sum((previous - np.roll(ring, -k, axis=0))**2))
            ring = np.roll(ring, -shift, axis=0)
        rings[i] = ring

    points = np.concatenate(rings)
    triangles = []
    for offset in range(0, len(points)-count, count):
        for i in range(count):
            a, b = offset + i, offset + (i+1) % count
            c, d = a + count, b + count
            ad, bc = points[a] - points[d], points[b] - points[c]
            if ad @ ad <= bc @ bc:
                triangles.extend(((a, b, d), (a, d, c)))
            else:
                triangles.extend(((a, b, c), (b, d, c)))
    if cap_ends:
        triangles.extend(_reverse(face) for face in _ear_clip(rings[0], tolerance))
        offset = len(points) - count
        triangles.extend(tuple(offset + index for index in face) for face in _ear_clip(rings[-1], tolerance))
        if _signed_volume(points, triangles) < 0:
            triangles = [_reverse(face) for face in triangles]
    vertices = points.tolist()
    faces = [list(face) for face in triangles]
    return dict(vertices=vertices, triangles=faces,
                topology=inspect_solid_topology(vertices, faces, tolerance_m=tolerance))


_NEIGHBOR_CELLS = tuple(product((-1, 0, 1), repeat=3))


def _weld(points, tolerance):
    """Keep the first representative with each move bounded by the tolerance."""
    cells = defaultdict(list)
    welded, remap = [], []
    origin = points[0]
    for point in points:
        x, y, z = (floor(value / tolerance) for value in point-origin)
        representative = min(
            (index for dx, dy, dz in _NEIGHBOR_CELLS
             for index in cells.get((x+dx, y+dy, z+dz), ()) if dist(point, welded[index]) <= tolerance),
            default=None,
        )
        if representative is None:
            representative = len(welded)
            cells[(x, y, z)].append(representative)
            welded.append(point)
        remap.append(representative)
    return np.asarray(welded), remap


def _clean_faces(points, indices, remap, tolerance):
    faces, seen = [], set()
    degenerate = duplicate = 0
    for original in indices:
        face = tuple(remap[index] for index in original)
        a, b, c = points[list(face)]
        longest_edge = max(dist(a, b), dist(b, c), dist(c, a))
        if np.linalg.norm(np.cross(b-a, c-a)) <= tolerance * longest_edge:
            degenerate += 1
            continue
        key = tuple(sorted(face))
        if key in seen:
            duplicate += 1
            continue
        seen.add(key)
        faces.append(face)
    return faces, degenerate, duplicate


def _directed_edges(face):
    a, b, c = face
    return ((a, b), (b, c), (c, a))


def _edge_key(a, b):
    return (min(a, b), max(a, b))


def _edge_uses(faces):
    edges = defaultdict(list)
    for i, face in enumerate(faces):
        for a, b in _directed_edges(face):
            edges[_edge_key(a, b)].append((i, a, b))
    return edges


def _orient_shells(points, faces):
    edges = _edge_uses(faces)
    adjacent = defaultdict(list)
    for uses in edges.values():
        if len(uses) == 2:
            (first, a, _), (second, c, _) = uses
            adjacent[first].append((second, a == c))
            adjacent[second].append((first, a == c))
    flips = {}
    reversed_shells = 0
    for seed in range(len(faces)):
        if seed in flips:
            continue
        flips[seed] = False
        queue = deque([seed])
        shell = []
        orientable = True
        while queue:
            face = queue.popleft()
            shell.append(face)
            for neighbor, same_direction in adjacent[face]:
                expected = flips[face] ^ same_direction
                if neighbor not in flips:
                    flips[neighbor] = expected
                    queue.append(neighbor)
                elif flips[neighbor] != expected:
                    orientable = False
        if not orientable:
            continue
        for face in shell:
            if flips[face]:
                faces[face] = _reverse(faces[face])
        closed = all(len(edges[_edge_key(a, b)]) == 2 for face in shell for a, b in _directed_edges(faces[face]))
        if closed and _signed_volume(points, [faces[face] for face in shell]) < 0:
            for face in shell:
                faces[face] = _reverse(faces[face])
            reversed_shells += 1
    return reversed_shells


def _boundary_rings(edges):
    outgoing = defaultdict(list)
    incoming = Counter()
    for uses in edges.values():
        if len(uses) == 1:
            _, a, b = uses[0]
            outgoing[a].append(b)
            incoming[b] += 1
    successor = {a: targets[0] for a, targets in outgoing.items() if len(targets) == incoming[a] == 1}
    visited = set()
    for start in successor:
        ring = []
        vertex = start
        while vertex in successor and vertex not in visited:
            visited.add(vertex)
            ring.append(vertex)
            vertex = successor[vertex]
        if vertex == start and len(ring) >= 3:
            yield ring[::-1]


def _cap_holes(points, faces, tolerance):
    edges = _edge_uses(faces)
    existing = {tuple(sorted(face)) for face in faces}
    loops = added = 0
    for ring in _boundary_rings(edges):
        try:
            cap = [tuple(ring[i] for i in face) for face in _ear_clip(points[ring], tolerance)]
        except ValueError:
            continue
        cap_edges = Counter(_edge_key(a, b) for face in cap for a, b in _directed_edges(face))
        if (any(tuple(sorted(face)) in existing for face in cap)
                or any(count + len(edges.get(edge, ())) > 2 for edge, count in cap_edges.items())):
            continue
        faces.extend(cap)
        loops += 1
        added += len(cap)
    return loops, added


def repair_triangular_mesh(vertices, triangles, *, weld_tolerance_m=1e-9, close_holes=True):
    """Repair weldable and orientable shells, documenting remaining defects."""
    if not isinstance(close_holes, bool):
        raise ValueError("close_holes must be a boolean")
    tolerance = positive(weld_tolerance_m, "weld tolerance")
    points, indices = mesh_arrays(vertices, triangles)
    before = inspect_solid_topology(points.tolist(), indices.tolist(), tolerance_m=tolerance)
    welded, remap = _weld(points, tolerance)
    faces, degenerate, duplicate = _clean_faces(welded, indices, remap, tolerance)
    if not faces:
        raise ValueError("Mesh repair removed every triangle")
    original_faces = faces.copy()
    reversed_shells = _orient_shells(welded, faces)
    loops, added = _cap_holes(welded, faces, tolerance) if close_holes else (0, 0)
    if added:
        reversed_shells += _orient_shells(welded, faces)
    used = sorted({index for face in faces for index in face})
    compact = {old: new for new, old in enumerate(used)}
    repaired_vertices = welded[used].tolist()
    repaired_faces = [[compact[index] for index in face] for face in faces]
    after = inspect_solid_topology(repaired_vertices, repaired_faces, tolerance_m=tolerance)
    stats = dict(welded_vertices=len(points)-len(welded), removed_unused_vertices=len(welded)-len(used),
                 removed_degenerate_faces=degenerate, removed_duplicate_faces=duplicate,
                 reoriented_faces=sum(original != fixed for original, fixed in zip(original_faces, faces)),
                 closed_boundary_loops=loops, added_cap_faces=added, reversed_closed_shells=reversed_shells)
    return dict(vertices=repaired_vertices, triangles=repaired_faces, before_topology=before,
                after_topology=after, repair_stats=stats)
