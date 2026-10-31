"""Report observed normalization without claiming exact input or losing readback."""
import sys
from pathlib import Path
from types import SimpleNamespace
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'src'))
from surpac_bridge.java_controls import JabClient

class TextNormalization(unittest.TestCase):
    def client(self,after,ack=True):
        client=object.__new__(JabClient)
        client.vm=SimpleNamespace(value=1)
        client.info=lambda context:SimpleNamespace(name='Constraint combination',role_en_US='text',
            states_en_US='enabled,visible,showing,editable,focused',accessibleText=True)
        values=iter(['',after])
        client.text=lambda context:next(values)
        client.jab=SimpleNamespace(setTextContents=lambda *args:ack,releaseJavaObject=lambda *args:None)
        return client
    def test_actual_lowercase_conversion_is_explicit_reviewable_data(self):
        result=self.client('(a and b) or c').act(1,dict(path=[],name='Constraint combination',role='text'),
            'set_text','(a AND b) OR c')
        self.assertTrue(result['api_returned'])
        self.assertFalse(result['text_readback_exact'])
        self.assertEqual(result['after'],'(a and b) or c')
        self.assertEqual(result['requested_text'],'(a AND b) OR c')
    def test_exact_input_remains_exact(self):
        result=self.client('public_file').act(1,dict(path=[],name='Constraint combination',role='text'),
            'set_text','public_file')
        self.assertTrue(result['text_readback_exact'])
    def test_no_api_ack_remains_uncertain(self):
        with self.assertRaises(ValueError):
            self.client('unexpected',ack=False).act(1,dict(path=[],name='Constraint combination',role='text'),
                'set_text','requested')

    def test_unfocused_field_gets_component_focus_before_text_change(self):
        client=self.client('result')
        calls=[]
        focused=[False]
        client.info=lambda context:SimpleNamespace(name='Constraint combination',role_en_US='text',
            states_en_US='enabled,visible,showing,editable,focusable'+(',focused' if focused[0] else ''),accessibleText=True)
        def focus(*args):
            calls.append('focus');focused[0]=True;return True
        def write(*args):
            self.assertTrue(focused[0]);calls.append('text');return True
        client.jab.requestFocus=focus
        client.jab.setTextContents=write
        result=client.act(1,dict(path=[],name='Constraint combination',role='text'),'set_text','result')
        self.assertEqual(calls,['focus','text'])
        self.assertTrue(result['private_component_focus_acquired'])
        self.assertFalse(result['foreground_forced'])

    def test_failed_component_focus_refuses_before_text_write(self):
        client=self.client('unused')
        client.info=lambda context:SimpleNamespace(name='Constraint combination',role_en_US='text',
            states_en_US='enabled,visible,showing,editable,focusable',accessibleText=True)
        client.jab.requestFocus=lambda *args:False
        client.jab.setTextContents=lambda *args:self.fail('Must not write before focus confirmation')
        with self.assertRaisesRegex(ValueError,'component focus'):
            client.act(1,dict(path=[],name='Constraint combination',role='text'),'set_text','requested')
