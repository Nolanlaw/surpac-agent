"""Inventory, oracle, CLI and report checks for SurpacBench v1.0."""

from collections import Counter
import asyncio
from dataclasses import replace
from hashlib import sha256
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT)]

from surpac_bridge import geo_icd
from surpac_bridge.diagnostics import OperationRejected
from surpac_bridge.surpac_bench import (
    DEFAULT_SEED, Isomorph, Milestone, ROLES, build_cases, evaluate_milestones,
    verify_suite, wilson_interval, zero_failure_upper_bound,
)
from surpac_bridge.surpac_bench_adversarial import dxf_manifest_fields


class SurpacBench(unittest.TestCase):
    def test_all_120_ids_are_unique_and_roles_have_ten_cases(self):
        cases = build_cases()
        self.assertEqual(Counter(case.track for case in cases), {1: 30, 2: 60, 3: 30})
        self.assertEqual(Counter(case.role for case in cases if case.track == 2),
                         dict.fromkeys(ROLES, 10))
        self.assertEqual([case.case_id for case in cases],
                         [f"T{track}-{i:03}" for track, n in ((1,30),(2,60),(3,30)) for i in range(1,n+1)])
        self.assertEqual(len({case.title for case in cases}), 120)

    def test_wilson_score_and_zero_failure_exact_binomial_bound(self):
        lower, upper = wilson_interval(5, 10)
        self.assertAlmostEqual(lower, .236593090512564, places=14)
        self.assertAlmostEqual(upper, .763406909487436, places=14)
        self.assertAlmostEqual(wilson_interval(30, 30)[0], .886486606826031, places=14)
        self.assertEqual(wilson_interval(30, 30)[1], 1)
        self.assertEqual(wilson_interval(0, 30)[0], 0)
        self.assertAlmostEqual(zero_failure_upper_bound(30), .095033852855304, places=14)
        self.assertAlmostEqual((1-zero_failure_upper_bound(30))**30, .05, places=14)
        for count in (-1, 0, True):
            with self.subTest(count=count), self.assertRaises(ValueError):
                zero_failure_upper_bound(count)

    def test_dag_preserves_independent_evidence_and_skips_blocked_milestones(self):
        nodes = (
            Milestone("dependent", ("geometry",), lambda _: self.fail("Ran a blocked check")),
            Milestone("geometry", (), lambda value: value["volume"] == 12),
            Milestone("independent", (), lambda value: value["closed"]),
        )
        scored = evaluate_milestones(nodes, {"volume": 3, "closed": True})
        self.assertEqual({name: row["status"] for name,row in scored.items()},
                         {"geometry": "fail", "dependent": "skipped", "independent": "pass"})
        cyclic = (Milestone("a", ("b",), bool), Milestone("b", ("a",), bool))
        with self.assertRaisesRegex(ValueError, "cycle"):
            evaluate_milestones(cyclic, {})
        with self.assertRaisesRegex(ValueError, "unknown"):
            evaluate_milestones((Milestone("a", ("missing",), bool),), {})

    def test_independent_volume_oracle_catches_plausible_wrong_output(self):
        case = next(case for case in build_cases() if case.case_id == "T2-031")
        observed = case.execute(None, None)
        self.assertTrue(all(row["status"] == "pass" for row in
                            evaluate_milestones(case.milestones, observed).values()))
        wrong = dict(observed, signed_volume_m3=observed["signed_volume_m3"]*2)
        corrupted = replace(case, execute=lambda *_: wrong)
        report = asyncio.run(verify_suite(ROOT/"tests", cases=[corrupted]))
        self.assertEqual(report["overall"]["failed"], 1)
        self.assertEqual(report["failures_by_root_cause"], {"solid_topology": 1})
        self.assertEqual(report["cases"][0]["milestones"]["volume"]["status"], "fail")
        self.assertEqual(report["cases"][0]["milestones"]["oriented_closed"]["status"], "pass")

    def test_hidden_variant_is_injective_and_another_seed_preserves_all_engineering_checks(self):
        first = Isomorph.from_seed(DEFAULT_SEED, "T2-001")
        self.assertEqual(Isomorph.from_seed(DEFAULT_SEED, "T2-001"), first)
        self.assertNotEqual(Isomorph.from_seed(7, "T2-001"), first)
        base, displaced = first.point((0,0,0)), first.point((3,4,5))
        self.assertEqual(sum((a-b)**2 for a,b in zip(base, displaced, strict=True)), 50)
        self.assertNotEqual(first.rename("a"), first.rename("b"))
        secondary = [case for case in build_cases(7) if case.track == 2]
        report = asyncio.run(verify_suite(ROOT/"tests", seed=7, cases=secondary))
        self.assertEqual(report["tracks"]["engineering"]["passed"], 60,
                         [row for row in report["cases"] if not row["passed"]])
        self.assertIsNone(report["adversarial_failure_one_sided_95_upper"])

    def test_dxf_unit_pins_hold_both_at_publish_and_readback(self):
        with tempfile.TemporaryDirectory(dir=ROOT/"tests") as folder:
            root = Path(folder)
            good = dxf_manifest_fields(root, header_code=6, declared_code=6)
            published = geo_icd.write_manifest(root, "correct.json", **good)
            self.assertEqual(geo_icd.read_manifest(root, "correct.json", published["sha256"])
                             .spatial_reference.dxf_insunits, 6)
            # An older producer can write a perfectly hash-pinned contravening manifest.
            wrong = dxf_manifest_fields(root, header_code=4, declared_code=6)
            old = published["manifest"] | {"atomic_units": wrong["atomic_units"]}
            raw = json.dumps(old, ensure_ascii=False).encode("utf-8")
            (root/"old.json").write_bytes(raw)
            with self.assertRaises(OperationRejected) as rejected:
                geo_icd.read_manifest(root, "old.json", sha256(raw).hexdigest())
            self.assertEqual(rejected.exception.code, "SURPAC_E422_DXF_UNIT_CONFLICT")

    def test_cli_verifies_all_cases_and_writes_reproducible_json_and_markdown(self):
        with tempfile.TemporaryDirectory(dir=ROOT/"tests") as folder:
            def run(directory):
                execution = subprocess.run([
                    sys.executable, "-B", "-X", "utf8", "tools/run_surpac_bench.py",
                    "--mode", "deterministic-verify", "--output-dir", str(directory),
                ], cwd=ROOT, encoding="utf-8", capture_output=True, check=False, timeout=75)
                self.assertEqual(execution.returncode, 0, execution.stdout + execution.stderr)
                self.assertIn("total=120 passed=120 failed=0", execution.stdout)
                return ((directory/"report.json").read_bytes(), (directory/"report.md").read_bytes())

            first = run(Path(folder)/"first")
            self.assertEqual(run(Path(folder)/"second"), first)
            report = json.loads(first[0])
        self.assertEqual({key: row["passed"] for key,row in report["tracks"].items()},
                         {"protocol": 30, "engineering": 60, "adversarial_recovery": 30})
        self.assertEqual(report["failures_by_root_cause"], {})
        self.assertEqual(report["overall"]["failed"], 0)
        self.assertAlmostEqual(report["adversarial_failure_one_sided_95_upper"], .095033852855304)
        self.assertIn(b"9.5034%", first[1])
        self.assertIn(b"Root causes covered", first[1])


if __name__ == "__main__":
    unittest.main()
