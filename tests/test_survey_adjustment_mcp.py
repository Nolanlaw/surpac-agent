"""A finalized command receipt must not fingerprint its mutable ledger itself."""
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(ROOT/'src'),str(ROOT/'tools'),str(ROOT/'tests')]
from survey_adjustment_mcp import SurveyAdjustmentInput, prepare
from test_survey_adjustment import network


class SurveyMcpTests(unittest.TestCase):
    def test_only_solver_outputs_are_fingerprinted_and_changed_output_refuses_reuse(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            directory=root/'runs/surpac-session/sp-survey/adjust-one'
            directory.mkdir(parents=True)
            receipt=directory/'command.json'
            class Manager:
                saved=None
                def _command(self,command,intent,work):
                    if self.saved is None:
                        receipt.write_text('{"state":"RUNNING"}',encoding='utf8')
                        self.saved=dict(state='SUCCEEDED',**work(directory))
                        receipt.write_text(json.dumps(self.saved),encoding='utf8')
                    return self.saved
            manager=Manager()
            class Sessions:
                def get(self,sid):return manager
            def compute(path,net,exe):
                (path/'adjustment.json').write_text('{"method":"TEST"}',encoding='utf8')
                (path/'points_001.str').write_text('test',encoding='ascii')
                return dict(stations=[])
            params=SurveyAdjustmentInput(session_id='sp-survey',command_id='adjust-one',
                gama_executable='not-executed-in-unit-test',network=network())
            with patch('survey_adjustment_mcp.adjust',side_effect=compute) as solver:
                a=prepare(params,root,Sessions())
                b=prepare(params,root,Sessions())
                self.assertEqual(set(a['artifacts']),{'adjustment.json','points_001.str'})
                self.assertEqual(a,b)
                self.assertEqual(solver.call_count,1)
                (directory/'points_001.str').write_text('changed',encoding='ascii')
                with self.assertRaisesRegex(ValueError,'changed'):
                    prepare(params,root,Sessions())


if __name__=='__main__':unittest.main()
