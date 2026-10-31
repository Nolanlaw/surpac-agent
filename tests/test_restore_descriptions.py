"""A CAD attribute-loss repair must not invent identity or move geometry."""
import copy
from pathlib import Path
import tempfile
import unittest

from surpac_bridge.session_commands import SessionCommands, normalize_geometry, restore_descriptions
from tests.test_session_commands import NativeFixture


class RestoreDescriptionsTests(unittest.TestCase):
    def setUp(self):
        self.source = [dict(string_id=1,segment_index=0,point_index=i,x=i*10.,y=0.,z=100.,
                            d1='',d2=str(i*10),d3='',d100='LAST') for i in range(3)]
        self.target = [dict(r,d1='',d2='1',d100='') for r in self.source]

    def test_retains_target_xyz_and_copies_all_descriptions_including_empty_d1(self):
        self.target[1]['z'] += .0004
        before=copy.deepcopy(self.target)
        result,proof=restore_descriptions(self.target,self.source)
        self.assertEqual([r['z'] for r in result],[r['z'] for r in self.target])
        self.assertTrue(all(r['d1']=='' and r['d100']=='LAST' for r in result))
        self.assertGreater(proof['changed_description_fields'],0)
        self.assertFalse(proof['observations_inferred'])
        self.assertEqual(self.target,before)

    def test_refuses_removed_reordered_renumbered_or_moved_vertices(self):
        for target in (self.target[:-1],self.target[::-1],
                       [dict(r,string_id=2) for r in self.target],
                       [dict(r,z=r['z']+.002) for r in self.target]):
            with self.subTest(target=target),self.assertRaises(ValueError):
                restore_descriptions(target,self.source)

    def test_preview_apply_save_preserves_both_originals(self):
        with tempfile.TemporaryDirectory() as directory:
            native=NativeFixture()
            native.layers={'source':copy.deepcopy(self.source),'cad':copy.deepcopy(self.target)}
            service=SessionCommands(Path(directory),'fixture',native)
            base,source=service.object_state('cad'),service.object_state('source')
            before=copy.deepcopy(native.layers)
            preview=service.preview('p1',base,'restore_descriptions',source=source)
            self.assertEqual(preview['state'],'SUCCEEDED')
            self.assertEqual(native.layers['source'],before['source'])
            self.assertEqual(native.layers['cad'],before['cad'])
            applied=service.apply('a1','p1')
            self.assertEqual(native.layers[applied['applied']['layer']],normalize_geometry(self.source))
            saved=service.save_copy('s1',applied['applied'])
            self.assertTrue(saved['native_reopen_verified'])

    def test_changed_source_invalidates_preview_before_new_layer(self):
        with tempfile.TemporaryDirectory() as directory:
            native=NativeFixture()
            native.layers={'source':copy.deepcopy(self.source),'cad':copy.deepcopy(self.target)}
            service=SessionCommands(Path(directory),'fixture',native)
            service.preview('p1',service.object_state('cad'),'restore_descriptions',source=service.object_state('source'))
            native.layers['source'][0]['d2']='CHANGED'
            calls=native.calls.count('create_string')
            with self.assertRaisesRegex(ValueError,'Preview changed'):
                service.apply('a1','p1')
            self.assertEqual(native.calls.count('create_string'),calls)


if __name__=='__main__':
    unittest.main()
