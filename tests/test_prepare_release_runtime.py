"""Distribution failures must stop before executing unverified payloads."""
import hashlib
import importlib.util
import io
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import call, patch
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


class SqliteDllUpgradeTests(unittest.TestCase):
    original_dll = b"synthetic SQLite 3.50.4"
    upgraded_dll = b"synthetic SQLite 3.54.1"

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.embedded_zip = self.zip_bytes({"python.exe": b"synthetic runtime", "sqlite3.dll": self.original_dll})
        self.sqlite_zip = self.zip_bytes({"sqlite3.dll": self.upgraded_dll, "sqlite3.def": b"synthetic exports"})
        self.enterContext(patch.object(runtime.sys, "version_info", (3, 13)))
        self.enterContext(patch.object(runtime, "SHA256", hashlib.sha256(self.embedded_zip).hexdigest()))
        self.enterContext(self.pin_sqlite_archive(self.sqlite_zip))
        self.download = self.enterContext(patch.object(runtime.urllib.request, "urlopen", side_effect=self.download_fixture))
        self.run = self.enterContext(patch.object(runtime.subprocess, "run"))

    @staticmethod
    def zip_bytes(members):
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as archive:
            for member, data in members.items():
                archive.writestr(member, data)
        return buffer.getvalue()

    @staticmethod
    def pin_sqlite_archive(raw):
        return patch.multiple(runtime, SQLITE_DLL_SHA256=hashlib.sha256(raw).hexdigest(),
                              SQLITE_DLL_SHA3_256=hashlib.sha3_256(raw).hexdigest())

    def download_fixture(self, url, *, timeout):
        return io.BytesIO({runtime.URL: self.embedded_zip, runtime.SQLITE_DLL_URL: self.sqlite_zip}[url])

    def assert_upgrade_rejected(self, target, message):
        with self.assertRaisesRegex(ValueError, message):
            runtime.prepare(target)
        self.assertEqual((target / "sqlite3.dll").read_bytes(), self.original_dll)
        self.assertFalse((target.parent / "runtime-build.json").exists())
        self.run.assert_not_called()

    def test_sqlite_dll_replaced_before_pip_and_recorded_in_receipt(self):
        target = self.root / "runtime"
        observed = dict(python="embedded 3.13", shapely="2.1", geos="3.13",
                        sqlite_version_info=[3, 54, 1])

        def run_after_upgrade(command, **kwargs):
            self.assertEqual((target / "sqlite3.dll").read_bytes(), self.upgraded_dll)
            if command[1:3] == ["-m", "pip"]:
                return SimpleNamespace(returncode=0, stdout="", stderr="")
            self.assertEqual(Path(command[0]), target / "python.exe")
            self.assertIn("cryptography", command[-1])
            self.assertIn("opentelemetry.sdk.trace", command[-1])
            return SimpleNamespace(returncode=0, stdout=json.dumps(observed), stderr="")

        self.run.side_effect = run_after_upgrade
        report = runtime.prepare(target)
        receipt = json.loads((self.root / "runtime-build.json").read_text(encoding="utf-8"))
        self.assertEqual(receipt, report)
        self.assertEqual(receipt["sqlite_version"], "3.54.1")
        self.assertIs(receipt["sqlite_wal_safe"], True)
        self.assertEqual(receipt["sqlite_dll_version"], "3.54.1")
        self.assertEqual(receipt["sqlite_dll_url"], runtime.SQLITE_DLL_URL)
        self.assertEqual(receipt["sqlite_dll_sha256"], hashlib.sha256(self.sqlite_zip).hexdigest())
        self.assertEqual(receipt["sqlite_dll_sha3_256"], hashlib.sha3_256(self.sqlite_zip).hexdigest())
        self.assertEqual((self.root / "downloads/sqlite-dll-win-x64-3540100.zip").read_bytes(), self.sqlite_zip)
        self.assertFalse((target / "sqlite3.def").exists())

        target = self.root / "runtime-from-cache"
        self.assertEqual(runtime.prepare(target), report)
        self.assertEqual(self.run.call_count, 4)
        self.assertEqual(self.download.call_args_list, [call(runtime.URL, timeout=60),
                                                        call(runtime.SQLITE_DLL_URL, timeout=60)])

    def test_each_sqlite_archive_hash_must_match_before_replacement(self):
        for field, message in (("SQLITE_DLL_SHA256", "SHA-256 mismatch"),
                               ("SQLITE_DLL_SHA3_256", "SHA3-256 mismatch")):
            target = self.root / field / "runtime"
            with self.subTest(field=field), patch.object(runtime, field, "0" * 64):
                self.assert_upgrade_rejected(target, message)
                self.assertFalse((target.parent / "downloads/sqlite-dll-win-x64-3540100.zip").exists())

    def test_sqlite_archive_paths_checked_before_replacement(self):
        for index, name in enumerate(("../outside.txt", "/outside.txt", r"folder\outside.txt", "C:outside.txt")):
            member = zipfile.ZipInfo(name)
            member.filename = name  # Preserve the raw archive spelling on Windows.
            self.sqlite_zip = self.zip_bytes({"sqlite3.dll": self.upgraded_dll, member: b"unsafe member"})
            target = self.root / str(index) / "runtime"
            with self.subTest(name=name), self.pin_sqlite_archive(self.sqlite_zip):
                self.assert_upgrade_rejected(target, "archive path")
                self.assertFalse((target.parent / "outside.txt").exists())

    def test_tampered_cached_sqlite_archive_rejected_without_redownloading(self):
        tampered = self.sqlite_zip + b"changed after caching"
        for index, (sha256, message) in enumerate((
                (runtime.SQLITE_DLL_SHA256, "SHA-256"),
                (hashlib.sha256(tampered).hexdigest(), "SHA3-256"))):
            target = self.root / str(index) / "runtime"
            cache = target.parent / "downloads"
            cache.mkdir(parents=True)
            (cache / "sqlite-dll-win-x64-3540100.zip").write_bytes(tampered)
            with self.subTest(digest=message), patch.object(runtime, "SQLITE_DLL_SHA256", sha256):
                self.assert_upgrade_rejected(target, f"Cached SQLite DLL archive {message} mismatch")
        self.assertEqual(self.download.call_args_list, [call(runtime.URL, timeout=60)] * 2)

    def test_sqlite_archive_must_contain_one_dll(self):
        for case, members in (
                ("missing", {"sqlite3.def": b"synthetic exports"}),
                ("duplicate", {"sqlite3.dll": self.upgraded_dll, "nested/SQLITE3.DLL": self.upgraded_dll})):
            self.sqlite_zip = self.zip_bytes(members)
            with self.subTest(case=case), self.pin_sqlite_archive(self.sqlite_zip):
                self.assert_upgrade_rejected(self.root / case / "runtime", r"exactly one sqlite3\.dll")

    def test_oversized_sqlite_archive_rejected_before_replacement(self):
        self.sqlite_zip = b"\0" * (10 * 1024 * 1024 + 1)
        self.assert_upgrade_rejected(self.root / "runtime", "exceeds 10 MiB")


if __name__ == "__main__":
    unittest.main()
