"""Bounded BZPZ contact-envelope candidates, not a resource interpretation.

Coordinates use the already independently verified Surpac 2020 desurvey policy.
SciPy supplies the 2-D Delaunay connectivity; native Surpac creates and rereads
the solids. Long-edge pruning is an explicit support sensitivity, not a fault
interpretation. Original interval contacts are never moved or thickened.
"""
import argparse
import json
import math
import re
import shutil
import sys
from collections import Counter, defaultdict

import numpy as np
from scipy.spatial import Delaunay

from course_replay import PROJECT, EXE, launch, rows, sha
from macpass_native import write_csv
from verify_course_domains import classify
sys.path.insert(0, str(PROJECT / "src"))
from surpac_bridge.trajectory import desurvey
from surpac_bridge.runtime import surpac_share

INGEST = PROJECT / "runs/macpass-boundary-02"
ORIGIN = np.array([422423., 7010665., 0.])
U = np.array([-.5444024397038469, -.8388241672987846, 0.])
N = np.array([.8388241672987846, -.5444024397038469, 0.])


def dump(path, value):
    with path.open("x", encoding="utf-8") as stream:
        json.dump(value, stream, indent=2, ensure_ascii=False, allow_nan=False)
        stream.write("\n")


def source():
    accepted = json.loads((INGEST / "independent_verification.json").read_text(encoding="utf-8"))
    if accepted["status"] != "PASS":
        raise ValueError("Native ingestion is not accepted")
    plan = json.loads((INGEST / "plan.json").read_text(encoding="utf-8"))
    for f, digest in plan["input_files"].items():
        if f.startswith("input/") and sha(INGEST / f) != digest:
            raise ValueError(f"Accepted source changed: {f}")
    collars = {r["hole_id"]: r for r in rows(INGEST / "input/collar.csv")}
    surveys, intervals, assays = defaultdict(list), defaultdict(list), defaultdict(list)
    for r in rows(INGEST / "input/survey.csv"):
        surveys[r["hole_id"]].append(r)
    for r in rows(INGEST / "input/interpretation.csv"):
        if r["geo_code"] == "BZPZ":
            intervals[r["hole_id"]].append(r)
    for r in rows(INGEST / "input/samples.csv"):
        assays[r["hole_id"]].append(r)
    return collars, surveys, intervals, assays


def xyz(collars, surveys, hole, depth):
    return np.array(desurvey(collars[hole], surveys[hole], depth,
                            arc_linear_below_radians=.001)[:3])


def contacts(collars, surveys, intervals):
    result = []
    for h, rr in sorted(intervals.items()):
        merged = []
        for r in sorted(rr, key=lambda r: float(r["depth_from"])):
            a, b = float(r["depth_from"]), float(r["depth_to"])
            if merged and abs(merged[-1][1]-a) < 1e-7:
                merged[-1][1] = b
                merged[-1][2].append(int(r["source_line"]))
            else:
                merged.append([a, b, [int(r["source_line"])]] )
        for a, b, lines in merged:
            p, q = xyz(collars, surveys, h, a), xyz(collars, surveys, h, b)
            mid = (p+q)/2
            lateral = float((mid-ORIGIN) @ N)
            if -15 <= lateral <= 80:
                result.append(dict(hole_id=h, year=int(collars[h]["year"]), from_m=a,
                                   to_m=b, start_xyz=p.tolist(), end_xyz=q.tolist(),
                                   t_m=lateral, s_m=float((mid-ORIGIN) @ U),
                                   source_interpretation_lines=lines))
    if len({r["hole_id"] for r in result}) != len(result):
        raise ValueError("Multiple BZPZ intercepts need explicit geological correlation")
    return result


