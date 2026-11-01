"""Official help IDs connect unregistered named forms without fuzzy guesses."""
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/'src'))
from surpac_bridge.native_form_links import form_help_id, help_form_links
from surpac_bridge.native_functions import declared_forms


class FormHelpLinkTests(unittest.TestCase):
    def test_only_literal_root_help_id_is_used(self):
        self.assertEqual(form_help_id('GuidoForm swath { -help_id 12\nGuidoField a {-help_id 99}\n}'), '12')
        for text in ('set x {GuidoForm fake {-help_id 12}}',
                     'GuidoForm swath {GuidoField a {-help_id 12}}',
                     'GuidoForm swath {-help_id $runtime}',
                     'GuidoForm swath {-help_id 12\n-help_id 13}'): 
            self.assertIsNone(form_help_id(text))

    def fixture(self, temporary, text):
        root=Path(temporary);forms=root/'forms';help_root=root/'help'
        forms.mkdir();(help_root/'Data').mkdir(parents=True);(help_root/'Content/Surpac').mkdir(parents=True)
        (forms/'swath.tcl').write_text('GuidoForm swath {-help_id 12\nGuidoField interval {-format double}}')
        (help_root/'Data/Alias.xml').write_text('<CatapultAliasFile><Map ResolvedId="12" Link="Surpac/tool.htm"/></CatapultAliasFile>')
        page=help_root/'Content/Surpac/tool.htm';page.write_text('<html><pre>'+text+'</pre></html>')
        return forms,help_root,page

    def test_named_form_is_bound_to_exact_documented_command_and_source_hashes(self):
        with tempfile.TemporaryDirectory() as temporary:
            forms,help_root,page=self.fixture(temporary,'In the Function Chooser, type BM SWATH (BMSW), and press ENTER.')
            links,proofs=help_form_links(forms,help_root,{'BM SWATH':{}},lambda raw:raw.decode())
            self.assertEqual(links,{'swath':['BM SWATH']})
            self.assertEqual(proofs[0]['document_id'],'Content/Surpac/tool.htm')
            self.assertEqual(proofs[0]['help_id'],'12')
            functions={'BM SWATH':{}}
            definitions,_=declared_forms(functions,forms,links)
            self.assertEqual(functions['BM SWATH'],{'swath':['interval']})
            self.assertEqual(definitions['swath']['association'],'OFFICIAL_HELP_ID_COMMAND_LINK')
            old=proofs[0]['document_sha256'];page.write_text(page.read_text()+'<!-- changed -->')
            self.assertNotEqual(help_form_links(forms,help_root,functions,lambda raw:raw.decode())[1][0]['document_sha256'],old)

    def test_prose_unknown_commands_and_alias_path_escapes_do_not_bind(self):
        with tempfile.TemporaryDirectory() as temporary:
            forms,help_root,page=self.fixture(temporary,'Do not use Function Name: BM SWATH')
            self.assertEqual(help_form_links(forms,help_root,{'BM SWATH':{}},lambda raw:raw.decode()),({},[]))
            page.write_text('<p>Function Name: OTHER COMMAND</p>')
            self.assertEqual(help_form_links(forms,help_root,{'BM SWATH':{}},lambda raw:raw.decode()),({},[]))
            (help_root/'Data/Alias.xml').write_text('<CatapultAliasFile><Map ResolvedId="12" Link="../../private.htm"/></CatapultAliasFile>')
            self.assertEqual(help_form_links(forms,help_root,{'BM SWATH':{}},lambda raw:raw.decode()),({},[]))

    def test_explicit_chooser_command_list_binds_shared_form(self):
        text = ('In the Function Chooser, type one of the following function names, and press ENTER.\n'
                'STR MATHS\nGRAPHICS LAYER MATHS\nGRAPHICS PT MATHS\n'
                'The GRAPHICS functions work on the active layer.\nUNRELATED COMMAND')
        with tempfile.TemporaryDirectory() as temporary:
            forms, help_root, page = self.fixture(temporary, text)
            # The installed help uses separate HTML blocks for the chooser
            # clause and its command list, rather than a single prose block.
            page.write_text('<html>' + ''.join('<p>' + line + '</p>' for line in text.splitlines()) + '</html>')
            functions = {name: {} for name in ('STR MATHS', 'GRAPHICS LAYER MATHS',
                                              'GRAPHICS PT MATHS', 'UNRELATED COMMAND')}
            links, proofs = help_form_links(forms, help_root, functions, lambda raw: raw.decode())
            self.assertEqual(links, {'swath': ['GRAPHICS LAYER MATHS', 'GRAPHICS PT MATHS', 'STR MATHS']})
            self.assertEqual([proof['line'] for proof in proofs], [2, 3, 4])
            self.assertEqual({proof['evidence_kind'] for proof in proofs}, {'FUNCTION_CHOOSER_LIST'})

    def test_unintroduced_or_negated_command_list_does_not_bind(self):
        for text in ('STR MATHS\nGRAPHICS LAYER MATHS',
                     'Do not use the Function Chooser, type one of the following function names, and press ENTER.\nSTR MATHS',
                     'In the Function Chooser, type one of the following function names, and press ENTER.\n'
                     'Do not run these names.\nSTR MATHS'):
            with self.subTest(text=text), tempfile.TemporaryDirectory() as temporary:
                forms, help_root, page = self.fixture(temporary, text)
                page.write_text('<html>' + ''.join('<p>' + line + '</p>' for line in text.splitlines()) + '</html>')
                self.assertEqual(help_form_links(forms, help_root, {'STR MATHS': {}}, lambda raw: raw.decode()), ({}, []))


if __name__=='__main__':
    unittest.main()
