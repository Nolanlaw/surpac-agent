import json
from pathlib import Path
import sys
import tempfile
import unittest

HERE=Path(__file__).resolve().parents[1]/'examples/exchange'
sys.path.insert(0,str(HERE))
from prepare_handover import derive_bundle
from validate_mesh_handover import parse_ascii_dxf, parse_reference_csv, validate_mesh_handover, verify_face_geometry


class CompactHandover(unittest.TestCase):
    def test_strict_bundle_and_independent_stl_read(self):
        original=(HERE/'native.dxf').read_bytes()
        with tempfile.TemporaryDirectory() as tmp:
            out=Path(tmp)/'handover'
            r=derive_bundle(HERE/'native.dxf',HERE/'native-triangles.csv',HERE/'mesh_handover_sidecar.json',out)
            self.assertEqual((r['face_count'],r['layer_count'],r['r12_truncated_faces']),(1024,64,0))
            self.assertEqual(r['max_coordinate_error'],0)
            meta=json.loads((out/'mesh_sidecar.json').read_text(encoding='utf8'))
            self.assertEqual(len(meta['group_identity']),64)
            groups=set();vertices=[];normals=[]
            for line in (out/'mesh.stl').read_text(encoding='ascii').splitlines():
                words=line.split()
                if words[0]=='solid': groups.add(words[1])
                elif words[0]=='vertex': vertices.append(tuple(map(float,words[1:])))
                elif words[:2]==['facet','normal']: normals.append(tuple(map(float,words[2:])))
            self.assertEqual(groups,set(meta['group_identity']))
            self.assertEqual(len(vertices),3072)
            reference=parse_reference_csv((HERE/'native-triangles.csv').read_bytes())
            self.assertEqual(vertices,[p for f in reference for p in f.vertices])
            self.assertEqual(len(normals),1024)
        self.assertEqual((HERE/'native.dxf').read_bytes(),original)

    def test_native_collision_requires_explicit_compatibility(self):
        with self.assertRaises(ValueError):
            validate_mesh_handover(HERE/'native.dxf',HERE/'native-triangles.csv',HERE/'mesh_handover_sidecar.json')

    def test_reference_duplicate_identity_refused(self):
        raw=(HERE/'native-triangles.csv').read_text(encoding='utf8').splitlines()
        with self.assertRaisesRegex(ValueError,'Duplicate native triangle identity'):
            parse_reference_csv(('\n'.join([raw[0],raw[1],raw[1]])+'\n').encode())

    def test_invalid_tolerance_refused(self):
        _,faces=parse_ascii_dxf((HERE/'native.dxf').read_bytes())
        ref=parse_reference_csv((HERE/'native-triangles.csv').read_bytes())
        for tolerance in [True,0,-1,float('nan'),float('inf')]:
            with self.assertRaises(ValueError): verify_face_geometry(faces,ref,tolerance)


if __name__=='__main__': unittest.main()
