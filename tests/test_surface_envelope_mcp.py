"""A prepared mesh is bound to real inspection receipts, not arbitrary CSVs."""
import csv
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "tools"),
    str(ROOT / "runs/surface-envelope-implementation" / f"deps-cp{sys.version_info.major}{sys.version_info.minor}")]

from surface_envelope_mcp import EnvelopeInput, VerifyEnvelopeInput, prepare_envelope, verify_envelope
from surpac_bridge.session_commands import SessionCommands


class Sessions:
    def __init__(self, commands):
        self.commands = commands

    def get(self, session_id):
        if session_id != self.commands.session_id:
            raise ValueError("Wrong session")
        return self.commands


class SurfaceEnvelopeToolTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.commands = SessionCommands(self.root, "sp-envelope", self.no_native)
        self.sessions = Sessions(self.commands)
        self.a = self.inspection("a", [[0, 0, 100], [10, 0, 110], [0, 10, 100]])
        self.b = self.inspection("b", [[0, 0, 110], [10, 0, 100], [0, 10, 110]])
        self.arguments = dict(session_id="sp-envelope", command_id="prepare", surface_a=self.a,
            surface_b=self.b, operation="lower", coordinate_convention="LOCAL_METRE_XYZ",
            coverage="intersection")

    def no_native(self, *args):
        self.fail("Preparation must not run native code or claim to have created a DTM")

    def inspection(self, command_id, triangle):
        directory = self.commands.directory / command_id
        directory.mkdir()
        mesh = directory / "native-triangles.csv"
        with mesh.open("w", encoding="utf8", newline="") as stream:
            writer = csv.writer(stream)
            writer.writerow(["object_id", "trisolation_id", "triangle_id"] +
                [f"{axis}{i}" for i in range(3) for axis in "xyz"])
            writer.writerow([1, 1, 1] + [v for point in triangle for v in point])
        sha = hashlib.sha256(mesh.read_bytes()).hexdigest()
        (directory / "command.json").write_text(json.dumps(dict(command_id=command_id,
            session_id=self.commands.session_id, state="SUCCEEDED",
            intent=dict(action="inspect_mesh_copy"), inspection=dict(
                session_id=self.commands.session_id, native_reopen_verified=True,
                triangles_artifact=mesh.relative_to(self.root).as_posix(), triangles_sha256=sha))), encoding="utf8")
        return dict(inspection_command_id=command_id, expected_triangles_sha256=sha)

    def test_saved_obj_is_exact_and_repeated_id_reuses_only_unchanged_output(self):
        params = EnvelopeInput(**self.arguments)
        source = (self.commands.directory / "a/native-triangles.csv").read_bytes()
        result = prepare_envelope(params, self.root, self.sessions)
        envelope = result["envelope"]
        self.assertEqual(result["state"], "SUCCEEDED")
        self.assertFalse(envelope["native_output_verified"])
        self.assertEqual(envelope["next_native_function"], "OBJ TO DTM")
        self.assertEqual(envelope["next_stage_tool"], "surpac_session_stage_inputs")
        stage = envelope["next_stage_parameters"]
        self.assertEqual(stage["session_id"], params.session_id)
        self.assertEqual(stage["files"][0]["source_sha256"], envelope["sha256"]["envelope.obj"])
        native = envelope["next_native_parameters"]["forms"]["importWavefrontObj"]
        self.assertEqual(native["filename"], f"inputs-{stage['command_id']}/envelope.obj")
        self.assertEqual(native["outputfile"], f"{stage['command_id']}1.dtm")
        self.assertAlmostEqual(envelope["checks"]["output_area_m2"], 50.0)
        facts = json.loads((self.root / envelope["artifacts"]["envelope.json"]).read_text())
        obj = (self.root / envelope["artifacts"]["envelope.obj"]).read_text().splitlines()
        vertices = [[float(x) for x in line.split()[1:]] for line in obj if line.startswith("v ")]
        self.assertEqual(vertices, [point for tri in facts["triangles"] for point in tri])
        self.assertEqual(len([line for line in obj if line.startswith("f ")]), envelope["triangle_count"])
        self.assertEqual((self.commands.directory / "a/native-triangles.csv").read_bytes(), source)
        self.assertEqual(prepare_envelope(params, self.root, self.sessions), result)
        output = self.root / envelope["artifacts"]["envelope.obj"]
        output.write_text("modified", encoding="ascii")
        with self.assertRaisesRegex(ValueError, "artifact changed"):
            prepare_envelope(params, self.root, self.sessions)

    def test_changed_or_cross_session_snapshot_is_rejected_before_output(self):
        params = EnvelopeInput(**self.arguments)
        record = self.commands.directory / "a/command.json"
        facts = json.loads(record.read_text())
        facts["session_id"] = "another-session"
        record.write_text(json.dumps(facts))
        with self.assertRaisesRegex(ValueError, "matching session"):
            prepare_envelope(params, self.root, self.sessions)
        facts["session_id"] = self.commands.session_id
        record.write_text(json.dumps(facts))
        (self.commands.directory / "b/native-triangles.csv").write_text("changed")
        with self.assertRaisesRegex(ValueError, "SHA256 changed"):
            prepare_envelope(params, self.root, self.sessions)
        self.assertFalse((self.commands.directory / "prepare").exists())

    def test_existing_command_id_rejects_a_different_operation(self):
        prepare_envelope(EnvelopeInput(**self.arguments), self.root, self.sessions)
        with self.assertRaisesRegex(ValueError, "different input"):
            prepare_envelope(EnvelopeInput(**dict(self.arguments, operation="upper")), self.root, self.sessions)

    def test_schema_requires_explicit_metres_and_common_footprint(self):
        for change in [dict(coordinate_convention="unknown"), dict(coverage="union"),
                       dict(max_output_triangles=True), dict(tolerance_m=float("nan"))]:
            with self.assertRaises(ValueError):
                EnvelopeInput(**dict(self.arguments, **change))

    def test_native_verifier_binds_saved_pair_and_every_triangle(self):
        prepared = prepare_envelope(EnvelopeInput(**self.arguments), self.root, self.sessions)['envelope']
        geometry = json.loads((self.root / prepared['artifacts']['envelope.json']).read_text())['triangles']
        directory = self.commands.directory / 'native_inspect'
        directory.mkdir()
        mesh = directory / 'native-triangles.csv'
        with mesh.open('w', newline='', encoding='utf8') as stream:
            writer = csv.writer(stream)
            writer.writerow(['object_id','trisolation_id','triangle_id'] +
                [f'{axis}{i}' for i in range(3) for axis in 'xyz'])
            for i, triangle in enumerate(reversed(geometry)):
                writer.writerow([1,1,i+1] + [v for point in reversed(triangle) for v in point])
        source = self.root / 'runs/result1.dtm'
        source.write_bytes(b'Native pair fixture; this unit test does not execute Surpac')
        source.with_suffix('.str').write_bytes(b'Native vertices fixture')
        sha = hashlib.sha256(mesh.read_bytes()).hexdigest()
        record = dict(command_id='native_inspect', session_id=self.commands.session_id, state='SUCCEEDED',
            intent=dict(action='inspect_mesh_copy', source=str(source)),
            source_hashes={f.name:hashlib.sha256(f.read_bytes()).hexdigest() for f in (source, source.with_suffix('.str'))},
            inspection=dict(session_id=self.commands.session_id, native_reopen_verified=True,
                triangles_artifact=mesh.relative_to(self.root).as_posix(), triangles_sha256=sha))
        (directory / 'command.json').write_text(json.dumps(record))
        params = VerifyEnvelopeInput(session_id=self.commands.session_id, preparation_command_id='prepare',
            expected_envelope_sha256=prepared['sha256']['envelope.json'],
            native_mesh=dict(inspection_command_id='native_inspect', expected_triangles_sha256=sha))
        result = verify_envelope(params, self.root, self.sessions)
        self.assertEqual(result['state'], 'VERIFIED_NATIVE_SURFACE_ENVELOPE')
        self.assertTrue(result['native_save_and_reopen_verified'])
        source.with_suffix('.str').write_bytes(b'changed after inspection')
        with self.assertRaisesRegex(ValueError, 'changed since reopening'):
            verify_envelope(params, self.root, self.sessions)


if __name__ == "__main__":
    unittest.main()
