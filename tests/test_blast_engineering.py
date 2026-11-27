import base64
import json
import unittest
from datetime import datetime, timezone

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from surpac_bridge.blast_engineering import draft_blast_proposal
from surpac_bridge.blast_evidence import audit_approved_blast_package
from surpac_bridge.diagnostics import OperationRejected
from surpac_bridge.drill_pattern_geometry import design_drill_pattern_geometry


def _synthetic_holes(n=4, length=12.0):
    return [
        {
            "hole_id": f"H{i+1}",
            "row_index": 0,
            "col_index": i,
            "collar_xyz": (i * 5.0, 0.0, 100.0),
            "toe_xyz": (i * 5.0, 0.0, 100.0 - length),
            "geometric_length_m": length,
        }
        for i in range(n)
    ]


def _base_kwargs(holes=None, **overrides):
    if holes is None:
        holes = _synthetic_holes()
    kw = dict(
        holes=holes,
        burden_m=3.0,
        spacing_m=3.5,
        bench_height_m=12.0,
        hole_diameter_mm=115.0,
        stemming_m=3.0,
        bulk_product_density_g_cm3=0.85,
        rock_density_t_per_m3=2.7,
        subdrill_m=1.0,
        pattern="rectangular",
        water_present=False,
        water_resistant_product=False,
        drilling_deviation_m=0.1,
        relative_weight_strength=100.0,
        rock_factor_a=7.0,
        firing_pattern="echelon",
        hole_delay_ms=17,
        row_delay_ms=42,
        base_delay_ms=0,
        downhole_delay_ms=500,
        deck_count=1,
        vibration_sites=(),
        package_id="PKG-1",
        project_id="PRJ-1",
        product_name="COMMERCIAL_BULK_PRODUCT",
    )
    kw.update(overrides)
    return kw


