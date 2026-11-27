"""Topology and geometric embedding of indexed triangular solids."""

from collections import Counter, defaultdict
from itertools import combinations
from math import fsum

import numpy as np
from shapely.geometry import LineString, Point, Polygon, box
from shapely.strtree import STRtree

from .phase3_inputs import integer, positive, provenance, vector


def mesh_arrays(vertices, triangles):
    points = np.array([vector(point, "vertex xyz") for point in vertices], dtype=float)
    if not len(points) or not len(triangles):
        raise ValueError("Supply a mesh of vertices and indexed triangles")
    indices = np.array([vector(face, "triangle indices",
                               check=lambda val, key: integer(val, key, maximum=len(points)-1))
                        for face in triangles], dtype=int)
    return points, indices


def _components(nodes, adjacency):
    pending = set(nodes)
    groups = []
    for first in nodes:
        if first not in pending:
            continue
        stack = [first]
        pending.remove(first)
        group = []
        while stack:
            node = stack.pop()
            group.append(node)
            for neighbor in adjacency[node]:
                if neighbor in pending:
                    pending.remove(neighbor)
                    stack.append(neighbor)
        groups.append(sorted(group))
    return groups


def _manifold_link(links):
    adjacency = defaultdict(set)
    degree = Counter()
    for a, b in links:
        degree.update((a, b))
        adjacency[a].add(b)
        adjacency[b].add(a)
    return (all(value in (1, 2) for value in degree.values())
            and sum(value == 1 for value in degree.values()) in (0, 2)
            and len(_components(degree, adjacency)) == 1)


def _links(triangles, face_ids):
    link = defaultdict(list)
    for face in face_ids:
        a, b, c = map(int, triangles[face])
        link[a].append((b, c))
        link[b].append((c, a))
        link[c].append((a, b))
    return link


def _orientation_possible(group, relations):
    directions = {group[0]: 1}
    stack = [group[0]]
    while stack:
        face = stack.pop()
        for neighbor, relation in relations[face]:
            expected = directions[face] * relation
            if neighbor in directions:
                if directions[neighbor] != expected:
                    return False
            else:
                directions[neighbor] = expected
                stack.append(neighbor)
    return True


def _section_interval(tri, distances, axis, tolerance):
    points = [p for p, d in zip(tri, distances) if abs(d) <= tolerance]
    for i, j in ((0, 1), (1, 2), (2, 0)):
        a, b = distances[i], distances[j]
        if (a < -tolerance and b > tolerance) or (b < -tolerance and a > tolerance):
            points.append(tri[i] + (tri[j]-tri[i]) * (a/(a-b)))
    if not points:
        return None
    projections = np.asarray(points) @ axis
    return float(np.min(projections)), float(np.max(projections))


def _triangles_intersect(first, second, tolerance, shared=()):
    """Plane sections for skew faces and polygon overlay for coplanar faces."""
    origin = first[0]
    a, b = first-origin, second-origin
    normal_a = np.cross(a[1], a[2])
    normal_b = np.cross(b[1]-b[0], b[2]-b[0])
    normal_a /= np.linalg.norm(normal_a)
    normal_b /= np.linalg.norm(normal_b)
    db = b @ normal_a
    da = (a-b[0]) @ normal_b
    if min(db) > tolerance or max(db) < -tolerance or min(da) > tolerance or max(da) < -tolerance:
        return False
    if np.all(np.abs(db) <= tolerance) and np.all(np.abs(da) <= tolerance):
        keep = np.arange(3) != np.argmax(abs(normal_a))
        overlap = Polygon(a[:, keep]).intersection(Polygon(b[:, keep]))
        if overlap.is_empty:
            return False
        if not len(shared):
            return True
        expected = (np.asarray(shared) - origin)[:, keep]
        boundary = Point(expected[0]) if len(expected) == 1 else LineString(expected)
        return not boundary.buffer(tolerance).covers(overlap)
    if len(shared) == 2:
        # Two distinct planes with a shared edge only meet along that edge.
        return False
    axis = np.cross(normal_a, normal_b)
    length = float(np.linalg.norm(axis))
    if not length:
        return False
    axis /= length
    left = _section_interval(a, da, axis, tolerance)
    right = _section_interval(b, db, axis, tolerance)
    if left is None or right is None:
        return False
    lo, hi = max(left[0], right[0]), min(left[1], right[1])
    if lo > hi+tolerance:
        return False
    if not len(shared):
        return True
    expected = float((shared[0]-origin) @ axis)
    return lo < expected-tolerance or hi > expected+tolerance


