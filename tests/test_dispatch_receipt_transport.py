"""Large native receipts stay in the owned UTF-8 file, not duplicated in RCTL."""
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
from surpac_bridge.session_commands import dispatcher_invoker


class ReceiptTransport(unittest.TestCase):
    def test_large_geometry_uses_a_fixed_diagnostic_ack(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            receipt = root / 'runs/surpac-session/test/read.json'
            receipt.parent.mkdir(parents=True)
            value = {'status': 'OK', 'geometry': [{'D1': '原样保留' * 10000}]}
            class Client:
                def request(self, script):
                    self.script = script
                    self.assertion = script.splitlines()[-1]
                    receipt.write_text(json.dumps(value, ensure_ascii=False), encoding='utf8')
                    return 'TCLRESULTBEGIN\nSURPAC_RECEIPT_WRITTEN\nTCLRESULTEND\n'
            client = Client()
            actual = dispatcher_invoker(client, root)('inspect_string', {'layer': 'gold'}, receipt)
            self.assertEqual(actual, value)
            self.assertEqual(client.assertion, 'set ::sc_dispatch_ack {SURPAC_RECEIPT_WRITTEN}')
            self.assertIn('source ', client.script)

    def test_missing_receipt_remains_a_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            class Client:
                def request(self, script):
                    return 'SURPAC_RECEIPT_WRITTEN'
            with self.assertRaisesRegex(RuntimeError, 'no receipt'):
                dispatcher_invoker(Client(), root)('state', {}, root / 'runs/surpac-session/no.json')