class TestBlastEngineering(unittest.TestCase):
    def test_end_to_end_bench_grid_draft(self):
        geom = design_drill_pattern_geometry(
            mode="bench_grid",
            polygon_xy=[(0, 0), (20, 0), (20, 12), (0, 12)],
            row_spacing_m=4.0,
            hole_spacing_m=5.0,
            bench_top_z=100.0,
            bench_toe_z=88.0,
            subdrill_m=1.0,
            hole_prefix="B1",
        )
        holes = geom["holes"]
        self.assertTrue(holes)
        for h in holes:
            self.assertIn("hole_id", h)
            self.assertIn("row_index", h)
            self.assertIn("col_index", h)
            self.assertIn("collar_xyz", h)
            self.assertIn("toe_xyz", h)
            self.assertIn("geometric_length_m", h)

        prop = draft_blast_proposal(**_base_kwargs(holes=holes))
        self.assertEqual(prop["approval_status"], "DRAFT_AWAITING_LICENSED_ENGINEER_SIGNOFF")
        self.assertFalse(prop["approved_for_field_use"])
        self.assertTrue(prop["requires_licensed_blaster_signature"])

        ds = prop["design_summary"]
        self.assertEqual(ds["hole_count"], len(holes))
        self.assertGreater(ds["total_charge_kg"], 0)
        self.assertGreater(ds["total_rock_volume_m3"], 0)
        self.assertGreater(ds["total_rock_tonnes"], 0)
        for k in (
            "powder_factor_kg_per_m3",
            "powder_factor_kg_per_t",
            "stemming_to_burden_ratio",
            "stiffness_ratio",
            "spacing_to_burden_ratio",
        ):
            self.assertIn(k, ds)

        self.assertIn("timing_analysis", prop)
        self.assertIn("vibration_assessment", prop)
        self.assertIn("fragmentation_kuz_ram", prop)
        self.assertTrue(prop["hole_schedule"])
        self.assertIn("compliance_checks", prop)
        self.assertIn("overall_engineering_checks_passed", prop)

        tmpl = prop["audit_package_template"]
        self.assertIn("payload", tmpl)
        self.assertIn("signature", tmpl)
        for k in ("package_id", "project_id", "approval_status", "proposal_sha256",
                  "engineer", "source_holes", "survey_deviations", "bmm"):
            self.assertIn(k, tmpl["payload"])

    def test_timing_closed_8ms_vs_9ms_and_deck_count(self):
        holes = _synthetic_holes(2)
        p8 = draft_blast_proposal(**_base_kwargs(
            holes=holes, hole_delay_ms=8, row_delay_ms=0, base_delay_ms=0,
            firing_pattern="echelon", deck_count=1,
        ))
        ta8 = p8["timing_analysis"]
        self.assertAlmostEqual(ta8["critical_window_ms"][1] - ta8["critical_window_ms"][0], 8.0)
        self.assertEqual(set(ta8["critical_hole_ids"]), {"H1", "H2"})
        self.assertAlmostEqual(
            ta8["max_charge_per_8ms_window_kg"],
            sum(h["charge_mass_kg"] for h in p8["hole_schedule"]),
            places=6,
        )

        p9 = draft_blast_proposal(**_base_kwargs(
            holes=holes, hole_delay_ms=9, row_delay_ms=0, base_delay_ms=0,
            firing_pattern="echelon", deck_count=1,
        ))
        ta9 = p9["timing_analysis"]
        self.assertAlmostEqual(
            ta9["max_charge_per_8ms_window_kg"],
            max(h["charge_mass_kg"] for h in p9["hole_schedule"]),
            places=6,
        )
        self.assertLess(ta9["max_charge_per_8ms_window_kg"], ta8["max_charge_per_8ms_window_kg"] + 1e-9)

        pdeck = draft_blast_proposal(**_base_kwargs(
            holes=_synthetic_holes(2), deck_count=2, downhole_delay_ms=500,
        ))
        tad = pdeck["timing_analysis"]
        self.assertGreater(tad["deck_delay_ms"], 0)
        self.assertGreaterEqual(tad["firing_events_count"], 4)

    def test_all_five_firing_patterns(self):
        for fp in ("row_by_row", "v_cut", "echelon", "diagonal_regular", "diagonal_zigzag"):
            with self.subTest(firing_pattern=fp):
                prop = draft_blast_proposal(**_base_kwargs(firing_pattern=fp))
                self.assertIn("timing_analysis", prop)
                self.assertGreaterEqual(
                    prop["timing_analysis"]["firing_events_count"],
                    len(prop["hole_schedule"]),
                )

    def test_usbm_ppv_compliant_and_critical_exceed(self):
        site_ok = {
            "site_id": "S1", "distance_m": 500.0, "usbm_k": 1000.0,
            "usbm_beta": 1.5, "ppv_limit_mm_s": 50.0,
        }
        prop_ok = draft_blast_proposal(**_base_kwargs(vibration_sites=(site_ok,)))
        va = prop_ok["vibration_assessment"]
        self.assertTrue(va["all_sites_compliant"])
        self.assertTrue(va["sites"][0]["compliant"])
        self.assertGreater(va["sites"][0]["predicted_ppv_mm_s"], 0)
        self.assertIn("max_allowable_charge_kg", va["sites"][0])
        self.assertIn("scaled_distance", va["sites"][0])

        site_bad = {
            "site_id": "S2", "distance_m": 10.0, "usbm_k": 1000.0,
            "usbm_beta": 1.5, "ppv_limit_mm_s": 0.001,
        }
        prop_bad = draft_blast_proposal(**_base_kwargs(vibration_sites=(site_bad,)))
        vb = prop_bad["vibration_assessment"]
        self.assertFalse(vb["all_sites_compliant"])
        self.assertFalse(vb["sites"][0]["compliant"])
        self.assertGreater(
            vb["sites"][0]["predicted_ppv_mm_s"],
            vb["sites"][0]["ppv_limit_mm_s"],
        )
        self.assertTrue(any(c["severity"] == "CRITICAL" for c in prop_bad["compliance_checks"]))

    def test_kuz_ram_staggered_and_value_errors(self):
        prop = draft_blast_proposal(**_base_kwargs(
            pattern="staggered", burden_m=3.0, spacing_m=3.3,
        ))
        kr = prop["fragmentation_kuz_ram"]
        for k in ("x50_cm", "xc_cm", "x80_cm", "uniformity_index_n",
                  "passing_10cm_pct", "oversize_50cm_pct"):
            self.assertIn(k, kr)
        self.assertGreater(kr["x50_cm"], 0)
        self.assertGreater(kr["xc_cm"], 0)
        self.assertGreater(kr["x80_cm"], 0)
        self.assertGreater(kr["uniformity_index_n"], 0)
        self.assertAlmostEqual(
            prop["design_summary"]["spacing_to_burden_ratio"], 1.1, places=2,
        )

        with self.assertRaises(ValueError):
            draft_blast_proposal(**_base_kwargs(
                drilling_deviation_m=3.0, burden_m=3.0,
            ))

        with self.assertRaises(ValueError):
            draft_blast_proposal(**_base_kwargs(
                hole_diameter_mm=50.0, burden_m=10.0, spacing_m=12.0,
            ))

    def test_compliance_checks_wet_tb_stemming_hb_sb(self):
        prop = draft_blast_proposal(**_base_kwargs(
            water_present=True,
            water_resistant_product=False,
            stemming_m=0.5,
            burden_m=3.0,
            spacing_m=1.0,
            bench_height_m=3.0,
        ))
        checks = prop["compliance_checks"]
        self.assertTrue(checks)
        self.assertFalse(prop["overall_engineering_checks_passed"])
        severities = {c["severity"] for c in checks}
        self.assertTrue(severities & {"WARNING", "CRITICAL", "HIGH"})
        self.assertTrue(any(
            "water" in c["message"].lower() or "wet" in c["message"].lower()
            for c in checks
        ))
        self.assertTrue(any("stemming" in c["message"].lower() for c in checks))

    def test_audit_fail_closed_and_signed_approval(self):
        draft = draft_blast_proposal(**_base_kwargs(package_id="PKG-A", project_id="PRJ-A"))
        template = draft["audit_package_template"]

        res = audit_approved_blast_package(template, {})
        self.assertFalse(res["evidence_complete"])
        self.assertFalse(res["signature_valid"])
        self.assertTrue(res["defects"])

        priv = Ed25519PrivateKey.generate()
        pub_raw = priv.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
        pub_b64 = base64.b64encode(pub_raw).decode("ascii")
        key_id = "test-key-1"

        payload = dict(template["payload"])
        payload["approval_status"] = "APPROVED"
        payload["engineer"] = {
            "name": "Jane Blaster",
            "license_id": "LIC-123",
            "licensing_authority": "State Board",
            "signed_at": datetime.now(timezone.utc).isoformat(),
        }
        payload["proposal_sha256"] = "a" * 64

        hole_ids = [h["hole_id"] for h in draft["hole_schedule"][:2]]
        payload["source_holes"] = []
        payload["survey_deviations"] = []
        for i, hid in enumerate(hole_ids):
            sref = f"survey-{i}"
            sha = f"{i + 1:064x}"
            payload["source_holes"].append({
                "hole_id": hid, "source_ref": sref, "source_sha256": sha,
            })
            payload["survey_deviations"].append({
                "hole_id": hid,
                "survey_id": f"sv-{i}",
                "source_ref": sref,
                "source_sha256": sha,
                "deviation_m": [0.01, 0.02, 0.03],
            })

        before = [0.0, 0.0, 0.0]
        after = [0.1, 0.2, 0.3]
        payload["bmm"] = [{
            "monitor_id": "M1",
            "before_survey_id": "BS1",
            "after_survey_id": "AS1",
            "source_ref": "bmm-src",
            "source_sha256": "b" * 64,
            "before_xyz": before,
            "after_xyz": after,
            "displacement_m": [after[i] - before[i] for i in range(3)],
        }]

        data = json.dumps(
            payload, sort_keys=True, ensure_ascii=False, allow_nan=False,
            separators=(",", ":"),
        ).encode("utf-8")
        sig = priv.sign(data)
        package = {
            "payload": payload,
            "signature": {
                "key_id": key_id,
                "signature_b64": base64.b64encode(sig).decode("ascii"),
            },
        }

        res2 = audit_approved_blast_package(package, {key_id: pub_b64})
        self.assertTrue(res2["evidence_complete"])
        self.assertTrue(res2["signature_valid"])
        self.assertEqual(res2["defects"], [])

    def test_drill_pattern_geometry_explosive_rejection(self):
        with self.assertRaises(OperationRejected) as ctx:
            design_drill_pattern_geometry(mode="bench_grid", charge_kg=10)
        self.assertIn("SURPAC_E403_EXPLOSIVE_DESIGN_PROHIBITED", str(ctx.exception))


