"""Exercise the qualification CLI, pinned installation comparison and release references."""

from hashlib import sha256
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from urllib.parse import unquote, urlsplit

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT)]

from surpac_bridge.commit_boundary import WorkspaceGenerationPublisher
from surpac_bridge.file_fingerprints import FileFingerprintCache
from surpac_bridge.geo_icd import OFFLINE_SCOPE, read_manifest, validate_consumer_receipt, write_manifest
from surpac_bridge.operation_ledger import COMMITTED, OperationLedger
from surpac_bridge.qualification import (
    BASELINE_SCHEMA, BASELINE_SPEC, CERTIFIED_BASELINE, DIFF_REQUIRED, FORMS_DIR, NATIVE_EXE, PQ_PENDING,
    SYSDEFAULTS, diff_surpac_installation, run_iq,
)
from surpac_bridge.sqlite_guard import require_wal_safe_sqlite, sqlite_wal_safety_report


def doctor(*arguments, utf8=True):
    env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}
    if not utf8:
        env["PYTHONIOENCODING"] = "cp936"
    return subprocess.run([sys.executable, "-X", "utf8" if utf8 else "utf8=0", "-B",
                           str(ROOT / "tools/surpac_doctor.py"), *map(str, arguments)],
                          cwd=ROOT, env=env, capture_output=True, encoding="utf-8",
                          errors="strict", timeout=90, check=False)


