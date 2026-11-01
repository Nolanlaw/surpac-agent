import sys,tempfile,unittest
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'src'))
from surpac_bridge.stope_project import validate_stope_project

class StopeProjectEdges(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name).resolve();(self.root/'model.mdl').write_bytes(b'SYNTHETIC')
        self.xml=self.root/'project.xml'
    def content(self,output='out.dtm',second='out.csv'):
        return '<Activity description="合成"><Input><geovia_blockmodel file_name="model.mdl"/></Input><Output><geovia_output_triangulation database_name="'+output+'"/><csv file_name="'+second+'"/></Output></Activity>'
    def test_xml_bom_encodings_preserve_actual_nonpath_text(self):
        for encoding in ['utf-8-sig','utf-16','utf-32','gb18030']:
            with self.subTest(encoding=encoding):
                self.xml.write_bytes(self.content().encode(encoding))
                r=validate_stope_project(self.xml,self.root,None)
                self.assertEqual(len(r['references']),3)
    def test_windows_stream_and_reserved_characters_refused(self):
        for bad in ['out:stream.dtm','out|x.dtm','out<x.dtm']:
            with self.subTest(path=bad):
                self.xml.write_text(self.content(bad),encoding='utf8')
                with self.assertRaises(ValueError):validate_stope_project(self.xml,self.root,None)
    def test_explicit_output_cannot_overwrite_paired_str(self):
        self.xml.write_text(self.content(second='OUT.STR'),encoding='utf8')
        with self.assertRaisesRegex(ValueError,'paired STR'):validate_stope_project(self.xml,self.root,None)
    def test_casefold_duplicate_output_refused(self):
        self.xml.write_text(self.content(second='OUT.DTM'),encoding='utf8')
        with self.assertRaisesRegex(ValueError,'Duplicate output'):validate_stope_project(self.xml,self.root,None)

if __name__=='__main__':unittest.main()