def build_mesh(cc, maximum_edge, collars=None, surveys=None):
    starts = np.array([r["start_xyz"] for r in cc])
    ends = np.array([r["end_xyz"] for r in cc])
    middle = (starts+ends)/2
    center = middle.mean(axis=0)
    _, singular, axes = np.linalg.svd(middle-center, full_matrices=False)
    normal = axes[2]
    basis = axes[:2]
    if np.linalg.det(np.vstack([basis, normal])) < 0:
        normal = -normal
    uv = (middle-center) @ basis.T
    triangulation = Delaunay(uv)
    if len(triangulation.coplanar) or set(triangulation.simplices.flat) != set(range(len(cc))):
        raise ValueError("Delaunay omitted a contact; no silent Qhull joggling")
    n = len(cc)
    reverse = []
    for a, b in zip(starts, ends):
        rev = a @ normal >= b @ normal
        low, high = (b, a) if rev else (a, b)
        if (high-low) @ normal <= 1e-5:
            raise ValueError("Contact pair cannot be parameterised with positive thickness")
        reverse.append(rev)
    # A straight contact-to-contact edge can cut across a curved drillhole.
    # Retain the actual path at each composite midpoint and at fixed 5% steps;
    # use common fractional layers so neighbouring prisms share identical faces.
    fractions = set(np.linspace(0,1,21))
    for r,rev in zip(cc,reverse):
        a,b=r["from_m"],r["to_m"]
        edges=[a]+[a+2*i for i in range(1,math.ceil((b-a)/2))]+[b]
        for left,right in zip(edges,edges[1:]):
            t=((left+right)/2-a)/(b-a)
            fractions.add(1-t if rev else t)
    distinct=[]
    for fraction in sorted(fractions):
        if not distinct or fraction-distinct[-1]>1e-10:
            distinct.append(float(fraction))
    fractions=distinct
    layers=[]
    for fraction in fractions:
        layer=[]
        for i,(r,rev) in enumerate(zip(cc,reverse)):
            t=1-fraction if rev else fraction
            p=(xyz(collars,surveys,r["hole_id"],r["from_m"]+t*(r["to_m"]-r["from_m"]))
               if collars is not None else starts[i]*(1-t)+ends[i]*t)
            layer.append(p)
        layers.extend(layer)
    points = np.array(layers)
    tets, kept, rejected, folded = [], [], [], []
    edge_lengths = []
    for triangle in triangulation.simplices:
        a, b, c = sorted(map(int, triangle))
        longest = max(np.linalg.norm(uv[x]-uv[y]) for x, y in ((a,b),(b,c),(c,a)))
        edge_lengths.append(float(longest))
        if maximum_edge is not None and longest > maximum_edge:
            rejected.append([a,b,c])
            continue
        orientation = np.linalg.det(np.array([uv[b]-uv[a], uv[c]-uv[a]]))
        connection_tets=[]
        invalid=False
        for layer in range(len(fractions)-1):
            a0,b0,c0=[v+layer*n for v in (a,b,c)]
            local = [(a0,b0,c0,c0+n), (a0,b0+n,b0,c0+n), (a0,a0+n,b0+n,c0+n)]
            for tet in local:
                v = points[list(tet)]
                determinant = float(np.linalg.det((v[1:]-v[0]).T))
                if determinant*orientation <= 1e-12:
                    invalid=True
                connection_tets.append(list(tet if determinant > 0 else (tet[0],tet[2],tet[1],tet[3])))
        if invalid:
            folded.append([a,b,c])
        else:
            kept.append([a,b,c])
            tets.extend(connection_tets)
    faces = defaultdict(list)
    volume = 0.
    for a,b,c,d in tets:
        v = points[[a,b,c,d]]
        volume += np.linalg.det((v[1:]-v[0]).T)/6
        for face in ((b,c,d),(a,d,c),(a,b,d),(a,c,b)):
            faces[tuple(sorted(face))].append(face)
    if any(len(v)>2 for v in faces.values()):
        raise ValueError("Nonmanifold tetrahedral complex")
    shell = [v[0] for v in faces.values() if len(v)==1]
    edges = Counter((min(a,b),max(a,b)) for f in shell for a,b in zip(f, f[1:]+f[:1]))
    if not shell or any(v!=2 for v in edges.values()):
        raise ValueError("Surface is not closed edge-manifold")
    shifted = points-center
    shell_volume = math.fsum(float(np.dot(shifted[a], np.cross(shifted[b],shifted[c])))/6 for a,b,c in shell)
    if abs(shell_volume-volume) > 1e-6*volume:
        raise ValueError("Shell and tetrahedron volumes differ")
    triangles = points[np.array(shell)]
    used = sorted({i % n for f in shell for i in f})
    return dict(points=points.tolist(), faces=shell, tetrahedra=tets, triangles=triangles.tolist(),
                volume_m3=float(volume), triangle_count=len(shell), kept_connections=kept,
                rejected_connections=rejected, used_contacts=used,
                folded_connections_rejected=folded,
                unconnected_holes=[cc[i]["hole_id"] for i in range(n) if i not in used],
                maximum_edge_m=maximum_edge, connection_longest_edges_m=sorted(edge_lengths),
                parameter_center=center.tolist(), parameter_basis=basis.tolist(),
                parameter_normal=normal.tolist(), singular_values=singular.tolist(),
                path_fraction_layers=fractions,
                path_policy="Actual desurveyed contact-to-contact paths sampled at common fractions")


