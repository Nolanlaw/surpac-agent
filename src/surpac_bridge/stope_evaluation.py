"""Intersect SSO wireframes with sub-blocks and audit economic support."""

from itertools import combinations, pairwise
from math import fsum

import numpy as np
from shapely.geometry import box
from shapely.strtree import STRtree

from .phase3_inputs import finite, index_rows, positive, provenance, vector
from .solid_topology import inspect_solid_topology, mesh_arrays, point_inside_solid, triangle_distance


_TETRAHEDRON_FACES = ((1, 2, 3), (0, 3, 2), (0, 1, 3), (0, 2, 1))


def _clip_convex_faces(faces, axis, limit, sign):
    """Clip a convex polyhedron, adding one polygon on the clipping plane."""
    vertices = np.concatenate(faces)
    distances = sign * (vertices[:, axis]-limit)
    if np.max(distances) <= 0:
        return faces
    if np.min(distances) >= 0:
        return []
    result, boundary = [], []
    for face in faces:
        kept = []
        for left, right in pairwise([*face, face[0]]):
            dl, dr = sign*(left[axis]-limit), sign*(right[axis]-limit)
            if dl*dr < 0:
                point = left + (right-left)*(dl/(dl-dr))
                point[axis] = limit
                kept.append(point)
                boundary.append(point)
            if dr <= 0:
                kept.append(right)
                if dr == 0:
                    boundary.append(right)
        if len(kept) >= 3:
            result.append(np.array(kept))
    if len(boundary) >= 3:
        cap = np.unique(boundary, axis=0)
        if len(cap) >= 3:
            other = [coordinate for coordinate in range(3) if coordinate != axis]
            offsets = cap[:, other]-cap[:, other].mean(axis=0)
            result.append(cap[np.argsort(np.arctan2(offsets[:, 1], offsets[:, 0]))])
    return result


def _clipped_tetrahedron_volume(tetrahedron, low, high):
    tetrahedron = tetrahedron-low
    faces = [tetrahedron[list(face)] for face in _TETRAHEDRON_FACES]
    for axis, width in enumerate(high-low):
        faces = _clip_convex_faces(faces, axis, 0.0, -1)
        if faces:
            faces = _clip_convex_faces(faces, axis, width, 1)
        if not faces:
            return 0.0
    anchor = np.concatenate(faces).mean(axis=0)
    pieces = []
    for polygon in faces:
        fan = polygon-anchor
        # The anchor is inside and each facet occurs once. No orientation
        # assumption is needed for the clipped convex tetrahedron.
        pieces.extend(abs(np.cross(fan[1:-1], fan[2:]) @ fan[0])/6.0)
    return fsum(pieces)


