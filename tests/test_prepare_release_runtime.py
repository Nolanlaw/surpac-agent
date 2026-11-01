"""Distribution failures must stop before executing unverified payloads."""
import hashlib
import importlib.util
import io
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import zipfile

SOURCE = Path(__file__).resolve().parents[1] / "tools/prepare_release_runtime.py"
spec = importlib.util.spec_from_file_location("prepare_runtime", SOURCE)
runtime = importlib.util.module_from_spec(spec)
spec.loader.exec_module(runtime)


class ReleaseRuntimeTests(unittest.TestCase):
    def test_wrong_build_python_refuses_before_output_or_download(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(runtime.sys, "version_info", (3, 12)), patch.object(runtime.urllib.request, "urlopen") as download:
            target = Path(tmp) / "runtime"
            with self.assertRaisesRegex(RuntimeError, "CPython 3.13"):
                runtime.prepare(target)
            self.assertFalse(target.exists())
            download.assert_not_called()

    def test_changed_cached_archive_never_reaches_extraction_or_pip(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(runtime.sys, "version_info", (3, 13)), patch.object(runtime.subprocess, "run") as run:
            cache = Path(tmp) / "downloads"
            cache.mkdir()
            (cache / f"python-{runtime.VERSION}-embed-amd64.zip").write_bytes(b"not the pinned runtime")
            with self.assertRaisesRegex(ValueError, "changed"):
                runtime.prepare(Path(tmp) / "runtime")
            run.assert_not_called()

    def test_archive_traversal_refused_even_with_matching_digest(self):
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as out:
            out.writestr("../outside.txt", b"must not escape")
        raw = buffer.getvalue()
        with tempfile.TemporaryDirectory() as tmp, patch.object(runtime.sys, "version_info", (3, 13)), patch.object(runtime, "SHA256", hashlib.sha256(raw).hexdigest()), patch.object(runtime.urllib.request, "urlopen", return_value=io.BytesIO(raw)), patch.object(runtime.subprocess, "run") as run:
            with self.assertRaisesRegex(ValueError, "archive path"):
                runtime.prepare(Path(tmp) / "runtime")
            self.assertFalse((Path(tmp) / "outside.txt").exists())
            run.assert_not_called()

    def test_failed_hash_locked_install_is_not_marked_as_verified(self):
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as out:
            out.writestr("python.exe", b"synthetic test only")
        raw = buffer.getvalue()
        with tempfile.TemporaryDirectory() as tmp, patch.object(runtime.sys, "version_info", (3, 13)), patch.object(runtime, "SHA256", hashlib.sha256(raw).hexdigest()), patch.object(runtime.urllib.request, "urlopen", return_value=io.BytesIO(raw)), patch.object(runtime.subprocess, "run", return_value=SimpleNamespace(returncode=1, stdout="", stderr="hash mismatch")) as run:
            with self.assertRaisesRegex(RuntimeError, "wheel installation failed"):
                runtime.prepare(Path(tmp) / "runtime")
            self.assertEqual(run.call_count, 1)
            self.assertFalse((Path(tmp) / "runtime-build.json").exists())


if __name__ == "__main__":
    unittest.main()
