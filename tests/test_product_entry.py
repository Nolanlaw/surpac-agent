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
from product_mcp_server import StageInput, stage_files
import product_mcp_server as product

class ProductInputs(unittest.TestCase):
    def test_legacy_portable_entry_reuses_the_same_agent_instead_of_a_stale_copy(self):
        import runpy
        import agent_mcp
        namespace = runpy.run_path(str(ROOT / 'tools/product_stdio_entry.py'))
        self.assertIs(namespace['mcp'], agent_mcp.mcp)
        names = {tool.name for tool in asyncio.run(namespace['mcp'].list_tools())}
        self.assertIn('surpac_describe_tool', names)
        self.assertIn('surpac_help_read', names)
        self.assertIn('surpac_controls_get_launch', names)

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