class DoctorTests(unittest.TestCase):
    def test_live_iq_json_reports_windows_runtime_and_utf8_path_round_trip(self):
        run = doctor("--iq", "--json")
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        iq = json.loads(run.stdout)["iq"]
        self.assertEqual((iq["status"], iq["failures"]), ("PASS", []))
        checks = iq["checks"]
        self.assertEqual(checks["python"]["missing_dependencies"], [])
        sqlite = checks["sqlite_guard"]
        self.assertEqual(sqlite["sql_version"], sqlite3.sqlite_version)
        self.assertEqual(sqlite["multi_connection_wal_gate_allows"], sqlite["safe_for_multi_connection_wal"])
        self.assertEqual(sqlite["recommended_minimum_version"], "3.51.3")
        if not sqlite["safe_for_multi_connection_wal"]:
            self.assertIn("SQLITE_MULTI_CONNECTION_WAL_BLOCKED", {warning["code"] for warning in iq["warnings"]})
        manifest = checks["release_manifest"]
        self.assertEqual(manifest["sha256"], sha256((ROOT / "release_manifest.json").read_bytes()).hexdigest())
        self.assertEqual(manifest["declared_count"], manifest["present_count"])
        self.assertEqual(manifest["missing_files"], [])
        errata = checks["vendor_errata"]
        self.assertEqual((errata["entry_count"], errata["rule_count"]), (10, 11))
        self.assertEqual(errata["sha256"], sha256((ROOT / "data/vendor_errata_2020.json").read_bytes()).hexdigest())
        unicode_paths = checks["unicode_paths"]
        self.assertTrue(unicode_paths["round_trip"])
        self.assertTrue(all(token in unicode_paths["sample_directory"] for token in ("矿业", "日本語", " ", "°", "µ", "#")))
        if os.name == "nt":
            self.assertGreater(unicode_paths["code_pages"]["windows_ansi"], 0)
            listener = checks["rctl_listener"]
            self.assertEqual(listener["listener"]["status"], "LOOPBACK_ONLY")
            self.assertEqual(listener["wrong_owner_status"], "LISTENER_OWNER_UNVERIFIED")
        self.assertIn(checks["isolated_executor"]["state"],
                      ("NOT_CONFIGURED", "CONFIG_VALIDATED", "INVALID_CONFIGURATION"))

    def test_manifest_missing_files_fail_and_undeclared_modules_are_warnings(self):
        with TemporaryDirectory() as scratch:
            root = Path(scratch)
            module = root / "src/surpac_bridge/unlisted.py"
            module.parent.mkdir(parents=True)
            module.write_bytes(b"")
            (root / "release_manifest.json").write_text(json.dumps({
                "schema": "surpac-source-manifest/v1", "files": ["tools/missing.py"]
            }), encoding="utf-8")
            iq = run_iq(root, surpac_root=root)
        self.assertEqual(iq["status"], "FAIL")
        self.assertIn("release_manifest", iq["failures"])
        self.assertEqual(iq["checks"]["release_manifest"]["missing_files"], ["tools/missing.py"])
        warning = next(warning for warning in iq["warnings"] if warning["code"] == "UNDECLARED_BRIDGE_MODULES")
        self.assertEqual(warning["files"], ["src/surpac_bridge/unlisted.py"])

    def test_strict_wal_cli_applies_the_live_gate(self):
        run = doctor("--iq", "--strict-wal", "--json")
        sqlite = sqlite_wal_safety_report()
        iq = json.loads(run.stdout)["iq"]
        blocked = not sqlite["safe_for_multi_connection_wal"]
        self.assertEqual(run.returncode, int(blocked), run.stdout + run.stderr)
        self.assertEqual("sqlite_guard" in iq["failures"], blocked)
        self.assertEqual(iq["checks"]["sqlite_guard"]["multi_connection_wal_gate_allows"], not blocked)

    def test_wal_policy_blocks_vulnerable_lines_and_allows_fixed_backports(self):
        for version, allowed in (((3, 45, 1), False), ((3, 50, 4), False),
                                 ((3, 44, 6), True), ((3, 50, 7), True), ((3, 51, 3), True)):
            with self.subTest(version=version), patch.object(sqlite3, "sqlite_version_info", version):
                self.assertEqual(sqlite_wal_safety_report()["safe_for_multi_connection_wal"], allowed)
                if allowed:
                    require_wal_safe_sqlite()
                else:
                    with self.assertRaisesRegex(RuntimeError, "unsafe for multi-connection WAL"):
                        require_wal_safe_sqlite()

    def test_live_oq_json_captures_dual_protocols_and_fresh_benchmark_scores(self):
        run = doctor("--oq", "--json")
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        oq = json.loads(run.stdout)["oq"]
        self.assertEqual((oq["status"], oq["failures"]), ("PASS", []))
        checks = oq["checks"]
        core, legacy, http = checks["core"], checks["legacy"], checks["streamable_http"]
        self.assertEqual((core["tool_count"], core["compact_bytes"], core["output_schema_count"]), (20, 21209, 20))
        self.assertLessEqual(core["compact_bytes"], 22_000)
        self.assertTrue(core["repeat_bytes_identical"])
        self.assertEqual((legacy["transport"], legacy["tool_count"]), ("stdio", 110))
        self.assertGreaterEqual(legacy["compact_bytes"], 160_000)
        self.assertLessEqual(legacy["compact_bytes"], 185_000)
        self.assertEqual(legacy["names_sha256"], "dda1387fcf8c0688608cb613f0b161c000b3984085042a64faad3c61e40c8f92")
        self.assertEqual(legacy["schemas_sha256"], "410b1b2e574f0d7b1c9b08382e972d20b51b2f02fb03b1243943b9fa894ff0bc")
        self.assertFalse(legacy["list_changed"])
        self.assertEqual((http["bind_host"], http["initialize_status"], http["invalid_origin_status"]),
                         ("127.0.0.1", 200, 403))
        self.assertEqual(http["list_statuses"], [200, 200])
        self.assertTrue(http["wire_bytes_identical"])
        self.assertTrue(http["matches_core_catalog"])
        self.assertFalse(http["session_header_present"])
        formal = checks["formal_artifacts"]
        self.assertEqual((len(formal["sha256"]), formal["tlc"]), (5, "NOT_RUN_BY_DOCTOR"))
        for name, digest in formal["sha256"].items():
            self.assertEqual(sha256((ROOT / name).read_bytes()).hexdigest(), digest)
        bench = checks["surpac_bench"]
        recorded = json.loads((ROOT / "docs/surpac-bench-v1/report.json").read_text(encoding="utf-8"))
        self.assertEqual(bench["evidence"], "LIVE_OFFLINE_FIXTURES")
        self.assertEqual(bench["overall"], recorded["overall"])
        self.assertEqual(bench["tracks"], recorded["tracks"])
        self.assertEqual(bench["overall"]["passed"], 120)
        self.assertEqual(bench["failed_cases"], [])
        self.assertAlmostEqual(bench["adversarial_failure_one_sided_95_upper"], 0.09503385285530414)

    def test_markdown_and_output_file_round_trip_on_legacy_stdout_encoding(self):
        with TemporaryDirectory(prefix="矿区 Å ° µ ") as scratch:
            output = Path(scratch) / "安装报告 ° µ.md"
            run = doctor("--iq", "--output", output, utf8=False)
            self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
            self.assertTrue(run.stdout.startswith("# Surpac Agent qualification"))
            self.assertIn("矿业 Prüfung_日本語 ° µ", run.stdout)
            self.assertEqual(output.read_text(encoding="utf-8"), run.stdout)
            prior = output.read_bytes()
            refused = doctor("--iq", "--json", "--output", output)
            self.assertEqual(refused.returncode, 1, refused.stdout + refused.stderr)
            self.assertIn("output_error", json.loads(refused.stdout))
            self.assertEqual(prior, output.read_bytes())

    def test_pq_cli_seals_unsigned_templates_and_refuses_overwriting_them(self):
        with TemporaryDirectory(prefix="待签 PQ ° µ ") as scratch:
            output = Path(scratch)
            run = doctor("--pq-bundle", output, "--json")
            self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
            result = json.loads(run.stdout)
            self.assertEqual(result["status"], PQ_PENDING)
            pq = result["pq"]
            protocol = json.loads((output / "protocol.json").read_text(encoding="utf-8"))
            self.assertEqual(protocol["status"], PQ_PENDING)
            self.assertIsNone(protocol["trial_results"])
            self.assertEqual(protocol["trial_design"]["cohorts"],
                             ["novice_mining_engineer", "experienced_mining_engineer"])
            self.assertIn("Operators know their workflow", protocol["trial_design"]["blinding"])
            self.assertEqual(protocol["data_integrity"]["framework"], "ALCOA++")
            self.assertEqual(len(protocol["data_integrity"]["controls"]), 10)
            standards = {item["name"]: item["applicability"] for item in protocol["reference_standards"]}
            self.assertEqual(standards["JORC 2026"], "PROVISIONAL_REVIEW_REFERENCE")
            self.assertEqual(set(standards), {"JORC 2012", "JORC 2026", "GB/T 17766-2020"})
            self.assertEqual(set(protocol["records"]), {"effort", "numerical_deviation", "blinded_review", "amendment"})
            self.assertIsNone(protocol["sign_off"]["competent_person"]["signature"])
            variants = [variant for task in protocol["tasks"] for variant in task["variants"]]
            self.assertEqual(len({variant["id"] for variant in variants}), 2 * len(protocol["tasks"]))
            self.assertTrue(all(variant["input_sha256"] is None and variant["independent_reference_sha256"] is None
                                for variant in variants))
            markdown = (output / "protocol.md").read_text(encoding="utf-8")
            self.assertIn(PQ_PENDING, markdown)
            self.assertIn("Competent Person", markdown)
            seal = (output / pq["seal"]).read_bytes()
            self.assertEqual(sha256(seal).hexdigest(), pq["seal_sha256"])
            digests = {name: digest for digest, name in (line.split("  ") for line in seal.decode().splitlines())}
            self.assertEqual(set(digests), {"protocol.json", "protocol.md"})
            self.assertEqual(digests, pq["artifact_sha256"])
            for name, digest in digests.items():
                self.assertEqual(digest, sha256((output / name).read_bytes()).hexdigest())
            repeat = doctor("--pq-bundle", output, "--json")
            self.assertEqual(repeat.returncode, 1, repeat.stdout + repeat.stderr)
            self.assertEqual((output / pq["seal"]).read_bytes(), seal)

    def test_diff_cli_returns_review_status_for_an_unrecognized_installation(self):
        with TemporaryDirectory() as scratch:
            run = doctor("--surpac-diff", scratch, "--json")
        self.assertEqual(run.returncode, 3, run.stdout + run.stderr)
        report = json.loads(run.stdout)["surpac_diff"]
        self.assertEqual(report["status"], DIFF_REQUIRED)
        self.assertEqual(set(report["evidence_gaps"]), {NATIVE_EXE, FORMS_DIR, SYSDEFAULTS})
        self.assertIsNone(report["forms"]["target_count"])
        self.assertEqual(report["forms"]["removed"], [])


