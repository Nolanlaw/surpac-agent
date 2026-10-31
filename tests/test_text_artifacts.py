import hashlib
from pathlib import Path
import tempfile
import unittest
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "tools")]

from surpac_bridge.text_artifacts import read_text_artifact


class TextArtifactTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        (self.root / "runs").mkdir()

    def put(self, data, name="report.csv"):
        (self.root / "runs" / name).write_bytes(data)
        return "runs/" + name, hashlib.sha256(data).hexdigest()

    def test_utf8_and_character_pagination_preserve_every_character(self):
        text = "品位,单位\n2.5,源单位\n"
        artifact, digest = self.put(text.encode("utf8"))
        first = read_text_artifact(self.root, artifact, digest, max_chars=5)
        second = read_text_artifact(self.root, artifact, digest, offset=first["next_offset"])
        self.assertEqual(first["content"] + second["content"], text)
        self.assertEqual(first["sha256"], digest)
        self.assertFalse(first["complete"])
        self.assertTrue(second["complete"])
        self.assertIsNone(second["next_offset"])

    def test_explicit_legacy_chinese_encoding(self):
        text = "样品数目 : 120\r\n方差 : 14.490605\r\n"
        artifact, digest = self.put(text.encode("gb18030"))
        with self.assertRaisesRegex(ValueError, "encoding"):
            read_text_artifact(self.root, artifact, digest)
        result = read_text_artifact(self.root, artifact, digest, encoding="gb18030")
        self.assertEqual(result["content"], text)
        self.assertEqual(result["encoding"], "gb18030")

    def test_hash_mismatch_rejects_changed_file(self):
        artifact, digest = self.put(b"before")
        (self.root / artifact).write_bytes(b"after")
        with self.assertRaisesRegex(ValueError, "SHA256"):
            read_text_artifact(self.root, artifact, digest)

    def test_paths_reject_escape_absolute_streams_and_configuration(self):
        for path in ("runs/../private.txt", "../runs/x", "/runs/x", "C:/x", "runs/a:b", ".codex/config.toml", "runs/\x00x"):
            with self.subTest(path=path), self.assertRaises(ValueError):
                read_text_artifact(self.root, path, "0" * 64)

    def test_utf8_bom_and_empty_file(self):
        artifact, digest = self.put(b"\xef\xbb\xbfhello")
        self.assertEqual(read_text_artifact(self.root, artifact, digest)["content"], "hello")
        artifact, digest = self.put("中文".encode("utf-16"), "utf16.not")
        self.assertEqual(read_text_artifact(self.root, artifact, digest, encoding="utf-16")["content"], "中文")
        artifact, digest = self.put(b"", "empty.not")
        result = read_text_artifact(self.root, artifact, digest)
        self.assertEqual(result["content"], "")
        self.assertTrue(result["complete"])

    def test_binary_and_bad_encoding_are_not_replacement_text(self):
        for data in (b"a\x00b", b"\x1f\x8bnot-text", b"MZ\x90\x00", b"bad\xffutf8"):
            with self.subTest(data=data):
                artifact, digest = self.put(data)
                with self.assertRaises(ValueError):
                    read_text_artifact(self.root, artifact, digest)

    def test_bounds_and_encoding_are_validated(self):
        artifact, digest = self.put(b"hello")
        for options in (dict(offset=-1), dict(offset=6), dict(offset=True), dict(max_chars=0),
                        dict(max_chars=32001), dict(max_chars=True), dict(encoding="auto")):
            with self.subTest(options=options), self.assertRaises(ValueError):
                read_text_artifact(self.root, artifact, digest, **options)

    def test_large_file_rejected_before_unbounded_read(self):
        artifact, digest = self.put(b"x" * (8 * 1024 * 1024 + 1))
        with self.assertRaisesRegex(ValueError, "8 MiB"):
            read_text_artifact(self.root, artifact, digest)

    def test_resolved_symlink_escape_rejected(self):
        outside = self.root / "outside.txt"
        outside.write_text("outside", encoding="utf8")
        link = self.root / "runs/link.txt"
        try:
            link.symlink_to(outside)
        except OSError as exc:
            self.skipTest(f"Symlink unavailable on this test host: {exc}")
        with self.assertRaisesRegex(ValueError, "boundary"):
            read_text_artifact(self.root, "runs/link.txt", hashlib.sha256(b"outside").hexdigest())


class TextArtifactMcpTests(unittest.IsolatedAsyncioTestCase):
    async def test_mcp_exposes_and_reads_source_bound_chinese_text(self):
        import json
        from mcp.server.fastmcp import FastMCP
        from native_capture_mcp import register
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "runs").mkdir()
            raw = "样品数目 : 120\r\n".encode("gb18030")
            (root / "runs/report.csv").write_bytes(raw)
            mcp = FastMCP("test-artifact-read")
            register(mcp, root, None)
            tools = {tool.name: tool for tool in await mcp.list_tools()}
            self.assertIn("surpac_read_text_artifact", tools)
            result = await mcp.call_tool("surpac_read_text_artifact", {"params": {
                "artifact": "runs/report.csv", "expected_sha256": hashlib.sha256(raw).hexdigest(),
                "encoding": "gb18030"}})
            blocks = result[0] if isinstance(result, tuple) else result
            payload = json.loads(next(block.text for block in blocks if block.type == "text"))
            self.assertEqual(payload["content"], "样品数目 : 120\r\n")
            self.assertEqual(payload["sha256"], hashlib.sha256(raw).hexdigest())