class _StopeSolid:
    def __init__(self, record, tolerance):
        vertices, triangles = record["vertices"], record["triangles"]
        report = inspect_solid_topology(vertices, triangles, tolerance_m=tolerance)
        if not report["valid"]:
            raise ValueError(f"Stope {record['stope_id']} requires a valid, outward oriented closed solid")
        points, indices = mesh_arrays(vertices, triangles)
        faces = points[indices]
        self.faces = faces
        self.low, self.high = faces.min(axis=(0, 1)), faces.max(axis=(0, 1))
        self.volume = report["signed_volume_m3"]
        origin = (self.low+self.high)/2
        a, b, c = (faces-origin).transpose(1, 0, 2)
        signed = np.einsum("ij,ij->i", a, np.cross(b, c))/6.0
        good = signed != 0
        self.signed = signed[good]
        origin_points = np.broadcast_to(origin, (len(self.signed), 1, 3))
        self.tetrahedra = np.concatenate([origin_points, faces[good]], axis=1)
        self.tet_low, self.tet_high = self.tetrahedra.min(axis=1), self.tetrahedra.max(axis=1)

    def overlap(self, low, high):
        if np.any(self.low >= high) or np.any(self.high <= low):
            return 0.0
        if np.all(self.low >= low) and np.all(self.high <= high):
            return self.volume
        relevant = np.all((self.tet_low < high) & (self.tet_high > low), axis=1)
        whole = relevant & np.all((self.tet_low >= low) & (self.tet_high <= high), axis=1)
        pieces = self.signed[whole].tolist()
        for i in np.flatnonzero(relevant & ~whole):
            clipped = _clipped_tetrahedron_volume(self.tetrahedra[i], low, high)
            pieces.append(clipped if self.signed[i] > 0 else -clipped)
        volume = fsum(pieces)
        upper = min(self.volume, float(np.prod(high-low)))
        roundoff = 1e-10*max(upper, fsum(map(abs, pieces)))
        if volume < -roundoff or volume > upper+roundoff:
            raise ValueError("The clipped stope volume falls outside geometric bounds")
        return min(upper, max(0.0, volume))

    def distance(self, other, tolerance):
        for outer, inner in ((self, other), (other, self)):
            if np.all(inner.high > outer.low) and np.all(inner.low < outer.high):
                if point_inside_solid(inner.faces[0, 0], outer.faces):
                    return 0.0
        lower = other.faces.min(axis=1)
        upper = other.faces.max(axis=1)
        best = float("inf")
        for triangle in self.faces:
            delta = np.maximum(0.0, np.maximum(lower-triangle.max(axis=0), triangle.min(axis=0)-upper))
            lower_bounds = np.linalg.norm(delta, axis=1)
            for i in np.argsort(lower_bounds):
                if lower_bounds[i] >= best:
                    break
                best = min(best, triangle_distance(triangle, other.faces[i], tolerance))
                if best == 0.0:
                    return 0.0
        return best


def _footprint(low, high):
    return box(low[0], low[1], high[0], high[1])