class InstallationDiffTests(unittest.TestCase):
    def setUp(self):
        scratch = self.enterContext(TemporaryDirectory(prefix="目标 ° µ "))
        self.target = Path(scratch)
        fixture = {NATIVE_EXE: b"fake native image", SYSDEFAULTS: b"startup settings",
                   f"{FORMS_DIR}/removed.tcl": b"first", f"{FORMS_DIR}/changed.tcl": b"second"}
        for name, contents in fixture.items():
            path = self.target / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(contents)
        self.spec = {
            "schema": BASELINE_SCHEMA,
            "executable": {"path": NATIVE_EXE, "bytes": len(fixture[NATIVE_EXE]), "file_version": "7.2.22022.0",
                           "sha256": sha256(fixture[NATIVE_EXE]).hexdigest()},
            "forms": {"removed.tcl": sha256(b"first").hexdigest(), "changed.tcl": sha256(b"second").hexdigest()},
            "sysdefaults_sha256": sha256(fixture[SYSDEFAULTS]).hexdigest(),
            "mdl_registration": {"adapter": "mdl_binary_probe", "public_header": "Version 4.0",
                                 "identified_internal_header": "BlockModelDataHeaderV1_t",
                                 "block_record_layout": "UNREGISTERED"},
        }

    def test_equal_pinned_files_and_version_match_only_the_baseline(self):
        mtimes = {path: path.stat().st_mtime_ns for path in self.target.rglob("*") if path.is_file()}
        with patch("surpac_bridge.qualification._file_version", return_value="7.2.22022.0"):
            result = diff_surpac_installation(self.spec, self.target)
        self.assertEqual(result["status"], CERTIFIED_BASELINE)
        self.assertEqual(result["executable"]["changed_fields"], [])
        self.assertEqual(result["requalification_required"], [])
        self.assertEqual(result["mdl_layout"]["status"], "BASELINE_HEADER_ONLY")
        self.assertEqual(result["mdl_layout"]["registration"]["block_record_layout"], "UNREGISTERED")
        self.assertEqual({path: path.stat().st_mtime_ns for path in mtimes}, mtimes)

    def test_different_version_files_config_and_adapter_yield_exact_rechecks(self):
        (self.target / NATIVE_EXE).write_bytes(b"new image")
        (self.target / SYSDEFAULTS).write_bytes(b"new startup settings")
        (self.target / FORMS_DIR / "removed.tcl").unlink()
        (self.target / FORMS_DIR / "changed.tcl").write_bytes(b"CHANGED")
        (self.target / FORMS_DIR / "新增 ° µ.tcl").write_bytes(b"new form")
        self.spec["mdl_registration"]["identified_internal_header"] = "different header registry"
        with patch("surpac_bridge.qualification._file_version", return_value="7.2.24000.0"):
            result = diff_surpac_installation(self.spec, self.target)
        self.assertEqual(result["status"], DIFF_REQUIRED)
        self.assertEqual(result["executable"]["changed_fields"], ["bytes", "sha256", "file_version"])
        self.assertEqual(result["forms"]["added"], ["新增 ° µ.tcl"])
        self.assertEqual(result["forms"]["removed"], ["removed.tcl"])
        self.assertEqual(result["forms"]["modified"], ["changed.tcl"])
        self.assertTrue(result["sysdefaults"]["changed"])
        self.assertTrue(result["mdl_layout"]["registration_changed"])
        self.assertEqual(result["mdl_layout"]["status"], "REVALIDATION_REQUIRED")
        self.assertEqual(set(result["requalification_required"]), {
            "RCTL_SESSION_HANDSHAKE_AND_LOOPBACK", "NATIVE_SAVE_REOPEN_AND_RECEIPTS", "VERSION_BOUND_VENDOR_ERRATA",
            "FORM_COMPILER_TIERS_AND_COMMAND_ASSOCIATIONS", "SYSDEFAULTS_COMMAND_CATALOG_AND_PARAMETER_BINDINGS",
            "MDL_HEADER_PROBE_AND_NATIVE_CSV_READBACK",
        })

    def test_unreadable_version_never_matches_even_when_binary_hash_matches(self):
        with patch("surpac_bridge.qualification._file_version", return_value=None):
            result = diff_surpac_installation(self.spec, self.target)
        self.assertEqual(result["status"], DIFF_REQUIRED)
        self.assertEqual(result["executable"]["changed_fields"], ["file_version"])
        self.assertEqual(result["evidence_gaps"], [f"{NATIVE_EXE} version resource"])

    def test_pinned_real_spec_has_the_complete_baseline_inventory(self):
        spec = json.loads((ROOT / BASELINE_SPEC).read_text(encoding="utf-8"))
        self.assertEqual((spec["schema"], spec["executable"]["file_version"], len(spec["forms"])),
                         (BASELINE_SCHEMA, "7.2.22022.0", 840))
        self.assertEqual(spec["executable"]["sha256"],
                         "28eaf6e65a8ff196dbacecc59ca18a4524177b3170c435e77273fb749a697c8b")
        self.assertEqual(spec["sysdefaults_sha256"],
                         "d39893fc139f0aa8215420ff36e6492f49f9ac934904f2d52c93f138f1f7bc4f")
        self.assertTrue(all(re.fullmatch("[0-9a-f]{64}", digest) for digest in spec["forms"].values()))


