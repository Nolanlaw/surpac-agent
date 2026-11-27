"""Phase 7 mesh, installed form and signed human PQ verification contracts."""

import asyncio
from base64 import b64encode
from copy import deepcopy
from hashlib import sha256
import json
from math import sqrt
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "tools")]

from agent_mcp import AgentMCP
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from phase2_mcp import Phase2Configuration
from surpac_bridge.form_compiler import FormCompiler, FormTier, discover_verified_form_associations
from surpac_bridge.qualification import _core_metrics, _tool_catalog, build_pq_protocol_bundle
from surpac_bridge.solid_lofting import loft_geological_sections, repair_triangular_mesh
from verify_pq_submission import CERTIFIED, NOT_CERTIFIED, canonical_attestation_payload, verify_pq_submission


SQUARE = [[0, 0, 0], [2, 0, 0], [2, 2, 0], [0, 2, 0]]
CONCAVE = [[0, 0, 0], [3, 0, 0], [3, 1, 0], [1, 1, 0], [1, 3, 0], [0, 3, 0]]
SURPAC_INSTALL = Path("E:/Surpac")


def raised(ring, height=3):
    return [[x, y, z+height] for x, y, z in ring]


class MeshTests(unittest.TestCase):
    def assert_closed(self, topology, volume):
        self.assertTrue(topology["valid"], topology)
        self.assertTrue(topology["closed"])
        self.assertAlmostEqual(topology["signed_volume_m3"], volume)
        shell, = topology["shells"]
        self.assertEqual((shell["euler_characteristic"], shell["genus"]), (2, 0))

    def test_convex_and_concave_caps_with_reversed_cyclic_correspondence(self):
        for bottom, volume in ((SQUARE, 12), (CONCAVE, 15)):
            with self.subTest(vertices=len(bottom)):
                top = raised(bottom)
                reversed_top = list(reversed(top[2:] + top[:2]))
                result = loft_geological_sections([bottom + bottom[:1], reversed_top])
                self.assertEqual(result["vertices"][len(bottom):], top)
                self.assert_closed(result["topology"], volume)

    def test_twisted_sections(self):
        diamond = [[1, 0, 0], [0, 1, 0], [-1, 0, 0], [0, -1, 0]]
        radius = 1 / sqrt(2)
        rotated = [[radius, radius, 3], [-radius, radius, 3],
                   [-radius, -radius, 3], [radius, -radius, 3]]
        mesh = loft_geological_sections([diamond, rotated])
        self.assert_closed(mesh["topology"], 4 + 2 * sqrt(2))

    def test_tilted_sections_resample_equal_arclength(self):
        dense = [[0, 0, 0], [1, 0, 0], [2, 0, 0], [2, 1, 0],
                 [2, 2, 0], [1, 2, 0], [0, 2, 0], [0, 1, 0]]

        def tilt(section):
            return [[600000 + 0.6*x + 0.8*z, 4500000 + y, 0.6*z - 0.8*x] for x, y, z in section]

        for count in (None, 8):
            with self.subTest(requested_points=count):
                mesh = loft_geological_sections([tilt(SQUARE), tilt(raised(dense) if count is None
                                                                     else raised(SQUARE))],
                                                 resample_points=count)
                self.assertEqual(len(mesh["vertices"]), 16)
                self.assert_closed(mesh["topology"], 12)

    def test_open_loft_and_invalid_sections(self):
        mesh = loft_geological_sections([SQUARE, raised(SQUARE)], cap_ends=False)
        self.assertFalse(mesh["topology"]["closed"])
        self.assertTrue(mesh["topology"]["manifold"])
        self.assertEqual(len(mesh["topology"]["boundary_edges"]), 8)
        for section in (SQUARE[:2], [SQUARE[0], SQUARE[2], SQUARE[1], SQUARE[3]],
                        [*SQUARE[:3], [0, 2, float("inf")]]):
            with self.subTest(section=section), self.assertRaises(ValueError):
                loft_geological_sections([section, raised(SQUARE)])
        with self.assertRaises(ValueError):
            loft_geological_sections([SQUARE, raised(SQUARE)], resample_points=2)

    def test_repair_welds_cleans_orients_and_caps_concave_boundary(self):
        loft = loft_geological_sections([CONCAVE, raised(CONCAVE)])
        vertices = loft["vertices"] + [[0, 0, 5e-10], [0, 0, 0]]
        triangles = [face[::-1] if i % 3 == 0 else face.copy()
                     for i, face in enumerate(loft["triangles"][:-(len(CONCAVE)-2)])]
        triangles[0] = [len(vertices)-2 if vertex == 0 else vertex for vertex in triangles[0]]
        triangles += [triangles[0][::-1], [0, len(vertices)-1, 1]]
        repaired = repair_triangular_mesh(vertices, triangles)
        self.assertFalse(repaired["before_topology"]["valid"])
        self.assert_closed(repaired["after_topology"], 15)
        stats = repaired["repair_stats"]
        self.assertEqual(stats["welded_vertices"], 2)
        self.assertEqual(stats["removed_degenerate_faces"], 1)
        self.assertEqual(stats["removed_duplicate_faces"], 1)
        self.assertGreater(stats["reoriented_faces"], 0)
        self.assertEqual((stats["closed_boundary_loops"], stats["added_cap_faces"]), (1, 4))
        open_mesh = repair_triangular_mesh(vertices, triangles, close_holes=False)
        self.assertFalse(open_mesh["after_topology"]["closed"])
        self.assertTrue(open_mesh["after_topology"]["consistent_winding"])
        self.assertEqual(open_mesh["repair_stats"]["added_cap_faces"], 0)

    def test_inside_out_closed_shell_is_flipped(self):
        mesh = loft_geological_sections([SQUARE, raised(SQUARE)])
        flipped = [face[::-1] for face in mesh["triangles"]]
        repaired = repair_triangular_mesh(mesh["vertices"], flipped)
        self.assertEqual(repaired["before_topology"]["signed_volume_m3"], -12)
        self.assert_closed(repaired["after_topology"], 12)
        self.assertEqual(repaired["repair_stats"]["reversed_closed_shells"], 1)


class CoreMcpTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        workspace = TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        self.root = Path(workspace.name)

    async def operation(self, agent, op_id, arguments, key):
        reply = await agent.call_tool("surpac_operation_run",
                                      dict(op_id=op_id, arguments=arguments, idempotency_key=key))
        self.assertFalse(reply.isError, reply.structuredContent)
        return reply.structuredContent["result"]

    async def test_solid_operations_on_unchanged_core_surface(self):
        agent = AgentMCP(self.root, profile="core")
        first = _tool_catalog(await agent.list_tools())
        second = _tool_catalog(await agent.list_tools())
        metrics = _core_metrics(first, second)
        self.assertEqual((metrics["status"], metrics["tool_count"], metrics["compact_bytes"],
                          metrics["output_schema_count"]), ("PASS", 20, 21209, 20))
        discovery = await agent.call_tool("surpac_discover", {"group": "solid"})
        self.assertEqual({op["op_id"] for op in discovery.structuredContent["operations"]},
                         {"solid.inspect_topology@1", "solid.loft_sections@1", "solid.repair_mesh@1"})
        loft = await self.operation(agent, "solid.loft_sections@1", dict(sections=[SQUARE, raised(SQUARE)]), "loft")
        self.assertTrue(loft["topology"]["valid"])
        result = await self.operation(agent, "solid.repair_mesh@1",
                                      dict(vertices=loft["vertices"], triangles=loft["triangles"][:-1]), "repair")
        self.assertTrue(result["after_topology"]["valid"])
        self.assertEqual(result["after_topology"]["signed_volume_m3"], 12)

    def synthetic_share(self):
        share = self.root / "share"
        (share / "etc").mkdir(parents=True)
        forms = share / "resource/forms"
        forms.mkdir(parents=True)
        return share, forms

    @staticmethod
    def write_catalogue(share, rows):
        raw = "".join(f'"_FUNCTION.{command}._FORM.frm{number}.0._FIELD.distance" "2"\n'
                      for command, number in rows).encode()
        (share / "etc/sysdefaults.ssi").write_bytes(raw)
        return raw

    @staticmethod
    def write_form(forms, number, *, extra="", field="distance", guarded=False, widget="GuidoField"):
        body = f'GuidoForm frm{number} {{\n {widget} {field} {{\n -label "Distance"\n -default 2\n {extra}\n }}\n}}\n'
        (forms / f"{number}.tcl").write_text(f"if {{1}} {{\n{body}}}\n" if guarded else body, encoding="utf-8")

    def test_discovery_requires_unique_safe_literal_context_and_pins_source(self):
        share, forms = self.synthetic_share()
        rows = [("LITERAL FORM", 101), ("AMBIGUOUS ONE", 102), ("AMBIGUOUS TWO", 102),
                ("VENDOR QUARANTINED", 103), ("OPAQUE CALLBACK", 104), ("RUNTIME FORM", 105),
                ("SENSITIVE FORM", 106), ("UNRESOLVED DEPENDENCY", 107), ("UNKNOWN WIDGET", 108),
                ("MISSING FILE", 109), ("SYSTEM CONFIG", 110), ("ISSUED FORM", 111),
                ("CHARGING PARAMETERS", 112)]
        raw = self.write_catalogue(share, rows)
        for number in (101, 102, 103, 110, 112):
            self.write_form(forms, number)
        self.write_form(forms, 104, extra='-action {puts opaque}')
        self.write_form(forms, 105, guarded=True)
        self.write_form(forms, 106, field="secret_setting")
        self.write_form(forms, 107, extra='-dependency {$unknown}')
        self.write_form(forms, 108, widget="GuidoUnknownWidget")
        self.write_form(forms, 111, extra='source $dynamic')
        firewall = Mock()
        firewall.match.side_effect = lambda _, args: [True] if args["function_name"] == "VENDOR QUARANTINED" else []
        proofs = discover_verified_form_associations(share, forms, firewall=firewall)
        proof, = proofs
        self.assertEqual((proof.document_id, proof.form_id, proof.command),
                         ("Forms/101.tcl", "frm101", "LITERAL FORM"))
        self.assertEqual(proof.evidence_ref, f"sysdefaults.ssi@sha256:{sha256(raw).hexdigest()[:16]}")
        compiler = FormCompiler(forms, associations=proofs)
        self.assertEqual(compiler.compile(proof.document_id)["tier"], FormTier.UNATTENDED_SUBMITTABLE)
        self.write_form(forms, 101, extra="-command {return}")
        self.assertEqual(compiler.compile(proof.document_id)["tier"], FormTier.VALIDATABLE)

    async def test_automatic_association_cache_and_explicit_configuration(self):
        share, forms = self.synthetic_share()
        self.write_form(forms, 101)
        self.write_catalogue(share, [("LITERAL FORM", 101)])
        arguments = {"document_id": "Forms/101.tcl"}
        with (patch("surpac_bridge.runtime.surpac_share", return_value=share),
              patch("phase2_mcp.discover_verified_form_associations",
                    wraps=discover_verified_form_associations) as discover):
            agent = AgentMCP(self.root, profile="core")
            self.assertEqual(discover.call_count, 0)
            for k in ("first", "second"):
                result = await self.operation(agent, "forms.compile@1", arguments, k)
                self.assertEqual(result["tier"], FormTier.UNATTENDED_SUBMITTABLE)
            self.assertEqual(discover.call_count, 1)
            for config in (Phase2Configuration(forms_dir=forms), Phase2Configuration(form_associations=())):
                explicit = AgentMCP(self.root, profile="core", phase2=config)
                result = await self.operation(explicit, "forms.compile@1", arguments, "explicit")
                self.assertEqual(result["tier"], FormTier.VALIDATABLE)
            self.assertEqual(discover.call_count, 1)
            self.write_catalogue(share, [("LITERAL FORM", 101), ("SHARED FORM", 101)])
            changed = await self.operation(agent, "forms.compile@1", arguments, "changed-catalogue")
            self.assertEqual(changed["tier"], FormTier.VALIDATABLE)
            self.assertEqual(discover.call_count, 2)

    @unittest.skipUnless(SURPAC_INSTALL.is_dir(), "E:/Surpac is not installed")
    async def test_installed_forms_promote_through_real_mcp_route(self):
        share = SURPAC_INSTALL / "share"
        proofs = await asyncio.to_thread(discover_verified_form_associations, share, share / "resource/forms")
        self.assertNotIn("CHARGING PARAMETERS", {proof.command for proof in proofs})
        agent = AgentMCP(self.root, profile="core")
        promoted = 0
        # The test workspace is temporary. Use the real installed share for
        # discovery while keeping the test agent's workspace isolated.
        with patch("surpac_bridge.runtime.surpac_share", return_value=share):
            for i, document in enumerate(sorted({proof.document_id for proof in proofs})):
                result = await self.operation(agent, "forms.compile@1", dict(document_id=document), f"installed-{i}")
                promoted += result["tier"] == FormTier.UNATTENDED_SUBMITTABLE
        self.assertGreaterEqual(promoted, 100)
        print(f"Installed Surpac forms promoted over core MCP: {promoted}/{len(proofs)} certificates")


