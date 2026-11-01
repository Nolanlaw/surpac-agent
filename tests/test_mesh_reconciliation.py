import csv,io,json,subprocess,sys,tempfile,unittest
from pathlib import Path
HERE=Path(__file__).resolve().parents[1]/'examples/exchange'
sys.path.insert(0,str(HERE))
from reconcile_imported_identity import reconcile

class MeshReconciliationTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.path=Path(self.tmp.name)/'native.csv'
        self.raw=list(csv.reader(io.StringIO((HERE/'native-triangles.csv').read_text(encoding='utf8'))))
    def write(self,rows):
        with self.path.open('w',newline='',encoding='utf8') as f: csv.writer(f).writerows(rows)
    def test_preserves_original_triangle_identity_after_native_renumbering(self):
        rows=[self.raw[0]]
        for i,row in enumerate(self.raw[1:],1):
            r=row[:];r[:3]=['91','1',str(i)];rows.append(r)
        self.write(rows);out=reconcile(self.path,HERE/'native-triangles.csv')
        self.assertEqual(len(out),1024)
        self.assertEqual(len({r['source_trisolation_id'] for r in out}),64)
        self.assertEqual({r['native_object_id'] for r in out},{91})
    def test_reversed_normals_refused(self):
        rows=[r[:] for r in self.raw];rows[1][6:9],rows[1][9:12]=rows[1][9:12],rows[1][6:9]
        self.write(rows)
        with self.assertRaisesRegex(ValueError,'inverted'): reconcile(self.path,HERE/'native-triangles.csv')
    def test_changed_coordinate_refused(self):
        rows=[r[:] for r in self.raw];rows[1][3]=str(float(rows[1][3])+.1);self.write(rows)
        with self.assertRaisesRegex(ValueError,'unmatched'):reconcile(self.path,HERE/'native-triangles.csv')
    def test_missing_face_refused(self):
        self.write(self.raw[:-1])
        with self.assertRaisesRegex(ValueError,'triangle count'):reconcile(self.path,HERE/'native-triangles.csv')
    def test_duplicate_geometry_cannot_invent_identity(self):
        rows=[r[:] for r in self.raw];rows[2][3:]=rows[1][3:];self.write(rows)
        with self.assertRaisesRegex(ValueError,'duplicated'):reconcile(self.path,HERE/'native-triangles.csv')
    def test_cli_default_uses_strict_prepared_bundle(self):
        p=subprocess.run([sys.executable,str(HERE/'validate_mesh_handover.py'),'--json'],capture_output=True,text=True)
        self.assertEqual(p.returncode,0,p.stderr);r=json.loads(p.stdout)
        self.assertEqual((r['face_count'],r['layer_count'],r['r12_truncated_faces']),(1024,64,0))

if __name__=='__main__':unittest.main()
