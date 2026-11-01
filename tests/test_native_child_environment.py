"""MCP-minimal environment compatibility without editing the parent process."""
import os
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
from surpac_bridge.native_process import windows_child_environment


class ChildEnvironmentTests(unittest.TestCase):
    def test_minimal_stdio_environment_gains_actual_windows_font_directory(self):
        source = {'SYSTEMROOT': r'D:\Windows', 'PATH': 'selected', 'JAVA_TOOL_OPTIONS': 'own-child'}
        before = dict(source)
        result = windows_child_environment(source, r'D:\Windows')
        self.assertEqual(result['windir'], r'D:\Windows')
        self.assertEqual(result['SystemRoot'], r'D:\Windows')
        self.assertEqual(source, before)
        self.assertEqual(result['JAVA_TOOL_OPTIONS'], 'own-child')
        self.assertNotIn('SYSTEMROOT', result)

    def test_case_aliases_and_invalid_uris_are_replaced_only_in_child_copy(self):
        source = {'WiNdIr': 'not-a-uri', 'SystemRoot': 'relative', 'other': 'retained'}
        result = windows_child_environment(source, r'C:\WINDOWS')
        self.assertEqual([k for k in result if k.casefold() == 'windir'], ['windir'])
        self.assertEqual(result['windir'], r'C:\WINDOWS')
        self.assertEqual(source['WiNdIr'], 'not-a-uri')
        self.assertEqual(result['other'], 'retained')

    def test_parent_environment_is_unchanged_and_bad_os_paths_refuse(self):
        before = dict(os.environ)
        self.assertIn('windir', windows_child_environment(None, r'C:\Windows'))
        self.assertEqual(dict(os.environ), before)
        for path in ('relative', r'\Windows', 'C:\\Windows\0bad'):
            with self.subTest(path=path), self.assertRaises(ValueError):
                windows_child_environment({}, path)


if __name__ == '__main__':
    unittest.main()