def composite(cc, collars, surveys, assays):
    output = []
    checks = []
    for contact in cc:
        h, a, b = contact["hole_id"], contact["from_m"], contact["to_m"]
        # Equal support within each interpreted intercept; short tail retained.
        edges = [a]+[a+2*i for i in range(1, math.ceil((b-a)/2))]+[b]
        raw_length, raw_metal, composite_metal = 0., 0., 0.
        for left,right in zip(edges,edges[1:]):
            terms, covered, evidence = [], 0., []
            density_terms, density_covered = [], 0.
            missing, low_recovery, reg = 0., 0., 0.
            for r in assays[h]:
                overlap = max(0.,min(right,float(r["depth_to"]))-max(left,float(r["depth_from"])))
                if overlap <= 0:
                    continue
                covered += overlap
                if r["zn_pct"] == "":
                    missing += overlap
                else:
                    terms.append(overlap*float(r["zn_pct"]))
                if r["bd"] and r["bd_method"]=="MEAS":
                    density_terms.append(overlap*float(r["bd"]))
                    density_covered += overlap
                if r["bd_method"]=="REG":
                    reg += overlap
                if r["low_recovery"]=="Y":
                    low_recovery += overlap
                evidence.append(dict(source_sample_line=int(r["source_line"]),overlap_m=overlap,
                                     zn_pct=r["zn_pct"],density=r["bd"],density_method=r["bd_method"]))
            if abs(covered-(right-left))>1e-6:
                raise ValueError(f"Sample coverage gap/overlap {h}: {left}..{right}")
            valid = missing < 1e-9
            grade = math.fsum(terms)/covered if valid else None
            density = math.fsum(density_terms)/density_covered if abs(density_covered-covered)<1e-6 else None
            p = xyz(collars,surveys,h,(left+right)/2)
            output.append(dict(hole_id=h,year=contact["year"],from_m=left,to_m=right,length_m=right-left,
                               x=float(p[0]),y=float(p[1]),z=float(p[2]),zn_pct=grade,
                               density_meas_t_m3=density,missing_grade_m=missing,reg_density_m=reg,
                               low_recovery_m=low_recovery,source_samples=evidence))
            raw_length += covered
            raw_metal += math.fsum(terms)
            composite_metal += grade*covered if valid else math.fsum(terms)
        checks.append(dict(hole_id=h,length_m=raw_length,interval_length_m=b-a,
                           raw_grade_length=raw_metal,composite_grade_length=composite_metal))
    return output, checks


def shell_components(faces):
    """Each disconnected shell belongs to a separate native trisolation."""
    edges=defaultdict(list)
    for i,f in enumerate(faces):
        for a,b in zip(f,f[1:]+f[:1]):
            edges[tuple(sorted((a,b)))].append(i)
    adjacent=defaultdict(set)
    for pair in edges.values():
        if len(pair)!=2:
            raise ValueError("Open shell edge")
        a,b=pair
        adjacent[a].add(b)
        adjacent[b].add(a)
    remaining=set(range(len(faces)))
    groups=[]
    while remaining:
        visited=set()
        queue=[min(remaining)]
        while queue:
            i=queue.pop()
            if i in visited:
                continue
            visited.add(i)
            queue.extend(adjacent[i]-visited)
        remaining-=visited
        groups.append([faces[i] for i in sorted(visited)])
    return groups


