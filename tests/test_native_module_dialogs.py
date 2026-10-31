"""Only exact vendor children of the live owned Surpac may join dialog scope."""
import sys
from pathlib import Path
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'src'))
from surpac_bridge.native_dialogs import trusted_module_children,dialog_digest,DialogBackend,execute

class ModuleOwnership(unittest.TestCase):
    def test_exact_direct_child_and_generation_are_required(self):
        root=dict(pid=10,start_time='100',executable='E:/Surpac/x64/bin/surpac2.exe')
        records=[(20,10),(21,99),(22,10),(23,10),(24,10),(25,20)]
        identities={20:(20,'110','E:/Surpac/x64/bin/ServiceController/ServiceController.exe'),
            21:(21,'111','E:/Surpac/x64/bin/ServiceController/ServiceController.exe'),
            22:(22,'112','E:/Other/ServiceController.exe'),
            23:(23,'99','E:/Surpac/x64/bin/ServiceController/ServiceController.exe'),
            24:None,25:(25,'120','E:/Surpac/x64/bin/ServiceController/ServiceController.exe')}
        self.assertEqual(trusted_module_children(root,records=records,probe=identities.get),
                         {20:identities[20]})

    def test_dialog_generation_participates_in_layout_identity(self):
        dialog=dict(hwnd=100,title='',class_name='#32770',pid=20,process_start_time='110')
        self.assertNotEqual(dialog_digest(dialog,[]),dialog_digest(dict(dialog,process_start_time='111'),[]))

    def test_generic_backend_retains_exact_root_filter(self):
        class ForeignBackend(DialogBackend):
            def get_desktop_windows(self):
                return [dict(hwnd=1,pid=20,title='foreign',class_name='#32770',visible=True,enabled=True)]
        result=execute(Path('.'),dict(session_id='copy',action='observe'),backend=ForeignBackend(pid=10))
        self.assertEqual(result['dialogs_count'],0)

    def test_explicit_verified_child_backend_is_observable(self):
        class ChildBackend(DialogBackend):
            def owns_pid(self,pid):
                return pid in (10,20)
            def get_desktop_windows(self):
                return [dict(hwnd=1,pid=20,title='module error',class_name='#32770',visible=True,enabled=True)]
            def get_child_controls(self,hwnd,limit=50):
                return [dict(hwnd=2,control_id=1,class_name='Button',type='button',text='OK',enabled=True,visible=True,style=0)]
        result=execute(Path('.'),dict(session_id='copy',action='observe'),backend=ChildBackend(pid=10))
        self.assertEqual(result['dialog']['pid'],20)
        self.assertEqual(result['buttons'][0]['control_id'],1)