def _self_intersections(points, indices, active, tolerance):
    if not active:
        return []
    triangles = points[indices[active]]
    lower = triangles.min(axis=1)
    upper = triangles.max(axis=1)
    tree = STRtree([box(lo[0], lo[1], hi[0], hi[1]) for lo, hi in zip(lower, upper)])
    intersections = []
    for i, (low, high) in enumerate(zip(lower, upper)):
        envelope = box(low[0]-tolerance, low[1]-tolerance, high[0]+tolerance, high[1]+tolerance)
        for j in sorted(tree.query(envelope)):
            if j <= i or low[2] > upper[j, 2]+tolerance or high[2] < lower[j, 2]-tolerance:
                continue
            first, second = active[i], active[j]
            shared = list(set(indices[first]) & set(indices[second]))
            if _triangles_intersect(triangles[i], triangles[j], tolerance, points[shared]):
                intersections.append([first, second])
    return intersections


def point_inside_solid(point, faces):
    """Solid-angle winding for a point off the boundary of an oriented mesh."""
    a, b, c = (faces-point).transpose(1, 0, 2)
    la, lb, lc = (np.linalg.norm(v, axis=1) for v in (a, b, c))
    det = np.einsum("ij,ij->i", a, np.cross(b, c))
    denom = la*lb*lc + np.einsum("ij,ij->i", a, b)*lc + np.einsum("ij,ij->i", b, c)*la + np.einsum("ij,ij->i", c, a)*lb
    return abs(fsum(np.arctan2(det, denom))) > np.pi


def _shell_report(points, indices, group, relations, boundary, nonmanifold):
    groupset = set(group)
    links = _links(indices, group)
    edge_total = len({(min(a, b), max(a, b)) for face in indices[group].tolist()
                      for a, b in zip(face, face[1:]+face[:1])})
    chi = len(links)-edge_total+len(group)
    closed = not groupset.intersection(boundary)
    manifold = not groupset.intersection(nonmanifold) and all(map(_manifold_link, links.values()))
    orientable = manifold and _orientation_possible(group, relations)
    local = points[indices[group]] - points[indices[group[0], 0]]
    a, b, c = local.transpose(1, 0, 2)
    volume = fsum(np.einsum("ij,ij->i", a, np.cross(b, c))) / 6.0 if closed else None
    return dict(triangle_ids=group, vertex_count=len(links), edge_count=edge_total, face_count=len(group),
                euler_characteristic=chi, genus=(2-chi)//2 if closed and orientable else None,
                orientable=orientable, closed=closed, signed_volume_m3=volume,
                nesting_depth=None, orientation_matches_nesting=None)