def prepare(run):
    collars,surveys,intervals,assays = source()
    cc = contacts(collars,surveys,intervals)
    run.mkdir(exist_ok=False)
    dump(run/"contacts.json",cc)
    composites, checks = composite(cc,collars,surveys,assays)
    dump(run/"composites.json",composites)
    dump(run/"composite_conservation.json",checks)
    configurations = {"connected":None,"gap_limited":100.}
    summaries = {}
    for name,limit in configurations.items():
        mesh = build_mesh(cc,limit,collars,surveys)
        directory=run/name
        directory.mkdir()
        dump(directory/"mesh.json",mesh)
        write_csv(directory/"vertices.csv",["id","x","y","z"],
                  [dict(id=i,**dict(zip("xyz",p))) for i,p in enumerate(mesh["points"])])
        with (directory/"geometry.tcl").open("x",encoding="ascii") as stream:
            stream.write("$swa SclCreateString string 1\n$string SclCreateSegment segment 0\n")
            for i,p in enumerate(mesh["points"]):
                stream.write(f"$segment SclCreatePoint p({i}) {i}\n")
                for axis,value in zip("xyz",p):
                    stream.write(f"$p({i}) SclSetValueByName {axis} {value:.12f}\n")
            stream.write("$swa SclCreateTriobject object 1\n")
            for component,faces in enumerate(shell_components(mesh["faces"]),1):
                stream.write(f"$object SclCreateTrisolation solid {component}\n")
                for i,face in enumerate(faces,1):
                    stream.write(f"$solid SclCreateTriangle triangle {i}\n")
                    # Surpac's positive-volume winding is opposite to the
                    # outward right-handed convention used by the verifier.
                    for k,p in enumerate(reversed(face)):
                        stream.write(f"$triangle SclSetValueByName v{k} $p({p})\n")
        triangles = [tuple(map(tuple,t)) for t in mesh["triangles"]]
        alignment = Counter()
        misses=[]
        for i,c in enumerate(composites):
            state = classify(tuple(c[a] for a in "xyz"),triangles)
            alignment[state]+=1
            if state not in ("inside","boundary"):
                misses.append(dict(index=i,hole_id=c["hole_id"],from_m=c["from_m"],state=state))
        dump(directory/"composite_alignment.json",dict(counts=dict(alignment),issues=misses,
             policy="All excluded composite centres remain visible; no grade estimate admitted outside mesh"))
        summaries[name]={k:mesh[k] for k in ("volume_m3","triangle_count","unconnected_holes","maximum_edge_m")}
        summaries[name]["composite_centres"]=dict(alignment)
        summaries[name]["separate_shells"]=len(shell_components(mesh["faces"]))
    shutil.copyfile(PROJECT/"docs/evidence/defaults-at-turn-start.ssi",run/"defaults-display.ssi")
    shutil.copyfile(PROJECT/"surpac/experiments/boundary_solid.tcl",run/"replay.tcl")
    plan=dict(scenario="CONDITIONAL_BZPZ_H_A_CONTACT_ENVELOPES",native_exe_sha256=sha(EXE),
              driver_override_env={"SURPAC2_PICTURE":"msw/window0"},startup_defaults="defaults-display.ssi",
              source_run=INGEST.name,source_verification_sha256=sha(INGEST/"independent_verification.json"),
              selection="55 accepted Boundary DDH; BZPZ interval midpoint within H-section lateral t [-15,80]m",
              holes=len(cc),contact_order="Paired actual contact XYZ, ordered by fitted plane normal; no thickness added",
              candidates=summaries,grade="Zn percent, uncut, 2m downhole composites with retained tails",
              geology_status="CANDIDATES_FOR_REVIEW, support pruning is not a fault interpretation",
              qa_qc="Raw QAQC observations absent",density="MEAS only retained separately; REG never substituted",
              limitations=["No off-contact hull extrapolation", "No authoritative fault surfaces supplied",
                           "Other BZPZ and vein domains excluded; uninterpreted is not barren",
                           "Full-source interpretation conditions any later grade validation",
                           "No resource, reserve or classification claim"],
              input_files={p.relative_to(run).as_posix():sha(p) for p in run.rglob("*") if p.is_file()})
    dump(run/"plan.json",plan)
    print(json.dumps(dict(run=run.name,holes=len(cc),composites=len(composites),candidates=summaries)))