class MultilingualPathsTests(unittest.TestCase):
    def test_generation_ledger_and_geo_receipt_reopen_multilingual_paths(self):
        with TemporaryDirectory(prefix="矿区 français_日本語 ° µ [#] ") as scratch:
            root = Path(scratch)
            source = root / "工区 №1 ° µ"
            source.mkdir()
            name = "样本 модели ° µ #01.csv"
            raw = "grade,remarks\n1.25,采场 géologie 36° 5 µm\n".encode("utf-8")
            (source / name).write_bytes(raw)
            publisher = WorkspaceGenerationPublisher(root / "发布 génération ° µ")
            generation = publisher.create_generation(source, 1)
            self.assertTrue(publisher.publish(1, expected_generation=0))
            self.assertFalse(publisher.publish(1, expected_generation=0))
            self.assertEqual(WorkspaceGenerationPublisher(publisher.root).current_generation, 1)
            path = (generation / name).relative_to(root).as_posix()
            cache = FileFingerprintCache()
            count, fingerprint = cache.read(generation / name)
            self.assertEqual((count, fingerprint), (len(raw), sha256(raw).hexdigest()))
            self.assertEqual(cache.read(generation / name), (count, fingerprint))

            reference = dict(horizontal_crs_wkt2=None, horizontal_crs_epsg=None, vertical_datum=None,
                axis_order="E_N_Z_UP", handedness="right_handed", xy_unit="metre", z_unit="metre",
                coord_epoch=None, local_grid_transform=dict(status="NONE", parameters_ref=None, evidence_sha256=None),
                dip_convention="negative_down", dxf_insunits=None, coordinates_scaled_on_export=False)
            unit = dict(unit_id="fixture-model", kind="block_model_table", identity_crosswalk_ref=None,
                geometry_checks=dict(closed=None, self_intersections=None, non_manifold_vertices=None, signed_volume_m3=None),
                files=[dict(role="table", path=path, bytes=count, sha256=fingerprint, encoding="utf-8")])
            manifest_name = "runs/报告 # é ° µ/交付.json"
            manifest = write_manifest(root, manifest_name, spatial_reference=reference, atomic_units=[unit],
                                      missing_evidence=[], execution_mode=OFFLINE_SCOPE)
            ledger = OperationLedger(root)
            record = ledger.submit("复核员", "fixture.publish@1", {"路径": path}, "提交 # ° µ", workspace_generation=1,
                                   executor=lambda _: {"清单": manifest_name, "sha256": manifest["sha256"]})
            reopened = OperationLedger(root).get(record["operation_id"])
            self.assertEqual((reopened["state"], reopened["workspace_generation"]), (COMMITTED, 1))
            self.assertEqual(reopened["args"]["路径"], path)
            self.assertEqual(reopened["result"]["清单"], manifest_name)
            parsed = read_manifest(root, manifest_name, reopened["result"]["sha256"])
            self.assertEqual(parsed.atomic_units[0].files[0].path, path)

            consumer_path = "runs/重读 données ° µ.csv"
            (root / consumer_path).write_bytes(raw)
            receipt = {"schema": "geo-icd-receipt/v1", "status": "accepted", "manifest_sha256": manifest["sha256"],
                       "consumer": {"name": "GIS 复核", "version": "fixture"}, "transform_applied": "IDENTITY",
                       "imported_counts": {"blocks": 1}, "max_position_error_m": 0.0, "dropped_or_renamed_fields": [],
                       "reopened_sha256": {"fixture-model/table": fingerprint}, "rejection_reasons": []}
            args = (root, manifest_name, manifest["sha256"], receipt)
            resolved = {"fixture-model/table": consumer_path}
            self.assertEqual(validate_consumer_receipt(*args, reopened_files=resolved)["status"], "accepted")
            self.assertEqual(cache.read(root / consumer_path), (count, fingerprint))
            (root / consumer_path).write_bytes(raw + b"changed")
            self.assertNotEqual(cache.read(root / consumer_path)[1], fingerprint)
            self.assertEqual(validate_consumer_receipt(*args, reopened_files=resolved)["status"], "rejected")