class TestBlastEngineeringCoreMcp(unittest.IsolatedAsyncioTestCase):
    async def test_core_mcp_discover_draft_and_signed_audit(self):
        import copy
        from tempfile import TemporaryDirectory

        if str(ROOT / "tools") not in sys.path:
            sys.path.insert(0, str(ROOT / "tools"))
        from agent_mcp import AgentMCP

        with TemporaryDirectory() as td:
            agent = AgentMCP(Path(td), profile="core")
            disc = await agent.call_tool("surpac_discover", {"group": "blast"})
            self.assertEqual(
                {op["op_id"] for op in disc.structuredContent["operations"]},
                {"blast.draft_proposal@1", "blast.audit_approved@1"},
            )
            g = await agent.call_tool("surpac_operation_run", {
                "op_id": "drill_pattern.design_geometry@1",
                "arguments": {
                    "mode": "bench_grid",
                    "polygon_xy": [[0, 0], [12, 0], [12, 8], [0, 8]],
                    "row_spacing_m": 4.0,
                    "hole_spacing_m": 4.0,
                    "bench_top_z": 100.0,
                    "bench_toe_z": 88.0,
                    "subdrill_m": 1.0,
                    "hole_prefix": "BM",
                },
                "idempotency_key": "blast-mcp-drill",
            })
            self.assertFalse(g.isError, g.structuredContent)
            draft = await agent.call_tool("surpac_operation_run", {
                "op_id": "blast.draft_proposal@1",
                "arguments": {
                    "holes": json.loads(json.dumps(g.structuredContent["result"]["holes"])),
                    "burden_m": 4.0,
                    "spacing_m": 4.0,
                    "bench_height_m": 12.0,
                    "subdrill_m": 1.0,
                    "hole_diameter_mm": 165.0,
                    "stemming_m": 4.0,
                    "bulk_product_density_g_cm3": 1.15,
                    "rock_density_t_per_m3": 2.7,
                    "vibration_sites": [
                        {"site_id": "MON1", "distance_m": 250.0, "usbm_k": 1140.0, "usbm_beta": 1.6, "ppv_limit_mm_s": 25.0}
                    ],
                },
                "idempotency_key": "blast-mcp-draft",
            })
            self.assertFalse(draft.isError, draft.structuredContent)
            res = draft.structuredContent["result"]
            self.assertEqual(res["approval_status"], "DRAFT_AWAITING_LICENSED_ENGINEER_SIGNOFF")
            self.assertFalse(res["approved_for_field_use"])
            self.assertTrue(res["requires_licensed_blaster_signature"])
            self.assertTrue(res["overall_engineering_checks_passed"])

            priv = Ed25519PrivateKey.generate()
            pub_b64 = base64.b64encode(priv.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)).decode("ascii")
            pkg = copy.deepcopy(res["audit_package_template"])
            payload = pkg["payload"]
            payload["approval_status"] = "APPROVED"
            payload["engineer"] = {
                "name": "CP Blaster",
                "license_id": "BL-001",
                "licensing_authority": "Authority",
                "signed_at": "2026-11-27T08:00:00+08:00",
            }
            digest = "b" * 64
            for row in payload["source_holes"]:
                row["source_ref"] = f"holes/{row['hole_id']}.csv"
                row["source_sha256"] = digest
            payload["survey_deviations"] = [
                {"hole_id": row["hole_id"], "survey_id": f"S-{idx}", "source_ref": "holes/dev.csv",
                 "source_sha256": digest, "deviation_m": [0.0, 0.0, 0.0]}
                for idx, row in enumerate(payload["source_holes"])
            ]
            payload["bmm"] = [{
                "monitor_id": "BMM-1", "before_survey_id": "PRE", "after_survey_id": "POST",
                "source_ref": "holes/bmm.csv", "source_sha256": digest,
                "before_xyz": [0.0, 0.0, 95.0], "after_xyz": [1.0, 0.0, 94.5], "displacement_m": [1.0, 0.0, -0.5],
            }]
            encoded = json.dumps(payload, sort_keys=True, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8")
            pkg["signature"] = {"key_id": "cp-blaster", "signature_b64": base64.b64encode(priv.sign(encoded)).decode("ascii")}
            audit = await agent.call_tool("surpac_operation_run", {
                "op_id": "blast.audit_approved@1",
                "arguments": {"package": pkg, "trusted_public_keys": {"cp-blaster": pub_b64}},
                "idempotency_key": "blast-mcp-audit",
            })
            self.assertFalse(audit.isError, audit.structuredContent)
            self.assertTrue(audit.structuredContent["result"]["evidence_complete"])
            self.assertTrue(audit.structuredContent["result"]["signature_valid"])


if __name__ == "__main__":
    unittest.main()
