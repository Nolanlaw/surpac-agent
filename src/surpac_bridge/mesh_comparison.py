"""Order-independent triangle preservation check for native file round trips."""
from itertools import permutations, product
import math

import numpy as np


def compare_triangles(expected, actual, tolerance):
    a, b = np.asarray(expected, dtype=float), np.asarray(actual, dtype=float)
    if (a.ndim != 3 or a.shape[1:] != (3, 3) or b.shape != a.shape or not len(a)
            or not np.isfinite(a).all() or not np.isfinite(b).all()
            or isinstance(tolerance, bool) or not math.isfinite(tolerance) or tolerance <= 0):
        raise ValueError("Finite equal-count nonempty triangle arrays and a positive tolerance are required")
    # Translate before taking means, avoiding overflow or UTM-origin cancellation.
    origin = a[0, 0]
    centers_a, centers_b = (a - origin).mean(1), (b - origin).mean(1)
    if not np.isfinite(centers_a).all() or not np.isfinite(centers_b).all():
        raise ValueError("Triangle coordinate extent overflows the comparison basis")
    def cell(center):
        try:
            return tuple(math.floor(float(v) / tolerance) for v in center)
        except (OverflowError, ValueError) as error:
            raise ValueError("Triangle extent exceeds the declared comparison resolution") from error
    buckets = {}
    for index, center in enumerate(centers_a):
        buckets.setdefault(cell(center), []).append(index)
    offsets = list(product((-1, 0, 1), repeat=3))
    used, maximum, candidates_seen = set(), 0.0, 0
    orders = list(permutations(range(3)))
    for triangle, center in zip(b, centers_b):
        key = cell(center)
        candidates = [index for offset in offsets
            for index in buckets.get(tuple(k + d for k, d in zip(key, offset)), ())]
        candidates_seen += len(candidates)
        if candidates_seen > max(1000, len(a) * 64):
            raise ValueError("Triangle matching is ambiguous at this tolerance; use a smaller tolerance")
        matches = []
        for index in candidates:
            if index in used:
                continue
            error = min(float(np.max(np.abs(a[index] - triangle[list(order)]))) for order in orders)
            if error <= tolerance:
                matches.append((index, error))
        if len(matches) != 1:
            raise ValueError("Native triangles differ or have ambiguous connectivity at the declared tolerance")
        index, error = matches[0]
        used.add(index)
        maximum = max(maximum, error)
    if len(used) != len(a):
        raise ValueError("Native conversion did not preserve every prepared triangle")
    return dict(triangle_count=len(a), triangle_connectivity_preserved=True,
        max_xyz_error_m=maximum, tolerance_m=float(tolerance),
        triangle_and_vertex_order_may_differ=True)
