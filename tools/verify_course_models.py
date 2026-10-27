"""Independent topology/volume checks of native-exported course geometry."""
import csv
import json
import math
import sys
from collections import Counter, defaultdict
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[1]


def rows(path):
    with path.open(encoding="utf-8-sig", newline="") as stream:
        return list(csv.DictReader(stream))


def sub(a, b):
    return tuple(x-y for x, y in zip(a, b))


def cross(a, b):
    return a[1]*b[2]-a[2]*b[1], a[2]*b[0]-a[0]*b[2], a[0]*b[1]-a[1]*b[0]


def dot(a, b):
    return sum(x*y for x, y in zip(a, b))


def topology(triangles):
    pivot = triangles[0][0]
    edges, directed = Counter(), Counter()
    volume_terms, areas = [], []
    for a, b, c in triangles:
        for p, q in [(a, b), (b, c), (c, a)]:
            edges[tuple(sorted((p, q)))] += 1
            directed[p, q] += 1
        volume_terms.append(dot(sub(a, pivot), cross(sub(b, pivot), sub(c, pivot)))/6)
        areas.append(math.sqrt(dot(cross(sub(b, a), sub(c, a)), cross(sub(b, a), sub(c, a))))/2)
    bad_edges = sum(n != 2 for n in edges.values())
    inconsistent = sum(directed[p, q] != directed[q, p] for p, q in edges)
    return {"triangles": len(triangles), "unique_vertices": len({v for t in triangles for v in t}),
            "nonmanifold_or_open_edges": bad_edges, "inconsistent_edge_orientations": inconsistent,
            "degenerate_triangles": sum(a <= 1e-10 for a in areas),
            "signed_volume_m3": math.fsum(volume_terms), "surface_area_m2": math.fsum(areas)}


def main():
    groups = defaultdict(list)
    for row in rows(PROJECT / "runs/solids-probe-02/triangles.csv"):
        groups[row["object_id"]].append(tuple(tuple(float(row[f"{a}{i}"]) for a in "xyz") for i in range(3)))
    solids = {key: topology(value) for key, value in groups.items()}
    blocks = {}
    for name in ("qv1", "qv2"):
        data = rows(PROJECT / f"runs/model-probe-01/{name}_blocks.csv")
        volumes = [math.prod(float(row[f"_{a}ext"]) for a in "xyz") for row in data]
        blocks[name] = {"blocks": len(data), "model_volume_m3": math.fsum(volumes),
                        "expected_extent_volume_m3": 180*360*70,
                        "density_missing_blocks": sum(float(r["比重"]) == -99 for r in data),
                        "blank_rock_type_blocks": sum(not r["矿岩类型"] for r in data),
                        "estimated_grade_blocks": sum(float(r["金品位"]) >= 0 for r in data),
                        "nonpositive_block_dimensions": sum(any(float(r[f"_{a}ext"]) <= 0 for a in "xyz") for r in data)}
    passed = all(s["nonmanifold_or_open_edges"] == s["inconsistent_edge_orientations"] == s["degenerate_triangles"] == 0 for s in solids.values())
    passed = passed and all(b["model_volume_m3"] == b["expected_extent_volume_m3"] and not b["nonpositive_block_dimensions"] for b in blocks.values())
    report = {"geometry_status": "PASS" if passed else "FAIL", "solids": solids, "blocks": blocks,
              "resource_tonnage_status": "NOT_VERIFIED_MISSING_DENSITY",
              "limitations": ["Topology checks do not test geological interpretation or all triangle self-intersections",
                              "Course solids are reused as supplied; no new geological interpretation claimed",
                              "Block model extent volume is not ore volume", "No tonnage or contained-metal calculation without measured density"]}
    destination = PROJECT / "docs/evidence/course_model_verification.json"
    destination.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False))
    return 0 if passed else 1


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(main())
