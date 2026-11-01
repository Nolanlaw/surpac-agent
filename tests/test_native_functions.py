"""Real catalogue/serializer/coordination; only the owned native process is doubled."""
import asyncio
from dataclasses import asdict
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import tkinter
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "tools")]
from surpac_bridge.native_functions import NativeFunctionService, body_for, parse_catalogue, pending_function
from surpac_bridge.session import SessionIdentity
from surpac_bridge.help_library import HelpLibrary
from native_functions_mcp import FunctionOpenInput, register
from surpac_bridge.native_parameters import render_body
from mcp.server.fastmcp import FastMCP
from mcp.server.fastmcp.exceptions import ToolError

METADATA = '''"_FUNCTION.CREATE DTM._FORM.frm00126.0._FIELD.location" LAST_VALUE
"_FUNCTION.CREATE DTM._FORM.frm00126.0._FIELD.check_distance" LAST_VALUE
"_FUNCTION.CREATE DTM._FORM.frm00126.0._FIELD.table.0.name" LAST_VALUE
"_FUNCTION.CREATE DTM._FORM.frm00200.0._FIELD.enabled" CONSTANT "Y"
"_FUNCTION.MACRO PLAYBACK._FORM.frm00100.0._FIELD.file_name" LAST_VALUE
'''


class WireCheckboxTests(unittest.TestCase):
    def test_json_boolean_reaches_declared_checkbox_without_numeric_coercion(self):
        request = FunctionOpenInput.model_validate({
            "session_id": "sp-checkbox", "command_id": "checkbox-wire",
            "function_name": "CREATE DTM", "catalog_sha256": "0" * 64,
            "forms": {"frm00126": {"enabled": False}}, "mode": "apply"})
        values = request.forms["frm00126"]
        self.assertIs(values["enabled"], False)
        body = render_body({"frm00126": ["enabled"]}, {"frm00126": values},
            parameter_specs={"forms": {"frm00126": {"enabled": {
                "kind": "scalar", "metadata": {"kind": "checkbox",
                    "selected_value": "Yes", "unselected_value": "No"}}}}}, mode="apply")
        self.assertIn('enabled="No"', body)

    def test_wire_boolean_is_rejected_for_an_ordinary_literal_field(self):
        request = FunctionOpenInput.model_validate({
            "session_id": "sp-checkbox", "command_id": "checkbox-wrong-field",
            "function_name": "CREATE DTM", "catalog_sha256": "0" * 64,
            "forms": {"frm00126": {"location": False}}, "mode": "apply"})
        with self.assertRaises(ValueError):
            render_body({"frm00126": ["location"]}, request.forms, mode="apply")


class FunctionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(dir=ROOT / ".tmp_test")
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.cwd = self.root / "runs/copy"
        self.cwd.mkdir(parents=True)
        self.catalogue = self.root / "sysdefaults.ssi"
        self.catalogue.write_text(METADATA, encoding="utf8")
        self.identity = asdict(SessionIdentity("native-owned", 123, 456, str(self.root / "surpac2.exe"), "2020", 5000))
        self.binding = dict(session_id="sp-owner", identity=self.identity, cwd=str(self.cwd))
        self.release = threading.Event()
        self.entered = threading.Event()
        self.calls = []
        self.failure = None
        owner = self

        class Controls:
            lock = threading.RLock()
            def _directory(self, sid):
                path = owner.root / "runs/java-controls" / sid
                path.mkdir(parents=True, exist_ok=True)
                return path
            def _serial(self, sid):
                return self.lock
            def begin(self, sid):
                owner.calls.append(("begin", sid))

        class Client:
            def request(self, script):
                owner.calls.append(("native", script))
                owner.entered.set()
                if owner.failure:
                    raise owner.failure
                owner.release.wait(2)
                return "TCLRESULTBEGIN\n0TCLRESULTEND\n"

        self.controls = Controls()
        self.service = NativeFunctionService(self.root, self.controls, self.catalogue, lambda identity: Client())
        self.sha = hashlib.sha256(self.catalogue.read_bytes()).hexdigest()
        self.addCleanup(self.release.set)
        self.addCleanup(lambda: [t.join(3) for t in self.service._threads.values()])
        self.owned = patch("surpac_bridge.native_functions.owned_binding", return_value=(self.binding, {"java_accessibility_enabled": True}))
        self.owned.start()
        self.addCleanup(self.owned.stop)
        self.process = patch("surpac_bridge.native_functions._process_identity", return_value=(123, 456, self.identity["executable"]))
        self.process.start()
        self.addCleanup(self.process.stop)

    def open(self, command="form-one", **kwargs):
        return self.service.open("sp-owner", command, "CREATE DTM", self.sha, **kwargs)

    def complete(self, command="form-one", code=0, result="0", function_name="CREATE DTM"):
        path = self.root / "runs/java-controls/sp-owner/functions" / command
        (path / "native-result.json").write_text(json.dumps(dict(session_id="sp-owner", command_id=command,
            function_name=function_name, catalog_sha256=self.sha, catch_code=code, result_utf8_hex=result.encode().hex())), encoding="utf8")

    def parameter_source(self):
        help_root = self.root / "official-help"
        help_root.mkdir(exist_ok=True)
        page = help_root / "function.htm"
        page.write_text('<html><title>Function</title><pre>SclFunction "CREATE DTM" { '
                        'points=table {x y z} {{"1" "2" "3"}} }</pre></html>', encoding="utf8")
        library = HelpLibrary(self.root, help_root, version="Surpac 2020")
        library.build_index()
        self.service.help_library = library
        return {"document_id": "function.htm", "source_sha256": hashlib.sha256(page.read_bytes()).hexdigest()}

    def _enable_database_catalogue(self):
        db_metadata = METADATA + '''"_FUNCTION.DHL DATABASE DEFINITION._FORM.frm10010.0._FIELD.dbname" LAST_VALUE
"_FUNCTION.DHL DATABASE DEFINITION._FORM.frm10020.0._FIELD.dbtyp" LAST_VALUE
"_FUNCTION.DHL DATABASE DEFINITION._FORM.frm10020.0._FIELD.xyzcal" LAST_VALUE
"_FUNCTION.DHL DATABASE DEFINITION._FORM.frm10020.0._FIELD.dsn" LAST_VALUE
"_FUNCTION.DHL DATABASE DEFINITION._FORM.frm10021.0._FIELD.scroll_1.0.table_name" LAST_VALUE
"_FUNCTION.GEOLOGY DATABASE DISCONNECT._FORM.frm99999.0._FIELD.dummy" LAST_VALUE
'''
        self.catalogue.write_text(db_metadata, encoding="utf8")
        self.sha = hashlib.sha256(self.catalogue.read_bytes()).hexdigest()

    def test_common_graphics_resolves_under_lease_and_submits_finite_native_group(self):
        def reader(sid, layer, path, identity):
            self.assertIn(("begin", "sp-owner"), self.calls)
            self.calls.append(("resolved", layer))
            return dict(layer=layer, digest="a" * 64,
                geometry=[dict(string_id=1, segment_index=0, point_index=0, x=2, y=3, z=4)])
        self.service.graphics_reader = reader
        arguments = dict(parameters={"select_point": dict(columns=["layer", "digest", "string_id", "segment_index", "point_index"],
            rows=[["work", "a" * 64, 1, 0, 0]])})
        result = self.open(**arguments)
        self.assertEqual(result["graphics_inputs"], ["select_point"])
        self.assertEqual(result["resolved_graphics_targets"][0]["xyz"], [2, 3, 4])
        script = (self.root / "runs/java-controls/sp-owner/functions/form-one/function.tcl").read_text(encoding="ascii")
        self.assertIn('TOOL MODE TRADITIONAL', script)
        body_start = script.index("set body ")
        body_end = script.index("\nset code ", body_start)
        self.assertIn('73656c6563745f706f696e74', script[body_start:body_end])  # encoded select_point
        self.assertTrue(result["native_submitted"])
        self.assertTrue(self.entered.wait(1))

    def test_stale_graphics_reference_has_durable_rejection_and_never_submits(self):
        self.service.graphics_reader = lambda *args: dict(layer="work", digest="b" * 64, geometry=[])
        arguments = dict(parameters={"select_point": dict(columns=["layer", "digest", "string_id", "segment_index", "point_index"],
            rows=[["work", "a" * 64, 1, 0, 0]])})
        result = self.open(**arguments)
        self.assertEqual(result["state"], "REJECTED_BEFORE_NATIVE")
        self.assertFalse(result["native_submitted"])
        self.assertFalse(self.entered.is_set())
        self.assertEqual(self.open(**arguments), result)
        self.assertEqual(self.service.get("sp-owner", "form-one"), result)
        self.assertFalse(pending_function(self.root, "sp-owner"))

    def test_pinned_table_and_repeated_forms_reach_one_native_request(self):
        source = self.parameter_source()
        described = self.service.catalog("CREATE DTM", parameter_source=source)["matches"][0]
        self.assertEqual(described["parameter_schema"]["parameters"], {"points": {"columns": ["x", "y", "z"]}})
        self.assertEqual(described["parameter_source"], source)
        forms = {"frm00126": [{"location": "one", "check_distance": 0.005}, {"location": "two"}],
                 "frm00200": {"enabled": "Y"}}
        data = {"points": {"columns": ["x", "y", "z"], "rows": [[1, 2, 3], [4, 5, 6]]}}
        opened = self.open(forms=forms, parameters=data, parameter_source=source, mode="apply")
        self.assertTrue(self.entered.wait(2))
        same = self.open(forms=forms, parameters=data, parameter_source=source, mode="apply")
        self.assertEqual(opened["intent"], same["intent"])
        self.assertEqual(len([call for call in self.calls if call[0] == "native"]), 1)
        with self.assertRaisesRegex(ValueError, "another intent"):
            self.open(forms=forms, parameters=data, parameter_source=source, mode="interactive")
        self.assertEqual(opened["parameter_evidence"]["source_sha256"], source["source_sha256"])
        self.complete()
        self.release.set()

    def test_official_command_missing_from_defaults_is_discovered_and_submitted_once(self):
        help_root = self.root / 'official-help'
        help_root.mkdir()
        page = help_root / 'designer.htm'
        page.write_text('<html><title>Designer</title><p>In the Function Chooser , type '
                        'PRIMITIVE GEOMETRY DESIGNER OPEN and press ENTER, and then click.</p></html>', encoding='utf8')
        self.service.help_library = HelpLibrary(self.root, help_root, version='Surpac 2020')
        self.service.help_library.build_index()
        source = dict(document_id='designer.htm', source_sha256=hashlib.sha256(page.read_bytes()).hexdigest())
        name = 'PRIMITIVE GEOMETRY DESIGNER OPEN'
        self.assertEqual(self.service.catalog(name)['total_matches'], 0)
        described = self.service.catalog(name, command_source=source)['matches'][0]
        self.assertEqual(described['function_name'], name)
        self.assertEqual(described['command_evidence']['source_sha256'], source['source_sha256'])
        with self.assertRaisesRegex(ValueError, 'eligible'):
            self.service.open('sp-owner', 'no-source', name, self.sha)
        opened = self.service.open('sp-owner', 'documented', name, self.sha, command_source=source)
        self.assertTrue(self.entered.wait(2))
        self.assertEqual(opened['intent']['command_source'], source)
        same = self.service.open('sp-owner', 'documented', name, self.sha, command_source=source)
        self.assertEqual(same['intent'], opened['intent'])
        self.assertEqual(len([c for c in self.calls if c[0] == 'native']), 1)
        self.release.set()

    def test_literal_lowercase_menu_command_and_named_form_are_discovered(self):
        self.install_ui_resource('''GuidoMenuItem bench {
 -label "Multi bench design"
 -command server "multi bench design"
}
GuidoMenuItem script { -command server "unsafe.tcl" }
''')
        form = self.root / "share/resource/forms/MultiBenchDesign.tcl"
        form.parent.mkdir(parents=True, exist_ok=True)
        form.write_text('''GuidoForm MultiBenchDesign {
 -label "Multi bench design"
 GuidoField bench_height { -format double -low_bound 0.1 }
 GuidoTable benchlist {
  GuidoField slope_angle { -format double -low_bound 0.1 -high_bound 89.9 }
 }
}''', encoding="utf8")
        result = self.service.catalog("MULTI BENCH DESIGN")
        self.assertEqual(result["total_matches"], 1)
        item = result["matches"][0]
        self.assertIn("MultiBenchDesign", item["forms"])
        definition = item["form_definitions"]["MultiBenchDesign"]
        self.assertEqual(definition["association"], "EXACT_NORMALISED_FILENAME_CANDIDATE")
        self.assertEqual(definition["source"]["sha256"], hashlib.sha256(form.read_bytes()).hexdigest())
        body = body_for("MULTI BENCH DESIGN", {"MultiBenchDesign": {"bench_height": 10,
            "benchlist": {"columns": ["slope_angle"], "rows": [[45]]}}},
            {"MULTI BENCH DESIGN": item["forms"]}, parameter_specs=item["parameter_schema"], mode="apply")
        self.assertIn("MultiBenchDesign=", body)
        self.assertIn('benchlist=table {slope_angle}', body)
        self.assertEqual(self.service.catalog("UNSAFE.TCL")["total_matches"], 0)

    def test_exact_canonical_command_precedes_a_different_commands_matching_label(self):
        self.install_ui_resource('''GuidoButton cloud {
 -label "CREATE DTM"
 -command server "CLOUD EDIT"
}''')
        first = self.service.catalog("CREATE DTM", limit=1)
        self.assertEqual(first["total_matches"], 2)
        self.assertEqual(first["matches"][0]["function_name"], "CREATE DTM")
        second = self.service.catalog("CREATE DTM", limit=1, offset=1,
            expected_catalog_sha256=first["catalog_sha256"])
        self.assertEqual(second["matches"][0]["function_name"], "CLOUD EDIT")

    def test_official_command_proof_does_not_enable_blocked_route_or_drift(self):
        help_root = self.root / 'official-help'
        help_root.mkdir()
        page = help_root / 'command.htm'
        page.write_text('<html><p>Function Name: MACRO PLAYBACK</p></html>', encoding='utf8')
        self.service.help_library = HelpLibrary(self.root, help_root, version='Surpac 2020')
        self.service.help_library.build_index()
        source = dict(document_id='command.htm', source_sha256=hashlib.sha256(page.read_bytes()).hexdigest())
        with self.assertRaisesRegex(ValueError, 'eligible'):
            self.service.catalog('MACRO PLAYBACK', command_source=source)
        with self.assertRaisesRegex(ValueError, 'eligible'):
            self.service.open('sp-owner', 'blocked-official', 'MACRO PLAYBACK', self.sha, command_source=source)
        page.write_text('<html><p>Function Name: NEW GEOMETRY TOOL</p></html>', encoding='utf8')
        with self.assertRaisesRegex(ValueError, 'changed|drift'):
            self.service.catalog('NEW GEOMETRY TOOL', command_source=source)
        self.assertEqual(self.calls, [])

    def test_repeated_form_file_escape_is_rejected_before_native_submission(self):
        with self.assertRaisesRegex(ValueError, "owned work-copy"):
            self.open(forms={"frm00126": [{"location": "safe"}, {"location": "../original"}]}, mode="apply")
        self.assertEqual(self.calls, [])

    def test_new_tables_without_official_source_are_rejected_before_native_submission(self):
        with self.assertRaises(ValueError):
            self.open(parameters={"points": {"columns": ["x", "y", "z"], "rows": [[1, 2, 3]]}}, mode="apply")
        self.assertEqual(self.calls, [])

    def test_catalogue_is_incomplete_metadata_and_system_routes_are_marked(self):
        result = self.service.catalog("DTM")
        self.assertEqual(result["functions_discovered"], 2)
        self.assertTrue(result["metadata_is_not_full_schema"])
        self.assertEqual(result["catalog_sha256"], self.sha)
        self.assertFalse(self.service.catalog("MACRO")["matches"][0]["open_supported"])

    def test_installed_command_aliases_discover_functions_without_saved_form_fields(self):
        (self.root / "commands.mst").write_text('"ZA" "ZOOM ALL"\n"ZOOM" "ZOOM ALL"\n"bad" "[exec calc]"\n"script" "USER.TCL"\n', encoding="utf8")
        result = self.service.catalog("ZA")
        self.assertEqual(result["functions_discovered"], 3)
        self.assertEqual(result["matches"][0]["function_name"], "ZOOM ALL")
        self.assertEqual(result["matches"][0]["forms"], {})
        self.assertIn("ZA", result["matches"][0]["aliases"])
        self.assertEqual(result["matches"][0]["invocation"], "NATIVE_DEFAULT_UI")
        self.assertEqual(self.service.catalog("USER.TCL")["total_matches"], 0)
        self.assertEqual(body_for("ZOOM ALL", None, {"ZOOM ALL": {}}),
                         '_action="display"\n_error="display"\n_missing="display"')
        with self.assertRaises(ValueError):
            body_for("ZOOM ALL", {"invented_form": {}}, {"ZOOM ALL": {}})

    def test_alias_source_changes_invalidate_the_discovered_function_identity(self):
        alias = self.root / "commands.mst"
        alias.write_text('"ZA" "ZOOM ALL"\n', encoding="utf8")
        first = self.service.catalog("ZOOM")
        self.assertNotEqual(first["catalog_sha256"], self.sha)
        alias.write_text('"ZA" "ZOOM IN"\n', encoding="utf8")
        with self.assertRaisesRegex(ValueError, "metadata changed"):
            self.service.open("sp-owner", "old-alias", "ZOOM ALL", first["catalog_sha256"])
        self.assertEqual(self.calls, [])

    def test_chinese_aliases_are_searchable_without_renaming_the_native_function(self):
        (self.root / "commandsCN.mst").write_bytes('"全图显示" "ZOOM ALL"\n'.encode("gb18030"))
        result = self.service.catalog("全图显示")
        self.assertEqual(result["matches"][0]["function_name"], "ZOOM ALL")
        self.assertIn("全图显示", result["matches"][0]["aliases"])

    def install_ui_resource(self, text):
        """Use the real installed share layout; no Surpac process is needed to discover it."""
        metadata = self.root / "share/etc/sysdefaults.ssi"
        metadata.parent.mkdir(parents=True, exist_ok=True)
        metadata.write_text(METADATA, encoding="utf8")
        self.service.catalogue_path = metadata
        path = self.root / "share/resource/scripts/toolbars/tools.tcl"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf8")
        return path

    def test_native_toolbar_tip_finds_a_command_absent_from_the_alias_registry(self):
        source = self.install_ui_resource('''GuidoButton normalmode {
-icon "icons/tool_orbit.png"
-command server "TOOL MODE TRADITIONAL"
-tip "Orbit view tool"
}
''')
        result = self.service.catalog("Orbit view")
        self.assertEqual(result["total_matches"], 1)
        item = result["matches"][0]
        self.assertEqual(item["function_name"], "TOOL MODE TRADITIONAL")
        self.assertEqual(item["forms"], {})
        self.assertEqual(item["invocation"], "NATIVE_DEFAULT_UI")
        origin = item["ui_sources"][0]
        self.assertEqual(origin["path"], "toolbars/tools.tcl")
        self.assertEqual(origin["line"], 3)
        self.assertEqual(origin["sha256"], hashlib.sha256(source.read_bytes()).hexdigest())
        self.assertFalse(result["licence_or_module_proof"])

    def test_nested_menu_labels_stay_with_their_own_literal_server_command(self):
        self.install_ui_resource('''set menu_items {
GuidoMenu parent {
-label "Container"
GuidoMenuItem one {
-label "平面图"
-command server "PLAN"
}
GuidoMenuItem two {
-label "剖面图"
-command server "SECTION"
}
}
}
''')
        self.assertEqual(self.service.catalog("平面图")["matches"][0]["function_name"], "PLAN")
        self.assertEqual(self.service.catalog("剖面图")["matches"][0]["function_name"], "SECTION")
        self.assertEqual(self.service.catalog("Container")["total_matches"], 0)

    def test_ui_callbacks_client_commands_and_argument_templates_are_not_invented_as_defaults(self):
        self.install_ui_resource('''# -command server "COMMENT COMMAND"
GuidoButton scripted {
-command {puts {
-command server "CALLBACK TEXT"
}}
}
GuidoButton client {
-command client "VIEWER" "VIEWER SEEK TARGET"
}
GuidoButton substituted {
-command server "TOOL $mode"
}
GuidoButton preset {
-command server "TOOL SELECTION TOGGLE" "{ set='small',context='graphics' }"
}
GuidoButton blocked {
-tip "Leave application"
-command server "EXIT"
}
''')
        for query in ("COMMENT COMMAND", "CALLBACK TEXT", "VIEWER", "TOOL", "preset"):
            with self.subTest(query=query):
                self.assertEqual(self.service.catalog(query)["total_matches"], 0)
        item = self.service.catalog("Leave application")["matches"][0]
        self.assertEqual(item["function_name"], "EXIT")
        self.assertFalse(item["open_supported"])
        with self.assertRaisesRegex(ValueError, "eligible"):
            body_for("EXIT", None, {"EXIT": {}})

    def test_changed_ui_resource_invalidates_the_catalogue_before_native_execution(self):
        path = self.install_ui_resource('''GuidoButton normalmode {
-command server "TOOL MODE TRADITIONAL"
-tip "Orbit view tool"
}
''')
        first = self.service.catalog("Orbit")
        path.write_text(path.read_text(encoding="utf8").replace("Orbit view tool", "Normal viewing"), encoding="utf8")
        with self.assertRaisesRegex(ValueError, "metadata changed"):
            self.service.open("sp-owner", "old-resource", "TOOL MODE TRADITIONAL", first["catalog_sha256"])
        self.assertEqual(self.calls, [])

    def test_continued_comments_and_multiline_property_text_do_not_create_actions(self):
        self.install_ui_resource(r'''GuidoButton commented {
# disabled action \
-command server "CONTINUED COMMENT"
-tip {An explanatory block:
-command server "BRACED TEXT"
}
}
''')
        self.assertEqual(self.service.catalog("CONTINUED COMMENT")["total_matches"], 0)
        self.assertEqual(self.service.catalog("BRACED TEXT")["total_matches"], 0)

    def test_bad_data_is_rejected_before_native_side_effects(self):
        for forms in ({"frm99999": {}}, {"frm00126": {"invented": "value"}}, {"frm00126": {"_action": "apply"}},
                      {"frm00126": {"table.0.name": "value"}}, {"frm00126": {"location": "[exec calc]"}},
                      {"frm00126": {"location": "../original.str"}}, {"frm00126": {"check_distance": float("nan")}},
                      {"frm00126": {"location": "a;exit"}}, {"frm00126": {"location": "a\nexit"}}):
            with self.subTest(forms=forms), self.assertRaises(ValueError):
                self.open(forms=forms)
        self.assertEqual(self.calls, [])
        with self.assertRaisesRegex(ValueError, "eligible"):
            self.service.open("sp-owner", "blocked", "MACRO PLAYBACK", self.sha)
        self.assertEqual(self.calls, [])

    def test_geometric_profiles_are_not_configuration_profiles(self):
        functions = (
            "PROFILE SURVEY", "US PROFILE SURVEY", "STOPE PROFILE",
            "STOPE PROFILE CALC", "TRIANGULATE CENTRE LINE AND PROFILE",
            "CREATE ROAD PROFILE", "CREATE LONGITUDINAL PROFILE", "APPLY LONGITUDINAL PROFILE",
        )
        metadata = METADATA + "".join(
            f'"_FUNCTION.{name}._FORM.frm00497.0._FIELD.scale" LAST_VALUE\n'
            for name in functions
        )
        self.catalogue.write_text(metadata, encoding="utf8")
        for name in functions:
            with self.subTest(function=name):
                entry = self.service.catalog(name)["matches"]
                entry = next(item for item in entry if item["function_name"] == name)
                self.assertTrue(entry["open_supported"])
                body = body_for(name, {"frm00497": {"scale": 1}}, parse_catalogue(metadata))
                self.assertIn("frm00497", body)
        # Matching a geometric word must not open administrative profile routes.
        for name in ("PROFILE", "LOAD PROFILE", "SAVE PROFILE", "STOPE PROFILE EXECUTE", "PROFILE SURVEY SHELL"):
            with self.subTest(function=name), self.assertRaisesRegex(ValueError, "eligible"):
                body_for(name, {}, {name: {}})
        self.assertEqual(self.calls, [])

    def test_catalogue_pages_reach_every_match_without_mixing_source_generations(self):
        first = self.service.catalog("", limit=1)
        second = self.service.catalog("", limit=1, offset=first["next_offset"], expected_catalog_sha256=first["catalog_sha256"])
        self.assertEqual(first["total_matches"], 2)
        self.assertTrue(first["truncated"])
        self.assertEqual(first["matches"][0]["function_name"], "CREATE DTM")
        self.assertEqual(second["matches"][0]["function_name"], "MACRO PLAYBACK")
        self.assertIsNone(second["next_offset"])
        self.assertFalse(second["truncated"])
        with self.assertRaisesRegex(ValueError, "Later catalogue pages require"):
            self.service.catalog(offset=1)
        self.catalogue.write_text(METADATA + '\n"_FUNCTION.ZOOM ALL._FORM.frm99999.0._FIELD.x" LAST_VALUE', encoding="utf8")
        with self.assertRaisesRegex(ValueError, "catalogue changed"):
            self.service.catalog(offset=1, expected_catalog_sha256=first["catalog_sha256"])
        self.assertEqual(self.calls, [])

    def test_source_drift_and_unknown_function_are_not_sent(self):
        with self.assertRaisesRegex(ValueError, "metadata changed"):
            self.service.open("sp-owner", "drift", "CREATE DTM", "0" * 64)
        with self.assertRaisesRegex(ValueError, "eligible"):
            self.service.open("sp-owner", "unknown", "SHELL RUN", self.sha)
        self.assertEqual(self.calls, [])

    def test_exact_intent_deduplicates_and_a_second_function_is_not_started(self):
        first = self.open()
        self.assertTrue(self.entered.wait(1))
        self.assertEqual(first["state"], "SUBMITTED")
        self.assertEqual(self.open()["state"], "SUBMITTED")
        with self.assertRaisesRegex(ValueError, "another intent"):
            self.open(forms={"frm00126": {"location": "changed.str"}})
        with self.assertRaisesRegex(ValueError, "pending"):
            self.open("second")
        self.assertEqual(len([c for c in self.calls if c[0] == "native"]), 1)
        self.assertTrue(pending_function(self.root, "sp-owner"))
        self.complete()
        self.assertFalse(pending_function(self.root, "sp-owner"))
        terminal=self.service.get("sp-owner", "form-one")
        self.assertEqual(terminal["state"], "RETURNED_OK")
        self.assertIn('observation_id',terminal['next_action'])
        self.release.set()

    def test_timeout_is_unknown_until_independent_receipt_is_reconciled(self):
        self.failure = TimeoutError("may already have executed")
        self.open()
        self.service._threads[("sp-owner", "form-one")].join(2)
        self.assertEqual(self.service.get("sp-owner", "form-one")["state"], "UNKNOWN")
        self.open()
        self.assertEqual(len([c for c in self.calls if c[0] == "native"]), 1)
        self.complete(code=1, result="-1")
        self.assertEqual(self.service.get("sp-owner", "form-one")["state"], "RETURNED_ERROR_OR_CANCELLED")

    def test_completed_native_receipt_survives_busy_control_reconciliation(self):
        self.open()
        self.assertTrue(self.entered.wait(1))
        self.complete()
        self.release.set()
        self.service._threads[("sp-owner", "form-one")].join(3)
        directory=self.root/'runs/java-controls/sp-owner/functions/form-one'
        record=json.loads((directory/'command.json').read_text(encoding='utf8'))
        with patch.object(self.controls,'_serial',side_effect=ValueError('CONTROL_CHANNEL_BUSY: another observation')):
            self.service._run(directory,record,directory/'function.tcl')
        reconciled=self.service.get('sp-owner','form-one')
        self.assertEqual(reconciled['state'],'RETURNED_OK')
        self.assertTrue((directory/'native-result.json').is_file())

    def test_output_files_are_observed_once_and_missing_old_baseline_is_not_invented(self):
        self.open()
        (self.cwd / "terrain.dtm").write_bytes(b"new native artifact")
        (self.cwd / "native_view.png").write_bytes(b"image file metadata; decoder validation is a separate tool")
        self.complete()
        result = self.service.get("sp-owner", "form-one")
        self.assertCountEqual([(r["change"], r["artifact"].split("/")[-1]) for r in result["files_observed_since_open"]], [("created", "terrain.dtm"), ("created", "native_view.png")])
        (self.cwd / "later.dtm").write_bytes(b"another operation")
        self.assertEqual(self.service.get("sp-owner", "form-one")["files_observed_since_open"], result["files_observed_since_open"])
        older = {k: v for k, v in result.items() if k not in {"before_files", "files_observed_since_open", "file_observation_boundary"}}
        self.service._capture_files(older)
        self.assertEqual(older["files_observed_since_open"], [])
        self.assertIn("No pre-function snapshot", older["file_observation_boundary"])
        self.release.set()

    def test_native_model_database_and_report_outputs_are_inventoried(self):
        self.open()
        names=('new_model.mdl','course.ddb','course.mdb','native_report.not','report.pdf')
        for name in names:
            (self.cwd/name).write_bytes(b'synthetic output inventory fixture')
        self.complete()
        r=self.service.get('sp-owner','form-one')
        self.assertCountEqual([Path(v['artifact']).name for v in r['files_observed_since_open']],names)
        self.release.set()

    def test_foreign_receipt_and_changed_generated_macro_cannot_be_accepted(self):
        self.open()
        self.complete()
        path = self.root / "runs/java-controls/sp-owner/functions/form-one/native-result.json"
        bad = json.loads(path.read_text())
        bad["session_id"] = "someone-else"
        path.write_text(json.dumps(bad))
        with self.assertRaisesRegex(ValueError, "receipt identity changed"):
            self.service.get("sp-owner", "form-one")
        self.complete()
        macro = path.with_name("function.tcl")
        macro.write_text("changed source")
        with self.assertRaisesRegex(ValueError, "source changed"):
            self.service.get("sp-owner", "form-one")
        self.release.set()

    def test_generated_macro_runs_actual_tcl_and_forces_every_known_form_interactive(self):
        forms = parse_catalogue(METADATA)
        body = body_for("CREATE DTM", {"frm00126": {"location": "owned.str", "check_distance": .005}}, forms)
        self.assertEqual(body.count('_action="display"'), 3)
        self.assertTrue(body.startswith('_action="display"\n_error="display"\n_missing="display"\n'))
        directory = self.root / "macro-test"
        directory.mkdir()
        record = dict(session_id="sp-owner", command_id="macro", function_name="CREATE DTM", catalog_sha256=self.sha, owned_cwd=str(self.cwd))
        code = self.service._macro(directory, record, body)
        interpreter = tkinter.Tcl()
        captured = []
        interpreter.createcommand("SclFunction", lambda fn, params: (captured.append((fn, params)), "0")[1])
        previous = os.getcwd()
        try:
            interpreter.call("cd", str(self.cwd))
            interpreter.eval(code)
        finally:
            interpreter.call("cd", previous)
        result = json.loads((directory / "native-result.json").read_text())
        self.assertEqual(result["catch_code"], 0)
        self.assertEqual(result["result_utf8_hex"], "30")
        self.assertEqual(captured, [("CREATE DTM", body)])

    def test_mcp_strict_schema_and_native_read_write_annotations(self):
        async def run():
            server = FastMCP("functions-test")
            with patch("native_functions_mcp.NativeFunctionService", return_value=self.service):
                register(server, self.root, self.controls)
            tools = {t.name: t for t in await server.list_tools()}
            self.assertEqual(len(tools), 7)
            self.assertTrue(tools['surpac_app_catalog'].annotations.readOnlyHint)
            self.assertFalse(tools['surpac_app_call'].annotations.readOnlyHint)
            self.assertFalse(tools['surpac_app_call'].inputSchema['$defs']['AppCallInput']['additionalProperties'])
            self.assertFalse(tools["surpac_function_open"].annotations.readOnlyHint)
            schema = tools["surpac_function_open"].inputSchema
            self.assertIn("catalog_sha256", json.dumps(schema))
            self.assertNotIn('"script"', json.dumps(schema))
            result = await server._tool_manager.call_tool("surpac_function_catalog", {"params": {"query": "DTM"}},
                context=server.get_context(), convert_result=False)
            self.assertEqual(result["matches"][0]["function_name"], "CREATE DTM")
        asyncio.run(run())

    def test_automatic_apply_does_not_inherit_uninspected_file_locations(self):
        for values in ({}, {"check_distance": .005}):
            with self.subTest(values=values), self.assertRaisesRegex(ValueError, "file-location"):
                self.service.open("sp-owner", "missing-location", "CREATE DTM", self.sha,
                                  forms={"frm00126": values}, mode="apply")
        self.assertEqual(self.calls, [])

    def test_mcp_table_and_repeated_form_payload_reaches_service_without_coercion(self):
        async def run():
            server = FastMCP("parameter-boundary-test")
            with patch("native_functions_mcp.NativeFunctionService", return_value=self.service):
                register(server, self.root, self.controls)
            payload = dict(session_id="sp-owner", command_id="table-parameter",
                           function_name="CREATE DTM", catalog_sha256=self.sha,
                           forms={"frm00126": [{"location": "first"}, {"location": "second"}]},
                           parameters={"points": {"columns": ["x", "y", "z"],
                                                  "rows": [[1, 2.5, "3.0"]]}},
                           parameter_source={"document_id": "function.htm", "source_sha256": "a" * 64},
                           mode="apply")
            with patch.object(self.service, "open", return_value={"state": "SUBMITTED"}) as opened:
                result = await server._tool_manager.call_tool("surpac_function_open", {"params": payload},
                    context=server.get_context(), convert_result=False)
                self.assertEqual(result["state"], "SUBMITTED")
                self.assertEqual(opened.call_args.kwargs, payload)
                for invalid in (
                    {**payload, "parameters": {"points": {"columns": ["x"], "rows": [[True]]}}},
                    {**payload, "parameters": {"points": {"columns": ["x"], "rows": [[float("inf")]]}}},
                    {**payload, "parameters": {"points": {"columns": ["x"], "rows": [[1]], "script": "x"}}},
                    {**payload, "parameter_source": {**payload["parameter_source"], "script": "x"}},
                    {**payload, "mode": "execute"},
                ):
                    with self.subTest(invalid=invalid), self.assertRaises(ToolError):
                        await server._tool_manager.call_tool("surpac_function_open", {"params": invalid},
                            context=server.get_context(), convert_result=False)
                self.assertEqual(opened.call_count, 1)
        asyncio.run(run())

    def test_dhl_database_definition_creates_fresh_local_database(self):
        self._enable_database_catalogue()
        from surpac_bridge.native_workspace import verify_database_context
        record = self.service.open(
            "sp-owner", "create-db", "DHL DATABASE DEFINITION", self.sha,
            forms={"frm10010": {"dbname": "new_geology"}, "frm10020": {"dbtyp": "access", "xyzcal": "CALCULATED"}}
        )
        self.assertEqual(record["state"], "SUBMITTED")
        self.assertIn("database_creation", record)
        self.assertEqual(record["database_creation"]["stem"], "new_geology")
        self.assertEqual(record["database_creation"]["dbtyp"], "access")

        # Write synthetic created artifacts
        (self.cwd / "new_geology.ddb").write_text('DATABASE "new_geology"\n  TYPE "access"\n  TABLE collar\n    FIELD hole_id\n      TYPE character( 12)\n', encoding="utf8")
        (self.cwd / "new_geology.accdb").write_bytes(b"fresh Access db binary")

        self.complete("create-db", code=0, result="0", function_name="DHL DATABASE DEFINITION")
        result = self.service.get("sp-owner", "create-db")
        self.assertEqual(result["state"], "RETURNED_OK")
        self.assertTrue(result.get("database_registered"))
        self.assertTrue(result.get("created_database_verified"))

        # Verify manifest registration allows verify_database_context
        context = verify_database_context(self.root, "sp-owner", self.cwd)
        self.assertEqual(len(context), 1)
        self.assertEqual(Path(context[0]["ddb"]).name, "new_geology.ddb")
        self.assertEqual(Path(context[0]["database_path"]).name, "new_geology.accdb")

        # Subsequent database command succeeds because database context is now registered
        subsequent = self.service.open(
            "sp-owner", "disconnect-db", "GEOLOGY DATABASE DISCONNECT", self.sha,
            forms={"frm99999": {"dummy": "val"}}
        )
        self.assertEqual(subsequent["state"], "SUBMITTED")
        self.assertIsNotNone(subsequent.get("copied_database_context"))
        self.release.set()

    def test_ring_database_uses_the_same_fresh_local_connection_contract(self):
        self._enable_database_catalogue()
        raw = self.catalogue.read_text(encoding='utf8')
        ring = '\n'.join(line.replace('DHL DATABASE DEFINITION', 'RING DATABASE DEFINITION')
                         for line in raw.splitlines() if 'DHL DATABASE DEFINITION' in line)
        self.catalogue.write_text(raw + '\n' + ring, encoding='utf8')
        self.sha = hashlib.sha256(self.catalogue.read_bytes()).hexdigest()
        record = self.service.open('sp-owner', 'new-ring', 'RING DATABASE DEFINITION', self.sha,
            forms={'frm10010': {'dbname': 'ring_owned'},
                   'frm10020': {'dbtyp': 'access', 'xyzcal': 'CALCULATED'}})
        self.assertEqual(record['database_creation'], {'stem': 'ring_owned', 'dbtyp': 'access'})
        (self.cwd / 'ring_owned.ddb').write_text('DATABASE "ring_owned"\n  TYPE "access"\n', encoding='utf8')
        (self.cwd / 'ring_owned.accdb').write_bytes(b'synthetic unit fixture')
        self.complete('new-ring', function_name='RING DATABASE DEFINITION')
        result = self.service.get('sp-owner', 'new-ring')
        self.assertTrue(result['database_registered'])
        self.assertTrue(result['created_database_verified'])

    def test_survey_creation_uses_its_native_connection_form_and_sdb_artifact(self):
        from surpac_bridge.native_workspace import verify_database_context
        self.catalogue.write_text(METADATA + '\n'.join([
            '\n"_FUNCTION.SURVEY DATABASE DEFINITION._FORM.frm10010.0._FIELD.dbname" LAST_VALUE',
            '"_FUNCTION.SURVEY DATABASE DEFINITION._FORM.frm10110.0._FIELD.dbtyp" LAST_VALUE',
            '"_FUNCTION.SURVEY DATABASE DEFINITION._FORM.frm10110.0._FIELD.odbc_str" LAST_VALUE',
        ]), encoding='utf8')
        self.sha = hashlib.sha256(self.catalogue.read_bytes()).hexdigest()
        record = self.service.open('sp-owner', 'new-survey', 'SURVEY DATABASE DEFINITION', self.sha,
            forms={'frm10010': {'dbname': 'survey_owned.sdb'},
                   'frm10110': {'dbtyp': 'access', 'odbc_str': ''}})
        self.assertEqual(record['database_creation'],
            {'stem': 'survey_owned', 'dbtyp': 'access', 'definition_suffix': '.sdb'})
        (self.cwd / 'survey_owned.sdb').write_text('DATABASE "survey_owned"\n  TYPE "access"\n', encoding='utf8')
        (self.cwd / 'survey_owned.accdb').write_bytes(b'synthetic unit fixture')
        self.complete('new-survey', function_name='SURVEY DATABASE DEFINITION')
        result = self.service.get('sp-owner', 'new-survey')
        self.assertTrue(result['created_database_verified'])
        self.assertEqual(Path(verify_database_context(self.root, 'sp-owner', self.cwd)[0]['ddb']).suffix, '.sdb')
        with self.assertRaisesRegex(ValueError, 'already exists'):
            self.service.open('sp-owner', 'overwrite-survey', 'SURVEY DATABASE DEFINITION', self.sha,
                forms={'frm10010': {'dbname': 'survey_owned'},
                       'frm10110': {'dbtyp': 'access', 'odbc_str': ''}})
        with self.assertRaisesRegex(ValueError, 'empty ODBC'):
            self.service.open('sp-owner', 'remote-survey', 'SURVEY DATABASE DEFINITION', self.sha,
                forms={'frm10010': {'dbname': 'other_survey'},
                       'frm10110': {'dbtyp': 'access', 'odbc_str': 'dsn=external'}})

    def test_ring_project_ssi_exception_never_allows_application_defaults(self):
        from surpac_bridge.native_functions import blocked_function
        self.catalogue.write_text(METADATA + '\n"_FUNCTION.SAVE RING DEFAULTS._FORM.frm70004.0._FIELD.rings_file" LAST_VALUE\n', encoding='utf8')
        self.sha = hashlib.sha256(self.catalogue.read_bytes()).hexdigest()
        for name in ('defaults.ssi', 'userdefaults.ssi', '../outside.ssi', 'ring.txt'):
            with self.subTest(name=name), self.assertRaises(ValueError):
                self.service.open('sp-owner', 'bad-ring-project', 'SAVE RING DEFAULTS', self.sha,
                    forms={'frm70004': {'rings_file': name}}, mode='apply')
        with self.assertRaises(ValueError):
            self.service.open('sp-owner', 'missing-ring-project', 'SAVE RING DEFAULTS', self.sha)
        result = self.service.open('sp-owner', 'owned-ring-project', 'SAVE RING DEFAULTS', self.sha,
            forms={'frm70004': {'rings_file': 'owned_ring.ssi'}}, mode='apply')
        self.assertEqual(result['state'], 'SUBMITTED')
        for name in ('SAVE DEFAULTS', 'SAVE RING DEFAULTS EXTRA', 'SYSTEM'):
            self.assertTrue(blocked_function(name))
        self.assertFalse(blocked_function('SAVE RING DEFAULTS'))

    def test_ring_name_form_uses_the_existing_versioned_database_contract(self):
        self._enable_database_catalogue()
        self.catalogue.write_text(self.catalogue.read_text(encoding='utf8') +
            '\n"_FUNCTION.RING DATABASE DEFINITION._FORM.frm10020.0._FIELD.dbtyp" APPLICATION\n' +
            '"_FUNCTION.RING DATABASE DEFINITION._FORM.frm10020.0._FIELD.xyzcal" APPLICATION\n', encoding='utf8')
        catalog = self.service.catalog('RING DATABASE DEFINITION', limit=1)
        self.assertEqual(catalog['matches'][0]['forms']['frm10010'], ['dbname'])
        self.assertIn('versioned_shared_form_contract', [s['kind'] for s in catalog['catalog_sources']])
        result = self.service.open('sp-owner', 'ring-common-name', 'RING DATABASE DEFINITION',
            catalog['catalog_sha256'], forms={'frm10010': {'dbname': 'new_ring'},
                'frm10020': {'dbtyp': 'access', 'xyzcal': 'CALCULATED'}})
        self.assertEqual(result['state'], 'SUBMITTED')

    def test_scl_database_open_binds_the_registered_file_and_loads_its_guard_citation(self):
        from surpac_bridge.native_workspace import verify_and_register_created_database
        (self.cwd / 'guarded.ddb').write_text('DATABASE "guarded"\n  TYPE "access"\n', encoding='utf8')
        (self.cwd / 'guarded.accdb').write_bytes(b'synthetic unit fixture')
        verify_and_register_created_database(self.root, 'sp-owner', self.cwd, 'guarded', 'access')
        installation = self.root / 'installation'
        help_root = installation / 'share/refman/english'
        scl_dir = help_root / 'Content/Surpac/scl'
        scl_dir.mkdir(parents=True)
        open_page = scl_dir / 'opendatabase.htm'
        open_page.write_text('<html><title>Open</title><p>SclOpenDatabase</p></html>', encoding='utf8')
        (scl_dir / 'databases.htm').write_text('<html><title>Databases</title><pre>'
            'sclDatabases SclCountItems\nsclDatabases SclGetItem DatabaseHandle 0\n'
            '$DatabaseHandle SclGetId</pre></html>', encoding='utf8')
        HelpLibrary(self.root, help_root, version='Surpac 2020').build_index()
        source = dict(document_id='Content/Surpac/scl/opendatabase.htm',
                      source_sha256=hashlib.sha256(open_page.read_bytes()).hexdigest())
        self.service.help_library = None
        with patch('surpac_bridge.native_functions.surpac_executable',
                   return_value=installation / 'x64/bin/surpac2.exe'), patch(
                   'surpac_bridge.native_parameter_sources.surpac_executable',
                   return_value=installation / 'x64/bin/surpac2.exe'):
            result = self.service.scl_call('sp-owner', 'guarded-open',
                [dict(id='open', command='SclOpenDatabase', args=[{'out':'db'}, 'guarded.ddb'])], [source])
            self.assertEqual(result['database_open_guards'][0]['expected_database_id'], 'guarded')
            self.assertEqual(result['database_guard_evidence']['document_id'], 'Content/Surpac/scl/databases.htm')
            with self.assertRaisesRegex(ValueError, 'exactly a staged or verified-created'):
                self.service.scl_call('sp-owner', 'unregistered-open',
                    [dict(id='open', command='SclOpenDatabase', args=[{'out':'db'}, 'other.ddb'])], [source])

    def test_dhl_database_definition_rejects_preexisting_target_files(self):
        self._enable_database_catalogue()
        (self.cwd / "preexist.ddb").write_text("existing", encoding="utf8")
        with self.assertRaisesRegex(ValueError, "already exists"):
            self.service.open(
                "sp-owner", "create-exist", "DHL DATABASE DEFINITION", self.sha,
                forms={"frm10010": {"dbname": "preexist"}, "frm10020": {"dbtyp": "access", "xyzcal": "CALCULATED"}}
            )

    def test_dhl_database_definition_rejects_out_of_cwd_or_traversal_targets(self):
        self._enable_database_catalogue()
        for bad_dbname in ("../escape", "sub/folder", "C:/outside", "bad:name", "CON", "name."):
            with self.subTest(bad_dbname=bad_dbname), self.assertRaises(ValueError):
                self.service.open(
                    "sp-owner", "create-bad", "DHL DATABASE DEFINITION", self.sha,
                    forms={"frm10010": {"dbname": bad_dbname}, "frm10020": {"dbtyp": "access", "xyzcal": "CALCULATED"}}
                )

    def test_dhl_database_definition_rejects_remote_dsn_or_odbc_or_invalid_driver_or_type(self):
        self._enable_database_catalogue()
        with self.assertRaisesRegex(ValueError, "Only 'access' and 'access2000'"):
            self.service.open(
                "sp-owner", "create-odbc", "DHL DATABASE DEFINITION", self.sha,
                forms={"frm10010": {"dbname": "remotedb"}, "frm10020": {"dbtyp": "odbc", "xyzcal": "CALCULATED"}}
            )
        with self.assertRaisesRegex(ValueError, "Remote DSN/ODBC or custom driver parameter"):
            self.service.open(
                "sp-owner", "create-dsn", "DHL DATABASE DEFINITION", self.sha,
                forms={"frm10010": {"dbname": "dsndb"}, "frm10020": {"dbtyp": "access", "xyzcal": "CALCULATED", "dsn": "company_dsn"}}
            )
        with self.assertRaisesRegex(ValueError, "xyzcal='CALCULATED'"):
            self.service.open(
                "sp-owner", "create-stored", "DHL DATABASE DEFINITION", self.sha,
                forms={"frm10010": {"dbname": "storeddb"}, "frm10020": {"dbtyp": "access", "xyzcal": "STORED"}}
            )

    def test_dhl_database_definition_absent_or_failed_native_artifact_sets_error(self):
        self._enable_database_catalogue()
        self.service.open(
            "sp-owner", "create-ghost", "DHL DATABASE DEFINITION", self.sha,
            forms={"frm10010": {"dbname": "ghostdb"}, "frm10020": {"dbtyp": "access", "xyzcal": "CALCULATED"}}
        )
        # Do not create files on disk
        self.complete("create-ghost", code=0, result="0", function_name="DHL DATABASE DEFINITION")
        result = self.service.get("sp-owner", "create-ghost")
        self.assertEqual(result["state"], "RETURNED_ERROR_OR_CANCELLED")
        self.assertFalse(result.get("created_database_verified"))
        self.assertIn("verification failed", result.get("error", ""))
        again = self.service.get("sp-owner", "create-ghost")
        self.assertEqual(again["state"], "RETURNED_ERROR_OR_CANCELLED")
        self.assertFalse(again.get("created_database_verified"))
        self.release.set()

    def test_fresh_database_does_not_allow_a_second_connection_form(self):
        self._enable_database_catalogue()
        good = {"dbtyp": "access", "xyzcal": "CALCULATED"}
        with self.assertRaisesRegex(ValueError, "one.*form|single.*form"):
            self.service.open("sp-owner", "repeat-connection", "DHL DATABASE DEFINITION", self.sha,
                forms={"frm10010": {"dbname": "newdb"},
                       "frm10020": [good, {"dbtyp": "odbc", "xyzcal": "CALCULATED"}]})
        self.assertEqual(self.calls, [])

    def test_dhl_database_definition_repeated_get_is_idempotent(self):
        self._enable_database_catalogue()
        self.service.open(
            "sp-owner", "create-idemp", "DHL DATABASE DEFINITION", self.sha,
            forms={"frm10010": {"dbname": "idempdb"}, "frm10020": {"dbtyp": "access2000", "xyzcal": "CALCULATED"}}
        )
        (self.cwd / "idempdb.ddb").write_text('DATABASE "idempdb"\n  TYPE "access2000"\n  TABLE collar\n    FIELD hole_id\n      TYPE character( 12)\n', encoding="utf8")
        (self.cwd / "idempdb.mdb").write_bytes(b"idemp mdb binary")

        self.complete("create-idemp", code=0, result="0", function_name="DHL DATABASE DEFINITION")
        r1 = self.service.get("sp-owner", "create-idemp")
        r2 = self.service.get("sp-owner", "create-idemp")
        self.assertEqual(r1["state"], "RETURNED_OK")
        self.assertEqual(r2["state"], "RETURNED_OK")
        self.assertEqual(r1["database_registered"], True)
        self.assertEqual(r2["database_registered"], True)
        manifest_path = self.root / "runs/native-workspace/sp-owner/inputs.json"
        manifest = json.loads(manifest_path.read_text(encoding="utf8"))
        entries = [e for e in manifest["database_copies"] if Path(e["ddb"]).stem == "idempdb"]
        self.assertEqual(len(entries), 1)
        self.release.set()

    def test_opening_existing_database_and_other_db_functions_preserve_copied_context_check(self):
        self._enable_database_catalogue()
        # Opening existing DB without frm10020 requires prior copied context
        with self.assertRaisesRegex(ValueError, "First stage a copied local DDB/database pair"):
            self.service.open(
                "sp-owner", "open-existing", "DHL DATABASE DEFINITION", self.sha,
                forms={"frm10010": {"dbname": "existing_db"}}
            )
        # Other DB function requires prior copied context
        with self.assertRaisesRegex(ValueError, "First stage a copied local DDB/database pair"):
            self.service.open(
                "sp-owner", "disconnect", "GEOLOGY DATABASE DISCONNECT", self.sha,
                forms={"frm99999": {"dummy": "val"}}
            )

    def test_dhl_database_definition_native_failure_sets_error_and_does_not_register(self):
        self._enable_database_catalogue()
        self.service.open(
            "sp-owner", "create-fail", "DHL DATABASE DEFINITION", self.sha,
            forms={"frm10010": {"dbname": "faildb"}, "frm10020": {"dbtyp": "access", "xyzcal": "CALCULATED"}}
        )
        self.complete("create-fail", code=1, result="native syntax error", function_name="DHL DATABASE DEFINITION")
        result = self.service.get("sp-owner", "create-fail")
        self.assertEqual(result["state"], "RETURNED_ERROR_OR_CANCELLED")
        self.assertFalse(result.get("database_registered"))
        self.assertFalse(result.get("created_database_verified"))
        manifest_path = self.root / "runs/native-workspace/sp-owner/inputs.json"
        if manifest_path.exists():
            manifest = json.loads(manifest_path.read_text(encoding="utf8"))
            entries = [e for e in manifest.get("database_copies", []) if Path(e["ddb"]).stem == "faildb"]
            self.assertEqual(len(entries), 0)
        self.release.set()
 

if __name__ == "__main__":
    unittest.main()
