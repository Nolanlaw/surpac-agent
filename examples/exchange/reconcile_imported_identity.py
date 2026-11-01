"""Map a natively reopened, unchanged mesh back to source triangle identities.

Exact oriented face coordinates are required. Ambiguity or changed geometry
stops reconciliation; this never guesses nearest domains or edits original data.
"""
import argparse
import csv
import hashlib
import json
from pathlib import Path
from validate_mesh_handover import parse_reference_csv


def oriented_key(face):
    a,b,c=face.vertices
    return min((a,b,c),(b,c,a),(c,a,b))


def reconcile(native_csv, reference_csv):
    native=parse_reference_csv(Path(native_csv).read_bytes())
    reference=parse_reference_csv(Path(reference_csv).read_bytes())
    if len(native)!=len(reference):
        raise ValueError('Imported mesh has a different triangle count')
    by_geometry={}
    for f in reference:
        key=oriented_key(f)
        if key in by_geometry:
            raise ValueError('Ambiguous source triangle geometry')
        by_geometry[key]=f
    rows=[]
    for f in native:
        source=by_geometry.pop(oriented_key(f),None)
        if source is None:
            raise ValueError('Changed, inverted, duplicated or unmatched imported triangle')
        rows.append(dict(native_object_id=f.object_id,native_trisolation_id=f.trisolation_id,
            native_triangle_id=f.triangle_id,source_object_id=source.object_id,
            source_trisolation_id=source.trisolation_id,source_triangle_id=source.triangle_id))
    if by_geometry:
        raise ValueError('Missing source geometry in imported mesh')
    return rows


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--native-csv',type=Path,required=True)
    p.add_argument('--reference-csv',type=Path,required=True)
    p.add_argument('--output',type=Path,required=True)
    a=p.parse_args()
    rows=reconcile(a.native_csv,a.reference_csv)
    with a.output.open('x',encoding='utf8',newline='') as stream:
        writer=csv.DictWriter(stream,fieldnames=list(rows[0]))
        writer.writeheader();writer.writerows(rows)
    print(json.dumps(dict(triangles=len(rows),source_groups=len({(r['source_object_id'],r['source_trisolation_id']) for r in rows}),
        native_csv_sha256=hashlib.sha256(a.native_csv.read_bytes()).hexdigest(),
        reference_csv_sha256=hashlib.sha256(a.reference_csv.read_bytes()).hexdigest(),
        mapping_sha256=hashlib.sha256(a.output.read_bytes()).hexdigest(),coordinate_error=0,
        comparison='EXACT_ORIENTED_GEOMETRY',native_ids_changed=True)))
