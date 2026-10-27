"""Independent point-in-triangle-mesh checks of native estimate/domain alignment."""
import json
import math
from collections import Counter, defaultdict

from course_replay import PROJECT, sha
from verify_course_models import cross, dot, rows, sub


def classify(point, triangles):
    prepared = []
    for a, b, c in triangles:
        e1, e2, offset = sub(b, a), sub(c, a), sub(point, a)
        normal = cross(e1, e2)
        normal2 = dot(normal, normal)
        if normal2 == 0:
            raise ValueError("Degenerate triangle")
        # Treat points within one micrometre of a triangle as boundary points.
        if abs(dot(offset, normal)) <= 1e-6*math.sqrt(normal2):
            d00, d01, d11 = dot(e1, e1), dot(e1, e2), dot(e2, e2)
            d20, d21 = dot(offset, e1), dot(offset, e2)
            denominator = d00*d11-d01*d01
            u, v = (d11*d20-d01*d21)/denominator, (d00*d21-d01*d20)/denominator
            if u >= -1e-9 and v >= -1e-9 and u+v <= 1+1e-9:
                return "boundary"
        prepared.append((e1, e2, offset))
    votes = []
    for direction in ((1.0, 0.37139, 0.27317), (0.21781, 1.0, 0.49173), (0.43817, 0.19739, 1.0)):
        hits = []
        for e1, e2, offset in prepared:
            h = cross(direction, e2)
            determinant = dot(e1, h)
            if abs(determinant) < 1e-12:
                continue
            u = dot(offset, h)/determinant
            q = cross(offset, e1)
            v = dot(direction, q)/determinant
            t = dot(e2, q)/determinant
            if t > 1e-8 and u >= -1e-10 and v >= -1e-10 and u+v <= 1+1e-10:
                hits.append(t)
        unique = []
        for value in sorted(hits):
            if not unique or abs(value-unique[-1]) > 1e-7:
                unique.append(value)
        votes.append(len(unique) % 2)
    if len(set(votes)) != 1:
        return "ambiguous"
    return "inside" if votes[0] else "outside"


def main():
    mesh_file = PROJECT / "runs/solids-probe-02/triangles.csv"
    meshes = defaultdict(list)
    for row in rows(mesh_file):
        meshes[row["object_id"]].append(tuple(tuple(float(row[f"{a}{i}"]) for a in "xyz") for i in range(3)))
    result = {"scope": "native estimated block centres and supplied composite centres versus frozen course domains",
              "ray_directions_per_point": 3, "boundary_tolerance_m": 1e-6, "domains": {},
              "limits": ["Centroid inclusion does not require all block corners to be inside a solid",
                         "Not an independent geological interpretation; does not certify all mesh self-intersections",
                         "Block and composite support differ; swath means are descriptive diagnostics"]}
    hashes = {mesh_file.relative_to(PROJECT).as_posix(): sha(mesh_file)}
    for domain, native, object_id in (("qv1", "update-replay-02", "1"), ("qv2", "qv2-replay-01", "2")):
        run = PROJECT / "runs" / native
        block_file, lineage_file = run / "v1/blocks.csv", run / "composite_lineage.json"
        for p in (block_file, lineage_file):
            hashes[p.relative_to(PROJECT).as_posix()] = sha(p)
        data = [r for r in rows(block_file) if float(r["金品位"]) >= 0]
        lineage = json.loads(lineage_file.read_text(encoding="utf-8"))
        block_counts, composite_counts, issues = Counter(), Counter(), []
        swaths = defaultdict(lambda: {"block_volume_m3": 0, "block_grade_volume": 0,
                                     "sample_length_m": 0, "sample_grade_length": 0, "composites": 0})
        for r in data:
            point = tuple(float(r[f"_{a}cen"]) for a in "xyz")
            state = classify(point, meshes[object_id])
            block_counts[state] += 1
            if state not in ("inside", "boundary"):
                issues.append({"kind": "block", "id": r["block_index"], "xyz": point, "state": state})
            swath = swaths[math.floor((point[1]-6725)/50)]
            volume = math.prod(float(r[f"_{a}ext"]) for a in "xyz")
            swath["block_volume_m3"] += volume
            swath["block_grade_volume"] += volume*float(r["金品位"])
        for item in lineage:
            point = tuple(item[a] for a in "xyz")
            state = classify(point, meshes[object_id])
            composite_counts[state] += 1
            if state not in ("inside", "boundary"):
                issues.append({"kind": "composite", "hole_id": item["hole_id"], "from_m": item["from_m"], "xyz": point, "state": state})
            swath = swaths[math.floor((point[1]-6725)/50)]
            length = item["to_m"]-item["from_m"]
            swath["sample_length_m"] += length
            swath["sample_grade_length"] += length*item["au_capped_gpt"]
            swath["composites"] += 1
        for swath in swaths.values():
            swath["block_mean_gpt"] = swath.pop("block_grade_volume")/swath["block_volume_m3"] if swath["block_volume_m3"] else None
            swath["composite_mean_gpt"] = swath.pop("sample_grade_length")/swath["sample_length_m"] if swath["sample_length_m"] else None
        result["domains"][domain] = {"block_centres": dict(block_counts), "composite_centres": dict(composite_counts),
                                      "density_minus99_blocks": sum(float(r["比重"]) == -99 for r in data),
                                      "issues": issues, "northing_50m_swaths": dict(sorted(swaths.items()))}
    result["source_hashes"] = hashes
    result["status"] = "PASS_CENTRE_INCLUSION" if all(not d["issues"] for d in result["domains"].values()) else "REVIEW_DOMAIN_ALIGNMENT"
    output = PROJECT / "docs/evidence/course_domain_alignment.json"
    output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"status": result["status"], "domains": {k: {a: d[a] for a in ("block_centres", "composite_centres", "density_minus99_blocks")} for k, d in result["domains"].items()}}))


if __name__ == "__main__":
    main()