class PqVerificationTests(unittest.TestCase):
    def setUp(self):
        workspace = TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        root = Path(workspace.name)
        self.bundle, self.attestation_path, self.trusted_path = (root / name for name in
                                                               ("bundle", "attestation.json", "trusted.json"))
        seal = build_pq_protocol_bundle(ROOT, self.bundle)
        self.keys = {key: Ed25519PrivateKey.generate() for key in ("cp-key", "reviewer-key")}
        self.write_trust()
        self.attestation = dict(
            protocol_sha256=seal["artifact_sha256"]["protocol.json"],
            sha256sums_sha256=seal["seal_sha256"],
            task_results={f"PQ-{n:02d}": {"pass": True} for n in range(1, 6)},
            competent_person=dict(license_id="CP-01", key_id="cp-key", signed_at="2026-11-27T12:00:00Z"),
            independent_reviewer=dict(license_id="REV-01", key_id="reviewer-key",
                                      signed_at="2026-11-27T19:00:00+01:00"),
        )

    def write_trust(self):
        trusted = {key: b64encode(value.public_key().public_bytes_raw()).decode() for key, value in self.keys.items()}
        self.trusted_path.write_text(json.dumps(trusted), encoding="utf-8")

    def signed(self, attestation):
        unsigned = deepcopy(attestation)
        for role in ("competent_person", "independent_reviewer"):
            unsigned[role].pop("signature_b64", None)
        payload = json.dumps(unsigned, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
                             allow_nan=False).encode("utf-8")
        self.assertEqual(payload, canonical_attestation_payload(attestation))
        for role in ("competent_person", "independent_reviewer"):
            signer = attestation[role]
            signer["signature_b64"] = b64encode(self.keys[signer["key_id"]].sign(payload)).decode()
        return attestation

    def report(self, attestation):
        self.attestation_path.write_text(json.dumps(attestation), encoding="utf-8")
        return verify_pq_submission(self.bundle, self.attestation_path, self.trusted_path)

    def assert_rejected(self, report, defect):
        self.assertEqual((report["status"], report["exit_code"]), (NOT_CERTIFIED, 1), report)
        self.assertTrue(any(defect in text for text in report["defects"]), report)

    def cli(self):
        return subprocess.run([sys.executable, "-B", str(ROOT / "tools/verify_pq_submission.py"),
                               "--bundle", str(self.bundle), "--attestation", str(self.attestation_path),
                               "--trusted-keys", str(self.trusted_path), "--json"],
                              capture_output=True, text=True, encoding="utf-8", timeout=20)

    def test_dual_signature_and_cli_exit_codes(self):
        signed = self.signed(self.attestation)
        self.assertEqual(self.report(signed), dict(status=CERTIFIED, defects=[], exit_code=0))
        passed = self.cli()
        self.assertEqual(passed.returncode, 0, passed.stderr)
        self.assertEqual(json.loads(passed.stdout)["status"], CERTIFIED)
        signed["independent_reviewer"].pop("signature_b64")
        self.assert_rejected(self.report(signed), "independent_reviewer Ed25519")
        failed = self.cli()
        self.assertEqual(failed.returncode, 1, failed.stderr)
        self.assert_rejected(json.loads(failed.stdout), "independent_reviewer Ed25519")

    def test_rejects_tampered_bundle_and_resealed_bundle(self):
        signed = self.signed(self.attestation)
        markdown = self.bundle / "protocol.md"
        markdown.write_bytes(markdown.read_bytes() + b"Modified after signing.\n")
        self.assert_rejected(self.report(signed), "protocol.md SHA-256 differs")
        seal = self.bundle / "SHA256SUMS"
        updated = "".join(f"{sha256((self.bundle / name).read_bytes()).hexdigest()}  {name}\n"
                          for name in ("protocol.json", "protocol.md")).encode("ascii")
        seal.write_bytes(updated)
        self.assert_rejected(self.report(signed), "Attestation sha256sums_sha256")
        signed["sha256sums_sha256"] = sha256(updated).hexdigest()
        self.assert_rejected(self.report(signed), "competent_person Ed25519")

    def test_rejects_unsigned_or_non_independent_signoffs_and_unpassed_tasks(self):
        signed = self.signed(deepcopy(self.attestation))
        self.assert_rejected(self.report(self.attestation), "Ed25519 signature")
        signed.pop("independent_reviewer")
        self.assert_rejected(self.report(signed), "independent_reviewer is missing")
        for field, value, defect in (("license_id", "cp-01", "distinct license IDs"),
                                     ("key_id", "cp-key", "distinct key IDs"),
                                     ("signed_at", "2026-11-27T19:00:00", "with a timezone")):
            with self.subTest(field=field):
                candidate = deepcopy(self.attestation)
                candidate["independent_reviewer"][field] = value
                self.assert_rejected(self.report(self.signed(candidate)), defect)
        self.keys["alias-key"] = self.keys["cp-key"]
        self.write_trust()
        candidate = deepcopy(self.attestation)
        candidate["independent_reviewer"]["key_id"] = "alias-key"
        self.assert_rejected(self.report(self.signed(candidate)), "distinct Ed25519 public keys")
        candidate = deepcopy(self.attestation)
        candidate["task_results"]["PQ-03"]["pass"] = 1
        self.assert_rejected(self.report(self.signed(candidate)), "PQ-03 requires pass=true")

    def test_rejects_missing_blank_and_duplicate_evidence(self):
        signed = self.signed(self.attestation)
        self.assertEqual(self.report(signed)["status"], CERTIFIED)
        (self.bundle / "protocol.md").unlink()
        self.assert_rejected(self.report(signed), "protocol.md is missing")
        (self.bundle / "protocol.md").write_bytes(b" \n")
        self.assert_rejected(self.report(signed), "protocol.md is blank")
        sums = self.bundle / "SHA256SUMS"
        sums.write_bytes(sums.read_bytes() + sums.read_bytes().splitlines(keepends=True)[0])
        self.assert_rejected(self.report(signed), "duplicate entry")
        self.attestation_path.write_text('{"protocol_sha256": "x", "protocol_sha256": "y"}', encoding="utf-8")
        self.assert_rejected(verify_pq_submission(self.bundle, self.attestation_path, self.trusted_path),
                             "Attestation must be a nonempty JSON object with unique keys")


if __name__ == "__main__":
    unittest.main()
