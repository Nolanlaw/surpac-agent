import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
import sys
import asyncio
from unittest.mock import patch
from mcp.server.fastmcp.exceptions import ToolError

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'tools'))
from product_mcp_server import ArtifactInfoInput, MeshPairStageInput, StageInput, artifact_info, stage_files, stage_mesh_pair
import product_mcp_server as product

class ProductInputs(unittest.TestCase):
    def test_inspect_selected_project_dtm_reports_actual_pair_fingerprints(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory)
            data=root/'runs'/'model'
            data.mkdir(parents=True)
            (data/'body.dtm').write_bytes(b'body.str,native DTM')
            (data/'body.str').write_bytes(b'native STR')
            result=artifact_info(ArtifactInfoInput(artifact='runs/model/body.dtm'),root)
            import hashlib
            self.assertEqual(result['sha256'],hashlib.sha256(b'body.str,native DTM').hexdigest())
            self.assertEqual(result['paired_str']['sha256'],hashlib.sha256(b'native STR').hexdigest())
            self.assertEqual(result['paired_str']['artifact'],'runs/model/body.str')
            with self.assertRaises(ValueError):
                artifact_info(ArtifactInfoInput(artifact='../outside.dtm'),root)

    def test_stage_real_named_dtm_pair_without_touching_originals(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory)
            original=root/'external'
            original.mkdir()
            dtm=original/'deposit1.dtm'
            pair=original/'deposit1.str'
            dtm.write_bytes(b'deposit1.str,fixture DTM')
            pair.write_bytes(b'fixture paired STR')
            app=root/'app'
            app.mkdir()
            params=MeshPairStageInput(batch_id='mesh-01',dtm_path=str(dtm))
            result=stage_mesh_pair(params,app)
            self.assertEqual(result['dtm']['artifact'],'runs/input-batches/mesh-01/deposit1.dtm')
            self.assertEqual((app/result['dtm']['artifact']).read_bytes(),dtm.read_bytes())
            self.assertEqual((app/result['paired_str']['artifact']).read_bytes(),pair.read_bytes())
            self.assertTrue(stage_mesh_pair(params,app)['reused'])
            pair.write_bytes(b'changed input')
            with self.assertRaisesRegex(ValueError,'changed'):
                stage_mesh_pair(params,app)
            self.assertEqual((app/result['paired_str']['artifact']).read_bytes(),b'fixture paired STR')

    def test_mesh_stage_requires_a_real_pair_before_copy(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory)
            dtm=root/'missingpair.dtm'
            dtm.write_bytes(b'dtm')
            app=root/'app'
            app.mkdir()
            with self.assertRaises((ValueError,FileNotFoundError)):
                stage_mesh_pair(MeshPairStageInput(batch_id='no-pair',dtm_path=str(dtm)),app)
            self.assertFalse((app/'runs/input-batches/no-pair').exists())

    def test_legacy_portable_entry_reuses_the_same_agent_instead_of_a_stale_copy(self):
        import runpy
        import agent_mcp
        namespace = runpy.run_path(str(ROOT / 'tools/product_stdio_entry.py'))
        self.assertIs(namespace['mcp'], agent_mcp.mcp)
        names = {tool.name for tool in asyncio.run(agent_mcp.AgentMCP(profile='legacy').list_tools())}
        self.assertIn('surpac_describe_tool', names)
        self.assertIn('surpac_help_read', names)
        self.assertIn('surpac_controls_get_launch', names)
        self.assertIn('surpac_trace_mesh_ray', names)
        self.assertIn('surpac_trace_mesh_pixel', names)
        self.assertIn('surpac_measure_xyz', names)
        self.assertIn('surpac_get_artifact_info', names)
        self.assertIn('surpac_stage_mesh_pair', names)
        self.assertIn('surpac_read_text_artifact', names)
        self.assertIn('surpac_controls_capture', names)

    def test_portable_plan_schema_admits_only_available_actions(self):
        async def check():
            tools = {tool.name: tool for tool in await product.mcp.list_tools()}
            schema = tools['surpac_plan_task'].inputSchema
            step_schema = next(value for value in schema['$defs'].values()
                               if 'action' in value.get('properties', {}))
            self.assertNotIn('reuse_update', step_schema['properties']['action']['enum'])
            with patch.object(product.session_service.tasks, 'plan') as planner:
                with self.assertRaises(ToolError):
                    await product.mcp.call_tool('surpac_plan_task', {'params': {
                        'task_id': 'not-portable', 'steps': [{'id': 'old', 'action': 'reuse_update',
                            'arguments': {}, 'depends_on': []}]}})
                planner.assert_not_called()
        asyncio.run(check())

    def test_real_bytes_and_same_batch_reuse_then_source_drift(self):
        with tempfile.TemporaryDirectory() as directory:
            base=Path(directory)
            external=base/'原始 collar.csv'
            original='hole_id,x,y,z\nA,1,2,3\n'.encode('utf8')
            external.write_bytes(original)
            app=base/'独立 安装'
            app.mkdir()
            request=StageInput(batch_id='survey-01',files={'collar':str(external)})
            result=stage_files(request,app)
            self.assertEqual(original,external.read_bytes())
            self.assertEqual(original,(app/result['files'][0]['path']).read_bytes())
            self.assertTrue(stage_files(request,app)['reused'])
            external.write_text('changed',encoding='utf8')
            with self.assertRaisesRegex(ValueError,'changed'):
                stage_files(request,app)
            self.assertEqual(original,(app/result['files'][0]['path']).read_bytes())

    def test_refuse_unselected_or_unsupported_input_before_creating_batch(self):
        with tempfile.TemporaryDirectory() as directory:
            app=Path(directory)
            with self.assertRaises(ValueError):
                stage_files(StageInput(batch_id='a',files={'data':'relative.csv'}),app)
            unrelated=app/'private.toml'
            unrelated.write_text('must not copy',encoding='utf8')
            with self.assertRaises(ValueError):
                stage_files(StageInput(batch_id='a',files={'data':str(unrelated)}),app)
            self.assertFalse((app/'runs').exists())

    def test_refuse_staged_tampering_and_incomplete_batch(self):
        with tempfile.TemporaryDirectory() as directory:
            base=Path(directory)
            original=base/'data.csv'
            original.write_text('a,b\n1,2',encoding='utf8')
            app=base/'app'
            app.mkdir()
            request=StageInput(batch_id='case',files={'assay':str(original)})
            receipt=stage_files(request,app)
            (app/receipt['files'][0]['path']).write_text('manual edit',encoding='utf8')
            with self.assertRaises(ValueError):stage_files(request,app)
            (app/'runs/input-batches/incomplete').mkdir()
            with self.assertRaisesRegex(ValueError,'unfinished'):
                stage_files(StageInput(batch_id='incomplete',files={'assay':str(original)}),app)

if __name__=='__main__':unittest.main()