class ReleaseDocumentationTests(unittest.TestCase):
    def test_adr_directory_and_release_documents_have_no_dead_repo_paths(self):
        adr = ROOT / "docs/adr"
        decisions = [adr / f"ADR-{number:03}.md" for number in range(1, 11)]
        self.assertEqual(sorted(adr.glob("ADR-*.md")), decisions)
        index = adr / "README.md"
        for decision in decisions:
            self.assertIn(f"]({decision.name})", index.read_text(encoding="utf-8"))
        documents = [index, *decisions, ROOT / "docs/ARCHITECTURE_AND_SECURITY_WHITEPAPER.md",
                     ROOT / "docs/SOTA_V1_RELEASE_NOTES.md"]
        link = re.compile(r"\[[^\]\n]*\]\(<?([^\s)>]+)>?\)")
        root_path = re.compile(r"(?<![\w/.:@-])(?:src|tools|tests|data|docs)/[A-Za-z0-9_./-]+")
        for document in documents:
            body = document.read_text(encoding="utf-8")
            targets = []
            for match in link.finditer(body):
                url = urlsplit(match[1])
                if not (url.scheme or url.netloc) and url.path:
                    targets.append((document.parent, unquote(url.path)))
            # In inline code, the JSON-RPC method is a protocol identifier. Link destinations still use the rule above.
            prose = link.sub("", body).replace("`tools/list`", "")
            targets.extend((ROOT, match[0].rstrip("./")) for match in root_path.finditer(prose))
            self.assertTrue(targets, document.name)
            for start, path in targets:
                with self.subTest(document=document.name, path=path):
                    target = (start / path).resolve()
                    self.assertTrue(target.is_relative_to(ROOT) and target.exists(), str(target))


if __name__ == "__main__":
    unittest.main()