def inspect_solid_topology(vertices, triangles, *, tolerance_m=1e-9):
    """Inspect edge, vertex link, shell orientation and triangle-intersection invariants."""
    tolerance = positive(tolerance_m, "mesh tolerance")
    points, indices = mesh_arrays(vertices, triangles)
    edges = defaultdict(list)
    active, degenerate, duplicates = [], [], []
    seen = {}
    for i, (a, b, c) in enumerate(indices.tolist()):
        lengths = [np.linalg.norm(points[u]-points[v]) for u, v in ((a, b), (b, c), (c, a))]
        normal = np.cross(points[b]-points[a], points[c]-points[a])
        if len({a, b, c}) != 3 or np.linalg.norm(normal) <= tolerance*max(lengths):
            degenerate.append(i)
            continue
        face_key = tuple(sorted((a, b, c)))
        if face_key in seen:
            duplicates.append([seen[face_key], i])
            continue
        seen[face_key] = i
        active.append(i)
        for u, v in ((a, b), (b, c), (c, a)):
            edges[(min(u, v), max(u, v))].append((i, u < v))

    adjacency = defaultdict(set)
    relations = defaultdict(list)
    boundary, nonmanifold, inconsistent = [], [], []
    on_boundary, on_nonmanifold = set(), set()
    for edge, uses in edges.items():
        if len(uses) == 1:
            boundary.append(list(edge))
            on_boundary.add(uses[0][0])
        elif len(uses) > 2:
            nonmanifold.append(list(edge))
            on_nonmanifold.update(face for face, _ in uses)
        for (face, direction), (neighbor, adjacent_direction) in zip(uses, uses[1:]):
            adjacency[face].add(neighbor)
            adjacency[neighbor].add(face)
            relation = -1 if direction == adjacent_direction else 1
            relations[face].append((neighbor, relation))
            relations[neighbor].append((face, relation))
        if len(uses) == 2 and uses[0][1] == uses[1][1]:
            inconsistent.append(list(edge))

    links = _links(indices, active)
    bad_vertices = [vertex for vertex, link in sorted(links.items()) if not _manifold_link(link)]
    groups = _components(active, adjacency)
    shells = [_shell_report(points, indices, group, relations, on_boundary, on_nonmanifold) for group in groups]
    intersections = _self_intersections(points, indices, active, tolerance)
    closed = bool(active) and not boundary
    manifold = bool(active) and not (degenerate or duplicates or nonmanifold or bad_vertices)
    embedding = manifold and closed and not intersections and not inconsistent
    total_volume = None
    if embedding:
        components = [points[indices[group]] for group in groups]
        bounds = [(faces.min(axis=(0, 1)), faces.max(axis=(0, 1))) for faces in components]
        for i, (shell, faces) in enumerate(zip(shells, components)):
            point = faces[0, 0]
            depth = sum(point_inside_solid(point, other)
                        for j, (other, (low, high)) in enumerate(zip(components, bounds))
                        if j != i and np.all(point > low) and np.all(point < high))
            signed = shell["signed_volume_m3"]
            shell.update(nesting_depth=depth, orientation_matches_nesting=(signed * (-1)**depth > 0))
        total_volume = fsum(row["signed_volume_m3"] for row in shells)
    return dict(valid=embedding and all(row["orientation_matches_nesting"] for row in shells),
                closed=closed, manifold=manifold, consistent_winding=not inconsistent,
                boundary_edges=boundary, non_manifold_edges=nonmanifold, inconsistent_edges=inconsistent,
                non_manifold_vertices=bad_vertices, degenerate_faces=degenerate, duplicate_face_pairs=duplicates,
                unused_vertices=sorted(set(range(len(points)))-links.keys()),
                self_intersecting_face_pairs=intersections,
                self_intersecting_faces=sorted({i for pair in intersections for i in pair}),
                shell_count=len(shells), shells=shells, signed_volume_m3=total_volume, tolerance_m=tolerance,
                provenance=provenance("indexed vertex link and AABB-pruned triangle intersections",
                                      vertices=vertices, triangles=triangles, tolerance_m=tolerance))


def _point_segment_distance(point, a, b):
    u = b-a
    t = np.clip((point-a) @ u/(u @ u), 0, 1)
    return float(np.linalg.norm(point-a-t*u))


def point_triangle_distance(point, triangle):
    """Euclidean distance from a point to a nondegenerate triangle."""
    a, b, c = triangle
    n = np.cross(b-a, c-a)
    unit = n / np.linalg.norm(n)
    height = float((point-a) @ unit)
    plane = point-height*unit
    if all(np.cross(end-start, plane-start) @ unit >= 0 for start, end in ((a, b), (b, c), (c, a))):
        return abs(height)
    return min(_point_segment_distance(point, start, end) for start, end in ((a, b), (b, c), (c, a)))


def _segment_distance(a, b, c, d):
    u, v = b-a, d-c
    normal = np.cross(u, v)
    den = float(normal @ normal)
    if den > 0.0:
        t = float(np.cross(c-a, v) @ normal / den)
        s = float(np.cross(c-a, u) @ normal / den)
        if 0 <= t <= 1 and 0 <= s <= 1:
            return float(np.linalg.norm(a+t*u-c-s*v))
    return min(_point_segment_distance(a, c, d), _point_segment_distance(b, c, d),
               _point_segment_distance(c, a, b), _point_segment_distance(d, a, b))


def triangle_distance(first, second, tolerance):
    if _triangles_intersect(first, second, tolerance):
        return 0.0
    edges = ((0, 1), (1, 2), (2, 0))
    return min(
        *(point_triangle_distance(point, second) for point in first),
        *(point_triangle_distance(point, first) for point in second),
        *(_segment_distance(first[a], first[b], second[c], second[d]) for a, b in edges for c, d in edges),
    )
