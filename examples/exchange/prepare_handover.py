"""Derive compact, unambiguous DXF/STL from a verified native mesh snapshot.

Keeps the native export intact. It does not create geological attributes or run
Itasca. The caller supplies units/CRS in an existing SHA-bound source sidecar.
"""
import argparse
from collections import defaultdict
import hashlib
import json
import math
from pathlib import Path
from validate_mesh_handover import parse_reference_csv, validate_mesh_handover


def derive_bundle(dxf, reference, sidecar, destination):
    dxf,reference,sidecar,destination=map(Path,(dxf,reference,sidecar,destination))
    # Compatibility is explicit for the source diagnosis. Final output is strict.
    verified=validate_mesh_handover(dxf,reference,sidecar,allow_r12_truncation=True)
    raw=reference.read_bytes()
    faces=parse_reference_csv(raw)
    groups=defaultdict(list)
    for face in faces:
        groups[(face.object_id,face.trisolation_id)].append(face)
    names={key:f'O{key[0]}_T{key[1]}' for key in groups}
    if any(len(name)>31 for name in names.values()):
        raise ValueError('Compact legacy layer name exceeds31 characters')
    pairs=[(0,'SECTION'),(2,'HEADER'),(9,'$ACADVER'),(1,'AC1009'),(0,'ENDSEC'),
           (0,'SECTION'),(2,'TABLES'),(0,'TABLE'),(2,'LAYER'),(70,len(groups))]
    for name in names.values():
        pairs += [(0,'LAYER'),(2,name),(70,0),(62,7),(6,'CONTINUOUS')]
    pairs += [(0,'ENDTAB'),(0,'ENDSEC'),(0,'SECTION'),(2,'ENTITIES')]
    for face in faces:
        pairs += [(0,'3DFACE'),(8,names[(face.object_id,face.trisolation_id)])]
        # Canonical triangular3DFACE repeats its third vertex as the fourth.
        for i,point in enumerate((*face.vertices,face.v2)):
            pairs += [(10+i,format(point[0],'.17g')),(20+i,format(point[1],'.17g')),
                      (30+i,format(point[2],'.17g'))]
    pairs += [(0,'ENDSEC'),(0,'EOF')]
    dxf_bytes=''.join(f'{code}\n{value}\n' for code,value in pairs).encode('ascii')
    stl=[]
    for key,entries in groups.items():
        name=names[key]
        stl.append('solid '+name)
        for f in entries:
            a=tuple(y-x for x,y in zip(f.v0,f.v1));b=tuple(y-x for x,y in zip(f.v0,f.v2))
            n=(a[1]*b[2]-a[2]*b[1],a[2]*b[0]-a[0]*b[2],a[0]*b[1]-a[1]*b[0])
            length=math.hypot(*n)
            if not math.isfinite(length) or not length:
                raise ValueError('Degenerate or unrepresentable mesh normal')
            stl += ['facet normal '+' '.join(format(v/length,'.17g') for v in n),'outer loop']
            stl += ['vertex '+' '.join(format(v,'.17g') for v in p) for p in f.vertices]
            stl += ['endloop','endfacet']
        stl.append('endsolid '+name)
    stl_bytes=('\n'.join(stl)+'\n').encode('ascii')
    output=json.loads(sidecar.read_text(encoding='utf8'))
    output.pop('$schema',None)
    output.update(schema='SurpacAgent-MeshExchange/v1',
        data_kind='SYNTHETIC_ENGINEERING_FIXTURE' if output.get('data_kind')=='SYNTHETIC_ENGINEERING_FIXTURE' else 'AS_DECLARED_IN_SOURCE',
        native_export_preserved=True,derived_from_sha256=verified.dxf_sha256,
        group_identity={name:{'object_id':k[0],'trisolation_id':k[1]} for k,name in names.items()})
    output['bound_files']={'geometry_dxf':{'path':'mesh1.dxf','sha256':hashlib.sha256(dxf_bytes).hexdigest()},
        'attribute_csv':{'path':'native-triangles.csv','sha256':hashlib.sha256(raw).hexdigest()},
        'geometry_stl':{'path':'mesh.stl','sha256':hashlib.sha256(stl_bytes).hexdigest()}}
    output['target_recipes']['itasca']['command']="geometry import 'mesh1.dxf' format dxf"
    output['target_recipes']['itasca']['stl_command']="geometry import 'mesh.stl' format stl"
    output['target_recipes']['itasca'].pop('layer_truncation_warning',None)
    output['provenance']['native_exporter_observed_layer_length']=16
    output['provenance']['dxf_standard']='Derived ASCII DXF AC1009'
    output['units']['dxf_insunits_status']='ABSENT_IN_AC1009_HEADER'
    output['provenance']['derived_grouping']='Compact unique O{object}_T{trisolation}; no collided groups'
    output['provenance'].pop('layer_name_length_limit',None)
    output['provenance'].pop('layer_truncation_impact',None)
    destination.mkdir(parents=True,exist_ok=False)
    (destination/'mesh1.dxf').write_bytes(dxf_bytes)
    (destination/'mesh.stl').write_bytes(stl_bytes)
    (destination/'native-triangles.csv').write_bytes(raw)
    (destination/'mesh_sidecar.json').write_text(json.dumps(output,ensure_ascii=False,indent=2),encoding='utf8')
    result=validate_mesh_handover(destination/'mesh1.dxf',destination/'native-triangles.csv',destination/'mesh_sidecar.json')
    return result.to_dict()


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--dxf',type=Path,required=True)
    p.add_argument('--reference',type=Path,required=True)
    p.add_argument('--sidecar',type=Path,required=True)
    p.add_argument('--destination',type=Path,required=True)
    a=p.parse_args()
    print(json.dumps(derive_bundle(a.dxf,a.reference,a.sidecar,a.destination),indent=2))
