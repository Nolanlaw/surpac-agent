"""Small independent reference for the fixed isotropic IDW replay contract."""
import math
from collections import Counter


def idw(point, samples, radius=100.0, minimum=3, maximum=15, per_hole=3):
    candidates = sorted((math.dist(point, s["xyz"]), i, s) for i, s in enumerate(samples))
    selected, counts = [], Counter()
    for distance, _, sample in candidates:
        if distance > radius:
            break
        if counts[sample["hole_id"]] >= per_hole:
            continue
        selected.append((distance, sample))
        counts[sample["hole_id"]] += 1
        if len(selected) == maximum:
            break
    if len(selected) < minimum:
        return None
    coincident = [s["grade"] for d, s in selected if d < 1e-10]
    if coincident:
        grade = math.fsum(coincident)/len(coincident)
    else:
        weights = [1/d**2 for d, _ in selected]
        grade = math.fsum(w*s["grade"] for w, (_, s) in zip(weights, selected))/math.fsum(weights)
    return {"grade": grade, "samples": len(selected), "holes": len(counts),
            "nearest_distance": selected[0][0],
            "average_distance": math.fsum(d for d, _ in selected)/len(selected)}
