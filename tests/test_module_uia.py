"""Module UIA uses the existing transaction lease and exact native identities."""
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT/'src'), str(ROOT/'tools')]
from surpac_bridge import java_controls
from surpac_bridge.module_uia import ModuleControlService, select_window, execute


WINDOW = dict(hwnd=100, pid=20, process_start_time='110', title='Dynamic Shells',
              class_name='HwndWrapper[vendor]', visible=True, enabled=True)


class ModuleWindowTests(unittest.TestCase):
    def test_multiple_modules_require_selection_and_standard_modal_takes_priority(self):
        other = dict(WINDOW, hwnd=101)
        self.assertIsNone(select_window([WINDOW, other])[0])
        modal = dict(WINDOW, hwnd=102, class_name='#32770')
        self.assertEqual(select_window([WINDOW, modal])[0]['hwnd'], 102)
        with self.assertRaisesRegex(ValueError, 'current verified'):
            select_window([WINDOW], 999)
        self.assertIsNone(select_window([dict(WINDOW, visible=False)])[0])

    def test_changed_process_generation_rejects_before_helper_or_file_write(self):
        class Backend:
            def get_desktop_windows(self):
                return [WINDOW]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            request = dict(session_id='test', action='invoke', window_id=100,
                           target={'module_start_time': '109', 'runtime_id': [42, 100]})
            with patch.object(java_controls, 'owned_binding', return_value=(
                {'cwd': str(root), 'identity': {}}, {'execution_desktop': 'SurpacNative_test'})):
                with self.assertRaisesRegex(ValueError, 'generation'):
                    execute(root, request, Backend())
            self.assertFalse((root/'runs/module-uia').exists())


class ModuleTransactions(unittest.TestCase):
    def test_directed_actions_require_advertised_names_and_consume_observation(self):
        with tempfile.TemporaryDirectory() as tmp:
            root, sid = Path(tmp), 'module-directed'
            work = root/'runs/work'
            work.mkdir(parents=True)
            binding = root/'runs/surpac-session'/sid
            binding.mkdir(parents=True)
            identity = dict(pid=10, start_time=100, executable='C:/Surpac/surpac2.exe')
            (binding/'binding.json').write_text(json.dumps(dict(session_id=sid,cwd=str(work),identity=identity)))
            (work/'owned_launch.json').write_text(json.dumps(dict(owned=True,pid=10,execution_desktop='SurpacNative_test')))
            sent = []
            def semantic(request):
                if request['action'] == 'windows':
                    return dict(windows=[dict(window_id=100, **{'class': 'HwndWrapper[vendor]'})])
                if request['action'] == 'observe':
                    return dict(window_id=100, layout_digest='b'*64, nodes=[
                        dict(path=[1],name='Save',role='push button',action=True,
                             action_names=['activate','respond'],runtime_id=[42,100,1],module_start_time='110')])
                sent.append(request)
                return dict(api_returned=True, delivery_only=True, physical_input_sent=False)
            service = ModuleControlService(root, runner=semantic)
            service.begin(sid)
            with patch.object(java_controls, '_process_identity', return_value=(10,100,identity['executable'])):
                for action in ('activate', 'respond'):
                    obs = service.observe(sid, window_id=100)
                    args = dict(session_id=sid,observation_id=obs['observation_id'],node_id=obs['nodes'][0]['node_id'],
                                command_id=action,operation='invoke',action_name=action)
                    result = service.act(**args)
                    self.assertEqual(result['state'], 'SUCCEEDED')
                    self.assertTrue(result['receipt']['delivery_only'])
                    self.assertEqual(service.act(**args), result)
                    with self.assertRaisesRegex(ValueError, 'consumed'):
                        service.act(**dict(args, command_id=action+'-again'))
                obs = service.observe(sid,window_id=100)
                with self.assertRaisesRegex(ValueError, 'advertised'):
                    service.act(sid,obs['observation_id'],obs['nodes'][0]['node_id'],'not-advertised','invoke',action_name='click')
            self.assertEqual([r['action_name'] for r in sent], ['activate','respond'])

    def test_exact_identity_is_carried_and_unknown_action_is_never_repeated(self):
        with tempfile.TemporaryDirectory() as tmp:
            root, sid = Path(tmp), 'module-test'
            work = root/'runs/work'
            work.mkdir(parents=True)
            binding = root/'runs/surpac-session'/sid
            binding.mkdir(parents=True)
            identity = dict(pid=10, start_time=100, executable='C:/Surpac/surpac2.exe')
            (binding/'binding.json').write_text(json.dumps(dict(session_id=sid,cwd=str(work),identity=identity)))
            (work/'owned_launch.json').write_text(json.dumps(dict(owned=True,pid=10,execution_desktop='SurpacNative_test')))
            actions = []
            def semantic(request):
                if request['action'] == 'windows':
                    return {'windows': [{'window_id':100,'class':'HwndWrapper[vendor]'}]}
                if request['action'] == 'observe':
                    return dict(window_id=100,windows=[],layout_digest='a'*64,truncated=False,nodes=[
                        dict(path=[1],name='Estimate',role='push button',action=True,action_names=['click'],
                             runtime_id=[42,100,1],module_start_time='110')])
                actions.append(request)
                raise TimeoutError('native command may have opened a modal')
            service = ModuleControlService(root, runner=semantic)
            service.begin(sid)
            with patch.object(java_controls, '_process_identity', return_value=(10,100,identity['executable'])):
                obs = service.observe(sid,window_id=100)
                args = dict(session_id=sid,observation_id=obs['observation_id'],node_id=obs['nodes'][0]['node_id'],
                            command_id='estimate-once',operation='invoke',action_name='click')
                result = service.act(**args)
                self.assertEqual(result['state'], 'UNKNOWN')
                self.assertEqual(actions[0]['target']['runtime_id'], [42,100,1])
                self.assertEqual(actions[0]['target']['module_start_time'], '110')
                self.assertEqual(service.act(**args), result)
                self.assertEqual(len(actions), 1)
                args['command_id'] = 'must-not-repeat'
                with self.assertRaisesRegex(ValueError, 'consumed'):
                    service.act(**args)

    def test_module_route_has_no_physical_input_or_arbitrary_action_fallback(self):
        service = object.__new__(ModuleControlService)
        with self.assertRaisesRegex(ValueError, 'no physical-input'):
            service._call('test', 'select')


if __name__ == '__main__':
    unittest.main()