def verify(run):
    plan=json.loads((run/"plan.json").read_text(encoding="utf-8"))
    receipt=dict(line.split("\t",1) for line in (run/"native_receipt.tsv").read_text(encoding="utf-8").splitlines() if "\t" in line)
    errors=[]
    if receipt.get("state")!="completed":
        errors.append("Native execution not completed")
    for f,digest in plan["input_files"].items():
        if sha(run/f)!=digest:
            errors.append(f"Prepared input changed: {f}")
    summaries={}
    for name,candidate in plan["candidates"].items():
        directory=run/name
        mesh=json.loads((directory/"mesh.json").read_text(encoding="utf-8"))
        before,after=rows(directory/"triangles.csv"),rows(directory/"triangles_reread.csv")
        def coordinates(rr):
            return np.array([[[float(r[f"{a}{i}"]) for a in "xyz"] for i in range(3)] for r in rr])
        original,reread=np.array(mesh["triangles"]),coordinates(after)
        # Native components reorder faces. Canonicalize geometry without
        # relying on native triangle IDs or winding convention.
        def canonical(triangles):
            return sorted(tuple(sorted(tuple(p) for p in t)) for t in triangles)
        delta=float(np.max(np.abs(np.array(canonical(original))-np.array(canonical(reread)))))
        repeat=(float(np.max(np.abs(np.array(canonical(coordinates(before)))-np.array(canonical(reread)))))
                if before else None)
        center=np.array(mesh["parameter_center"])
        a,b,c=np.moveaxis(reread-center,1,0)
        independent=abs(float(np.sum(np.einsum("ij,ij->i",a,np.cross(b,c)))/6))
        volumes=[]
        for component in range(1,candidate["separate_shells"]+1):
            key=f"{name}_created_{component}"
            rkey=f"{name}_reread_{component}"
            if receipt.get(key+"_closure")!="closed" or receipt.get(rkey+"_closure")!="closed":
                errors.append(f"Native open shell {key}")
            volumes.append(float(receipt[rkey+"_native_volume"]))
            if abs(float(receipt[key+"_native_volume"])-volumes[-1])>1e-6:
                errors.append(f"Native save/reopen volume changed {key}")
        if delta>1e-7 or (repeat is not None and repeat>1e-10) or abs(independent-mesh["volume_m3"])>1e-6 or abs(sum(volumes)-independent)>1e-6:
            errors.append(f"Native geometry/volume mismatch {name}")
        alignment=json.loads((directory/"composite_alignment.json").read_text(encoding="utf-8"))
        if alignment["issues"]:
            errors.append(f"Composite centres outside {name}")
        summaries[name]=dict(triangles=len(after),shells=len(volumes),native_volume_m3=sum(volumes),
                             independent_volume_m3=independent,maximum_coordinate_error_m=delta,
                             maximum_reread_coordinate_error_m=repeat,composite_centres=alignment["counts"],
                             created_iterator_rows=len(before),reread_iterator_rows=len(after),
                             created_iterator_note="Newly created SWA iterator exported no triangles; verified every stored/reopened face against source mesh instead" if not before else None,
                             native_files={f:sha(directory/f) for f in ("ore.str","ore.dtm","triangles.csv","triangles_reread.csv")})
    expected=sha(PROJECT/"docs/evidence/defaults-at-turn-start.ssi")
    from pathlib import Path
    defaults_unchanged=sha(surpac_share(PROJECT)/'etc/defaults.ssi')==expected
    if not defaults_unchanged:
        errors.append("Installation defaults changed")
    conservation=json.loads((run/"composite_conservation.json").read_text(encoding="utf-8"))
    for r in conservation:
        if abs(r["length_m"]-r["interval_length_m"])>1e-6 or abs(r["raw_grade_length"]-r["composite_grade_length"])>1e-8:
            errors.append(f"Composite conservation mismatch {r['hole_id']}")
    result=dict(status="PASS_NATIVE_GEOMETRY_AND_COMPOSITES" if not errors else "FAIL",errors=errors,
                plan_sha256=sha(run/"plan.json"),candidates=summaries,defaults_unchanged=defaults_unchanged,
                geological_interpretation_accepted=False,visual_acceptance=False,
                scope="Native closed-shell save/reopen, independent coordinates/volume and composite support; no geological/resource acceptance")
    dump(run/"independent_verification.json",result)
    print(json.dumps(result))


if __name__ == "__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("action",choices=("prepare","launch","verify"))
    parser.add_argument("run_id")
    args=parser.parse_args()
    if not re.fullmatch(r"[a-zA-Z0-9_-]{1,64}",args.run_id):
        raise ValueError("Invalid run ID")
    run=PROJECT/"runs"/args.run_id
    {"prepare":prepare,"launch":launch,"verify":verify}[args.action](run)
