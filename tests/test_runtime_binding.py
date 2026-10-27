"""Bindings must follow a fresh installation, not its developer's machine."""
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'src'))
from surpac_bridge.runtime import settings,scientific_python,surpac_executable


class RuntimeBindingTests(unittest.TestCase):
    def test_private_interpreter_is_anchored_to_unicode_installation(self):
        with tempfile.TemporaryDirectory(prefix='安装 space ') as folder:
            root=Path(folder);(root/'runtime').mkdir();(root/'runtime/python.exe').touch()
            self.assertEqual(scientific_python(root),root/'runtime/python.exe')
            (root/'runtime.local.json').write_text(json.dumps({'schema':'surpac-runtime/v1',
                'scientific_python':'runtime/python.exe'}),encoding='utf8')
            self.assertEqual(scientific_python(root),(root/'runtime/python.exe').resolve())

    def test_explicit_binding_and_missing_binding_never_guess_developer_surpac(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)
            self.assertEqual(surpac_executable(root),root/'UNCONFIGURED_SURPAC/surpac2.exe')
            native=root/'Other Drive/x64/bin/surpac2.exe'
            (root/'runtime.local.json').write_text(json.dumps({'schema':'surpac-runtime/v1',
                'surpac_executable':str(native)}),encoding='utf8')
            self.assertEqual(surpac_executable(root),native)
            self.assertEqual(scientific_python(root),Path(sys.executable))

    def test_malformed_and_arbitrary_executable_bindings_refuse(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)
            for body in ({'schema':'surpac-runtime/v1','surpac_executable':'surpac2.exe'},
                         {'schema':'surpac-runtime/v1','surpac_executable':str(root/'other.exe')},
                         {'schema':'surpac-runtime/v1','scientific_python':''},
                         {'schema':'surpac-runtime/v1','unknown':1}):
                (root/'runtime.local.json').write_text(json.dumps(body),encoding='utf8')
                with self.subTest(body=body),self.assertRaises(ValueError):
                    settings(root);surpac_executable(root)


if __name__=='__main__':
    unittest.main()
