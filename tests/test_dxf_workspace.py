"""Explicit DXF metadata declarations retain originals and normal staging rules."""
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(ROOT/'src'),str(ROOT/'tools')]
from surpac_bridge.native_workspace import copy_inputs
from surpac_bridge.dxf_units import inspect_dxf_units
from tests.test_native_workspace import Manager


DXF=(b'0\r\nSECTION\r\n2\r\nHEADER\r\n9\r\n$ACADVER\r\n1\r\nAC1018\r\n'
     b'9\r\n$INSUNITS\r\n70\r\n1\r\n0\r\nENDSEC\r\n0\r\nSECTION\r\n2\r\nENTITIES\r\n'
     b'0\r\nPOINT\r\n10\r\n100.125\r\n20\r\n200.5\r\n30\r\n300.75\r\n'
     b'0\r\nENDSEC\r\n0\r\nEOF\r\n')


class DxfWorkspaceTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name)
        self.cwd=self.root/'runs/owned'
        self.cwd.mkdir(parents=True)
        self.source=self.root/'source.dxf'
        self.source.write_bytes(DXF)
        self.files=[dict(source=str(self.source),source_sha256=hashlib.sha256(DXF).hexdigest(),name='copied.dxf')]
        self.manager=Manager()

    def test_default_copy_is_byte_identical(self):
        result=copy_inputs(self.root,self.manager,self.cwd,'raw',self.files)
        self.assertEqual(Path(result['files'][0]['native_path']).read_bytes(),DXF)
        self.assertFalse(result['dxf_unit_metadata_declared'])
        self.assertNotIn('dxf_unit_declaration',result['files'][0])

    def test_declaration_changes_only_new_copy_and_receipt_is_json_serializable(self):
        result=copy_inputs(self.root,self.manager,self.cwd,'units',self.files,
            dxf_coordinate_unit='metre',dxf_unit_evidence='Explicit synthetic metre XYZ contract')
        item=result['files'][0]
        target=Path(item['native_path'])
        self.assertEqual(self.source.read_bytes(),DXF)
        self.assertEqual(inspect_dxf_units(target.read_bytes())['insunits_code'],6)
        self.assertEqual(target.read_bytes(),DXF.replace(b'70\r\n1\r\n',b'70\r\n6\r\n',1))
        self.assertFalse(item['dxf_unit_declaration']['scaled_coordinates'])
        self.assertTrue(item['dxf_unit_declaration']['proof']['all_other_bytes_retained'])
        json.dumps(result,allow_nan=False)

    def test_missing_unit_evidence_refuses_before_destination(self):
        for options in (dict(dxf_coordinate_unit='metre'),dict(dxf_unit_evidence='known m'),
                        dict(dxf_coordinate_unit='metre',dxf_unit_evidence='  ')):
            with self.subTest(options=options),self.assertRaises(ValueError):
                copy_inputs(self.root,self.manager,self.cwd,'no-evidence',self.files,**options)
        self.assertFalse((self.cwd/'inputs-no-evidence').exists())

    def test_binary_dxf_declaration_refuses_without_partial_copy(self):
        self.source.write_bytes(b'AutoCAD Binary DXF\x00')
        self.files[0]['source_sha256']=hashlib.sha256(self.source.read_bytes()).hexdigest()
        with self.assertRaises(ValueError):
            copy_inputs(self.root,self.manager,self.cwd,'binary',self.files,
                        dxf_coordinate_unit='metre',dxf_unit_evidence='known m')
        self.assertFalse((self.cwd/'inputs-binary').exists())

    def test_get_artifact_info_reports_header_only_without_unit_inference(self):
        import product_mcp_server as product
        path=self.cwd/'native.dxf'
        path.write_bytes(DXF)
        result=product.artifact_info(product.ArtifactInfoInput(artifact='runs/owned/native.dxf'),root=self.root)
        self.assertEqual(result['dxf_unit_metadata']['insunits_code'],1)
        self.assertEqual(result['dxf_unit_metadata']['unit_source'],'DXF_HEADER_ONLY')
        self.assertFalse(result['dxf_unit_metadata']['actual_coordinate_unit_confirmed'])
        self.assertEqual(path.read_bytes(),DXF)


if __name__=='__main__':
    unittest.main()