def evaluate_nsr_stopes(blocks, stopes, *, nsr_cutoff_per_t, required_pillar_m=None, tolerance_m=1e-9):
    """Evaluate exact piecewise-planar volume overlaps on a nonoverlapping block model.

    Each stope's target_block_ids define the independent economic ore inventory
    used as its recovery denominator. NSR values and the cutoff share one currency.
    """
    cutoff = finite(nsr_cutoff_per_t, "NSR cutoff")
    tolerance = positive(tolerance_m, "mesh tolerance")
    pillar = None if required_pillar_m is None else positive(required_pillar_m, "pillar requirement")
    block_rows = index_rows(blocks, "block_id")
    stope_rows = index_rows(stopes, "stope_id")
    if not block_rows or not stope_rows:
        raise ValueError("Provide NSR source blocks and SSO solid wireframes")
    normalized = {}
    for key, block in block_rows.items():
        bounds = np.array(vector(block["bounds"], "block bounds", size=6))
        low, high = bounds[:3], bounds[3:]
        if np.any(high <= low):
            raise ValueError("Blocks need ordered, positive XYZ bounds")
        volume = float(np.prod(high-low))
        nsr = finite(block["nsr_per_t"], "nsr_per_t")
        density = block.get("density_t_per_m3")
        normalized[key] = dict(low=low, high=high, source_volume=volume, nsr=nsr, is_ore=nsr >= cutoff,
                               density=None if density is None else positive(density, "density_t_per_m3"))
    keys = list(normalized)
    footprints = [_footprint(row["low"], row["high"]) for row in normalized.values()]
    tree = STRtree(footprints)
    for i, row in enumerate(normalized.values()):
        for j in tree.query(footprints[i]):
            other = normalized[keys[j]]
            if j > i and np.all(np.minimum(row["high"], other["high"]) > np.maximum(row["low"], other["low"])):
                raise ValueError("NSR block volumes must not overlap")

    evaluations = []
    solids = {key: _StopeSolid(row, tolerance) for key, row in stope_rows.items()}
    for key, solid in solids.items():
        targets = stope_rows[key]["target_block_ids"]
        if not targets or len(targets) != len(set(targets)) or any(
            block_id not in normalized or not normalized[block_id]["is_ore"] for block_id in targets
        ):
            raise ValueError("Each stope needs an explicit inventory of distinct economic target blocks")
        hits = []
        for i in sorted(tree.query(_footprint(solid.low, solid.high))):
            block_id = keys[i]
            row = normalized[block_id]
            volume = solid.overlap(row["low"], row["high"])
            if volume:
                density = row["density"]
                tonnes = None if density is None else volume*density
                hits.append(dict(block_id=block_id, overlap_volume_m3=volume, tonnes=tonnes,
                                 nsr_per_t=row["nsr"], ore=row["is_ore"],
                                 total_value=None if tonnes is None else tonnes*row["nsr"]))
        modeled = fsum(row["overlap_volume_m3"] for row in hits)
        missing_volume = max(0.0, solid.volume-modeled)
        coverage_complete = abs(solid.volume-modeled) <= 1e-9*solid.volume
        waste_volume = fsum(row["overlap_volume_m3"] for row in hits if not row["ore"])
        covered = [row for row in hits if row["tonnes"] is not None]
        mass_ready = coverage_complete and len(covered) == len(hits) and bool(hits)
        target_rows = [normalized[block_id] for block_id in targets]
        target_volume = fsum(row["source_volume"] for row in target_rows)
        target_density_count = sum(row["density"] is not None for row in target_rows)
        target_tonnes = fsum(row["source_volume"]*row["density"] for row in target_rows) if target_density_count == len(targets) else None
        target_set = set(targets)
        recovered = [row for row in hits if row["block_id"] in target_set]
        recovered_tonnes = fsum(row["tonnes"] for row in recovered) if target_tonnes is not None else None
        tonnes = fsum(row["tonnes"] for row in hits) if mass_ready else None
        evaluations.append(dict(
            stope_id=key, solid_volume_m3=solid.volume, block_coverage_complete=coverage_complete,
            modeled_volume_m3=modeled, unmodeled_volume_m3=missing_volume,
            dilution_pct=100*fsum(row["tonnes"] for row in hits if not row["ore"])/tonnes if tonnes else None,
            dilution_volume_pct=100*waste_volume/modeled if coverage_complete and modeled else None,
            recovery_pct=100*recovered_tonnes/target_tonnes if target_tonnes else None,
            recovery_volume_pct=100*fsum(row["overlap_volume_m3"] for row in recovered)/target_volume,
            target_ore_tonnes=target_tonnes, recovered_target_ore_tonnes=recovered_tonnes,
            mined_tonnes=tonnes, total_value=None if tonnes is None else fsum(row["total_value"] for row in hits),
            density_coverage=dict(overlapping_blocks_with_density=len(covered), overlapping_blocks_total=len(hits),
                                  overlap_with_density_m3=fsum(row["overlap_volume_m3"] for row in covered),
                                  overlap_volume_m3=modeled, stope_volume_m3=solid.volume,
                                  target_blocks_with_density=target_density_count, target_blocks_total=len(targets)),
            source_block_ids=[row["block_id"] for row in hits], target_block_ids=list(targets), overlaps=hits,
        ))
    pillars = []
    for first, second in combinations(solids, 2):
        distance = solids[first].distance(solids[second], tolerance)
        pillars.append(dict(stope_ids=[first, second], thickness_m=distance,
                            pass_check=None if pillar is None else distance >= pillar))
    for row in evaluations:
        row["min_pillar_m"] = min((pair["thickness_m"] for pair in pillars if row["stope_id"] in pair["stope_ids"]),
                                  default=None)
    return dict(stopes=evaluations, nsr_cutoff_per_t=cutoff, pillars=pillars, required_pillar_m=pillar,
                min_pillar_m=min((row["thickness_m"] for row in pillars), default=None),
                provenance=provenance("signed tetrahedron/axis-aligned block clipping and surface clearance",
                                      blocks=blocks, stopes=stopes, nsr_cutoff_per_t=cutoff,
                                      required_pillar_m=pillar, tolerance_m=tolerance))
