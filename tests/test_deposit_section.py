import sys
from pathlib import Path
import unittest
import json
import tempfile
import subprocess
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'tools'))
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'src'))
from deposit_section import frame,slices,clip,rows_for
import deposit_section as module
from surpac_bridge.session_commands import normalize_geometry

class DepositSections(unittest.TestCase):
    def test_script_uses_its_own_helpers_with_embedded_runtime_paths(self):
        with tempfile.TemporaryDirectory() as directory:
            other = Path(directory)
            (other / 'deposit_validation_mcp.py').write_text(
                "raise RuntimeError('wrong installation helper imported')\n", encoding='utf8')
            code = ("import runpy,sys;sys.path.insert(0,sys.argv[2]);"
                    "runpy.run_path(sys.argv[1],run_name='section_entry_probe');"
                    "print(sys.modules['deposit_validation_mcp'].__file__)")
            completed = subprocess.run([sys.executable, '-I', '-X', 'utf8', '-c', code,
                str(Path(module.__file__).resolve()), str(other)], capture_output=True, text=True,
                encoding='utf8')
            self.assertEqual(completed.returncode, 0, completed.stderr)
            self.assertEqual(Path(completed.stdout.strip()).resolve(),
                             Path(module.__file__).resolve().with_name('deposit_validation_mcp.py'))

    def test_frame_and_slab_clipping(self):
        u,n,length=frame([10,20],[10,40])
        self.assertEqual((u,n,length),((0,1),(-1,0),20))
        self.assertEqual(clip((-5,0),(25,0),20,1),(1/6,5/6))
        self.assertIsNone(clip((0,3),(20,3),20,1))
        with self.assertRaises(ValueError):frame([0,0],[0,0])

    def test_vertex_and_shared_edge_cuts_not_lost_or_duplicated(self):
        triangles=[[[0,-1,0],[0,1,0],[1,0,1]],[[0,-1,0],[1,0,1],[1,-1,0]]]
        result=slices(triangles,[-1,0],[2,0])
        self.assertEqual(len(result),1)
        self.assertEqual(sorted(result[0]),[[0.,0.,0.],[1.,0.,1.]])

    def test_coplanar_pair_has_boundary_without_internal_diagonal(self):
        triangles=[[[0,0,0],[1,0,0],[1,0,1]],[[0,0,0],[1,0,1],[0,0,1]]]
        result=slices(triangles,[-1,0],[2,0])
        self.assertEqual(len(result),4)
        self.assertTrue(all(not (a[0]!=b[0] and a[2]!=b[2]) for a,b in result))

    def test_export_uses_two_point_segments_and_explicit_display_attributes(self):
        rows=rows_for([([[1,2,3],[2,3,4]],('H','native_check_point_polyline','display_depth_approx'))],1)
        self.assertEqual(len(normalize_geometry(rows)),2)
        self.assertEqual(rows[0]['d3'],'display_depth_approx')
        self.assertEqual([r['point_index'] for r in rows],[0,1])

    def test_source_bound_preparation_reuse_and_changed_export_refusal(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);source=root/'source';source.mkdir()
            for name in ('plan.json','verified.json'):(source/name).write_text('{}',encoding='utf8')
            (source/'mesh.json').write_text(json.dumps({'points':[[0,-1,0],[0,1,0],[1,0,1]],'faces':[[0,1,2]]}),encoding='utf8')
            (source/'trajectory.csv').write_text('hole_id,depth,x,y,z\nH,0,1,-1,2\nH,10,1,1,-2\n',encoding='utf8')
            templates=root/'templates/section-delivery';templates.mkdir(parents=True)
            original=Path(__file__).resolve().parents[1]/'templates/section-delivery/native_plot.tcl.template'
            (templates/'native_plot.tcl.template').write_text(original.read_text(encoding='utf8'),encoding='utf8')
            reopen=root/'surpac/session/verify_section_reopen.tcl';reopen.parent.mkdir(parents=True)
            reopen.write_text((Path(module.__file__).resolve().parents[1]/'surpac/session/verify_section_reopen.tcl').read_text(encoding='utf8'),encoding='utf8')
            args=dict(run_id='r',section_id='s',start_xy_m=[0.,0.],end_xy_m=[2.,0.],half_width_m=2.)
            with patch.object(module,'successful',return_value=(source,{},{})):
                result=module.prepare(root,args)
                self.assertEqual(result['hole_segments'],1)
                self.assertEqual(result['mesh_segments'],1)
                self.assertTrue(module.prepare(root,args)['reused'])
                Path(result['world_str']).write_text('modified',encoding='utf8')
                with self.assertRaisesRegex(ValueError,'artifact changed'):module.prepare(root,args)

    def test_busy_native_writer_does_not_leave_defaults_or_launch_marker(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);dest=module.folder_for(root,'s');dest.mkdir(parents=True)
            module.put(dest/'prepared.json',{'run_id':'r','files':{}})
            args=dict(section_id='s',prepared_sha256=module.sha(dest/'prepared.json'))
            with patch.object(module,'successful',return_value=(root,{},{})),patch.object(module,'acquire_native_lock',side_effect=RuntimeError('busy')),patch.object(module,'isolate_native_config') as copy:
                with self.assertRaisesRegex(RuntimeError,'busy'):module.launch(root,args)
                copy.assert_not_called()
                self.assertFalse((dest/'plot_job.json').exists())

    def test_prepare_generates_source_bound_annotations_manifest_and_str(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / 'source'
            source.mkdir()
            plan = {
                "summary": {
                    "element_units": {"cu": "source_unit"},
                }
            }
            (source / 'plan.json').write_text(json.dumps(plan), encoding='utf8')
            (source / 'verified.json').write_text('{}', encoding='utf8')
            (source / 'mesh.json').write_text(json.dumps({
                'points': [[0, -1, 0], [0, 1, 0], [1, 0, 1]],
                'faces': [[0, 1, 2]],
            }), encoding='utf8')
            # Multiple holes: H1 in-corridor, H2 off-section
            (source / 'trajectory.csv').write_text(
                'hole_id,depth,x,y,z\n'
                'H1,0,1,0,2\n'
                'H1,10,1,0,-2\n'
                'H2,0,1,50,2\n'
                'H2,10,1,50,-2\n',
                encoding='utf8',
            )
            # Explicit lithology table
            (source / 'native_lithology.csv').write_text(
                'hole_id,depth_from,depth_to,lithology\n'
                'H1,0.0,5.0,AND\n'
                'H1,6.0,10.0,MS\n',
                encoding='utf8',
            )
            # Explicit assay table with exact, censored, and missing values
            (source / 'native_assay.csv').write_text(
                'hole_id,depth_from,depth_to,cu,raw_cu,flag_cu\n'
                'H1,0.0,4.0,0.85,0.85,exact\n'
                'H1,4.0,8.0,-1.0,<0.01,<dl\n'
                'H1,8.0,10.0,-1.0,,missing\n',
                encoding='utf8',
            )
            templates = root / 'templates/section-delivery'
            templates.mkdir(parents=True)
            original = Path(__file__).resolve().parents[1] / 'templates/section-delivery/native_plot.tcl.template'
            (templates / 'native_plot.tcl.template').write_text(original.read_text(encoding='utf8'), encoding='utf8')
            reopen=root/'surpac/session/verify_section_reopen.tcl';reopen.parent.mkdir(parents=True)
            reopen.write_text((Path(module.__file__).resolve().parents[1]/'surpac/session/verify_section_reopen.tcl').read_text(encoding='utf8'),encoding='utf8')

            args = dict(run_id='r', section_id='sec_annot', start_xy_m=[0., 0.], end_xy_m=[2., 0.], half_width_m=2.)
            with patch.object(module, 'successful', return_value=(source, plan, {})):
                result = module.prepare(root, args)

                # Check receipt keys
                self.assertIn('annotations_manifest', result)
                self.assertIn('annotations_str', result)
                self.assertEqual(result['hole_labels_count'], 1)  # Only H1 in corridor
                self.assertEqual(result['lithology_status'], 'PRESENT')
                self.assertEqual(result['assay_status'], 'PRESENT')
                self.assertTrue(result['native_reopen_required'])
                self.assertIn('native_reopen.tcl',result['files'])

                # Check files exist on disk
                manifest_path = Path(result['annotations_manifest'])
                annot_str_path = Path(result['annotations_str'])
                self.assertTrue(manifest_path.is_file())
                self.assertTrue(annot_str_path.is_file())
                import csv
                with Path(result['interval_register_csv']).open(encoding='utf-8-sig',newline='') as stream:
                    register=list(csv.DictReader(stream))
                self.assertEqual(len(register),5)
                missing=[r for r in register if r['status']=='missing']
                self.assertEqual(len(missing),1)
                self.assertEqual(missing[0]['value'],'')
                self.assertEqual(missing[0]['source_file'],'native_assay.csv')
                self.assertEqual(missing[0]['source_depth_from_m'],'8.0')
                self.assertTrue(all(r['source_table_record'] for r in register))

                # Validate manifest content
                manifest = json.loads(manifest_path.read_text(encoding='utf8'))
                self.assertEqual(manifest['schema'], 'section-annotations/v1')
                self.assertEqual(manifest['density']['status'], 'UNAVAILABLE')
                self.assertEqual(manifest['qaqc']['status'], 'UNAVAILABLE')
                self.assertFalse(manifest['native_text_stage']['rendered'])
                self.assertEqual(manifest['native_text_stage']['stage'], 'PREPARED_PENDING_NATIVE_PLOT')
                self.assertEqual(manifest['hole_labels'][0]['trace_type'], 'native_check_point_polyline')

                # Check strings in section_annotations.str
                annot_content = annot_str_path.read_text(encoding='utf8')
                self.assertIn('COLLAR_LABEL', annot_content)
                self.assertIn('cu:0.85', annot_content)
                self.assertIn('cu:<0.01', annot_content)
                self.assertIn('AND', annot_content)
                self.assertIn('MS', annot_content)

                # Check reuse and tampering detection
                self.assertTrue(module.prepare(root, args)['reused'])
                original_assay = (source / 'native_assay.csv').read_bytes()
                (source / 'native_assay.csv').write_bytes(original_assay.replace(b'0.85', b'0.86'))
                with self.assertRaisesRegex(ValueError, 'binds a different request'):
                    module.prepare(root, args)
                with self.assertRaisesRegex(ValueError, 'annotation source changed'):
                    module.check_annotation_inputs(source, result)
                (source / 'native_assay.csv').write_bytes(original_assay)
                annot_str_path.write_text('tampered', encoding='utf8')
                with self.assertRaisesRegex(ValueError, 'artifact changed'):
                    module.prepare(root, args)

    def test_fresh_native_reopen_busy_does_not_create_a_launch(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);dest=root/'section';dest.mkdir()
            job=dict(owner='section-test',token='token',prepared_sha256='a'*64,state='RUNNING',plot_verified=True)
            with patch.object(module,'acquire_native_lock',side_effect=FileExistsError('another owner')),patch.object(module,'launch_surpac') as launch:
                result=module.reconcile_reopen(root,dest,{},job)
                self.assertEqual(result['phase'],'waiting_for_native_reopen')
                launch.assert_not_called()
                self.assertFalse((dest/'reopen_job.json').exists())

    def test_fresh_native_reopen_unknown_launch_is_not_replayed(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);dest=root/'section';dest.mkdir()
            module.put(dest/'reopen_job.json',dict(state='LAUNCHING',owner='test',token='token'))
            with patch.object(module,'launch_surpac') as launch:
                result=module.reconcile_reopen(root,dest,{},dict(state='RUNNING'))
                self.assertEqual(result['state'],'UNKNOWN_REQUIRES_RECONCILIATION')
                launch.assert_not_called()

    def test_native_reopen_requires_actual_recall_and_all_attribute_readbacks(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);dest=root/'section';folder=dest/'native-reopen';folder.mkdir(parents=True)
            defaults=root/'defaults.ssi';defaults.write_bytes(b'protected')
            row=dict(string_id=1,segment_index=0,point_index=0,x=1,y=2,z=3,d1='source',d100='retained')
            names=['section_world_points.str','section_projected_intervals.str','section_envelope_slices.str','section_annotations.str']
            for name in names:
                module.write_native_string(dest/name,[row])
                module.write_native_string(folder/name,[row])
                module.write_native_string(folder/name.replace('.str','_readback.str'),[row])
            (folder/'section_h_h.dwf').write_bytes(b'exact original dwf')
            reopen=dict(state='RUNNING',pid=123,start_time='456',owner='test',token='token',
                        source_hashes={'section_h_h.dwf':module.sha(folder/'section_h_h.dwf')},
                        defaults=dict(source=str(defaults),sha256=module.sha(defaults)))
            module.put(dest/'reopen_job.json',reopen)
            receipt='pid\t123\nstate\tdwf_recalled_for_visual_check\nplot_preview_status\t0\ndwf_recall_status\t0\nplot_editor_before\tdraftsight\nplot_editor_after\tdraftsight\n'
            (folder/'native_reopen_receipt.tsv').write_text(receipt,encoding='utf8')
            job=dict(state='RUNNING',checks={'dwf':{}},output_hashes={})
            with patch.object(module,'process_alive',return_value=False),patch.object(module,'release_native_lock'):
                result=module.reconcile_reopen(root,dest,{},job)
            self.assertEqual(result['state'],'SUCCEEDED')
            self.assertTrue(result['native_reopen_verified'])
            self.assertTrue(result['checks']['dwf']['native_reopen_verified'])
            self.assertEqual(len(result['reopen']['checks']),4)
            self.assertIn('native-reopen/section_annotations_readback.str',result['output_hashes'])
            # A later result may not reuse a success after a changed D100.
            module.write_native_string(folder/'section_annotations_readback.str',[dict(row,d100='changed')])
            module.put(dest/'different-prepared.json',{})
            (dest/'reopen_job.json').write_text(json.dumps(reopen),encoding='utf8')
            with patch.object(module,'process_alive',return_value=False),patch.object(module,'release_native_lock'):
                changed=module.reconcile_reopen(root,dest,{},dict(state='RUNNING',checks={'dwf':{}},output_hashes={}))
            self.assertEqual(changed['state'],'VERIFICATION_FAILED')
            self.assertNotIn('native_reopen_verified',changed)

if __name__=='__main__':unittest.main()
