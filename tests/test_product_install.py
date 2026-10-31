"""Tests for standard-library-only product bundle builder and installer.

Exercises:
1. Bundle building from source manifest and runtime directory.
2. Rejection of directory escape ('..'), symlinks, and forbidden private/log/data files.
3. Deterministic ZIP archive creation.
4. Clean installation into target directories with Chinese characters and spaces.
5. Refusal when target directory already exists.
6. Refusal when bundle is tampered (hash mismatch).
7. Validation of explicit absolute surpac2.exe binding.
8. Diagnostics with doctor (healthy, tampered files, missing files, external prerequisites).
9. Safe updates preserving unowned user files.
10. Update refusal when owned files are modified by user.
11. Transactional update rollback on partial failure.
12. Safe removal preserving user data, refusing edited code, and retaining locked files.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch

PROJECT_ROOT = Path(__file__).resolve().parents[1]
TOOLS_DIR = PROJECT_ROOT / "tools"
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

from build_product_bundle import build_bundle, sha256_file, main as builder_main
from product_install import doctor, install, remove, update, main as installer_main


class TestProductBundleAndInstall(unittest.TestCase):
    @unittest.skipUnless(os.name == "nt", "Windows directory-sharing behavior")
    def test_install_recovers_from_transient_directory_access_denied(self):
        bundle = self.base / "bundle_retry"
        build_bundle(self.src_root, self.manifest_file, self.rt_dir, bundle, "0.4.8")
        native = self.base / "surpac2.exe"
        native.write_text("nonexecuted application fixture", encoding="utf8")
        target = self.base / "installed_retry"
        actual_replace = os.replace
        attempts = []

        def transient_then_replace(source, destination):
            attempts.append((source, destination))
            if len(attempts) == 1:
                error = PermissionError("temporary sharing conflict")
                error.winerror = 5
                raise error
            return actual_replace(source, destination)

        with patch("product_install.os.replace", side_effect=transient_then_replace):
            result = install(bundle, target, native)
        self.assertEqual(len(attempts), 2)
        self.assertEqual(result["status"], "INSTALLED")
        self.assertTrue((target / "installed_manifest.json").is_file())

    @unittest.skipUnless(os.name == "nt", "Windows directory-sharing behavior")
    def test_install_does_not_retry_if_another_writer_created_target(self):
        bundle = self.base / "bundle_race"
        build_bundle(self.src_root, self.manifest_file, self.rt_dir, bundle, "0.4.8")
        native = self.base / "surpac2.exe"
        native.write_text("nonexecuted application fixture", encoding="utf8")
        target = self.base / "occupied_during_install"
        attempts = []

        def target_appears(source, destination):
            attempts.append((source, destination))
            target.mkdir()
            (target / "customer.txt").write_text("keep", encoding="utf8")
            error = PermissionError("target appeared")
            error.winerror = 5
            raise error

        with patch("product_install.os.replace", side_effect=target_appears):
            with self.assertRaises(PermissionError):
                install(bundle, target, native)
        self.assertEqual(len(attempts), 1)
        self.assertEqual((target / "customer.txt").read_text(encoding="utf8"), "keep")

    @unittest.skipUnless(os.name == "nt", "Windows directory-sharing behavior")
    def test_bundle_build_recovers_from_transient_directory_access_denied(self):
        target = self.base / "bundle_retry_build"
        actual_replace = os.replace
        attempts = []

        def transient_then_replace(source, destination):
            attempts.append((source, destination))
            if len(attempts) == 1:
                error = PermissionError("temporary sharing conflict")
                error.winerror = 5
                raise error
            return actual_replace(source, destination)

        with patch("build_product_bundle.os.replace", side_effect=transient_then_replace):
            result = build_bundle(self.src_root, self.manifest_file, self.rt_dir, target, "0.4.8")
        self.assertEqual(len(attempts), 2)
        self.assertEqual(result["status"], "BUILT")
        self.assertTrue((target / "bundle_manifest.json").is_file())

    def test_native_first_release_keeps_gui_optional_on_install_and_update(self):
        for name in ('agent_mcp.py', 'isolated_mcp.py'):
            (self.src_root / 'tools' / name).write_text('# nonexecuted entry fixture', encoding='utf8')
            self.manifest_data.append('tools/' + name)
        self.manifest_file.write_text(json.dumps(self.manifest_data), encoding='utf8')
        bundle = self.base / 'native_bundle'
        build_bundle(source_root=self.src_root, source_manifest=self.manifest_file, runtime_dir=self.rt_dir,
                     output_dir=bundle, version='0.3.6')
        native = self.base / 'surpac2.exe'
        native.write_text('nonexecuted binding fixture', encoding='utf8')
        target = self.base / 'native_install'
        install(bundle=bundle, target=target, surpac_executable=native)
        update(bundle=bundle, root=target)
        for relative in ('mcp.json', '.mcp.json', 'dsh.cordis.patch.yml', 'codex.config.toml', '.codex/config.toml.snippet'):
            self.assertIn('agent_mcp.py', (target / relative).read_text(encoding='utf8'))
        self.assertFalse((target / 'executor.local.json').exists())

    def test_isolated_release_install_and_update_route_every_generated_host_config_to_controller(self):
        (self.src_root / 'tools/isolated_mcp.py').write_text('# isolated controller', encoding='utf8')
        self.manifest_data.append('tools/isolated_mcp.py')
        self.manifest_file.write_text(json.dumps(self.manifest_data), encoding='utf8')
        output = self.base / 'isolated_bundle'
        build_bundle(source_root=self.src_root, source_manifest=self.manifest_file, runtime_dir=self.rt_dir,
                     output_dir=output, version='0.3.5')
        target = self.base / 'isolated_install'
        native = self.base / 'original' / 'surpac2.exe'
        native.parent.mkdir()
        native.write_text('nonexecuted test application', encoding='utf8')
        install(bundle=output, target=target, surpac_executable=native)
        for relative in ('mcp.json', '.mcp.json', 'dsh.cordis.patch.yml', 'codex.config.toml', '.codex/config.toml.snippet'):
            self.assertIn('isolated_mcp.py', (target / relative).read_text(encoding='utf8'))
        private = target / 'executor.local.json'
        private.write_text('customer private configuration', encoding='utf8')
        update(bundle=output, root=target)
        self.assertEqual(private.read_text(encoding='utf8'), 'customer private configuration')
        self.assertIn('isolated_mcp.py', (target / 'mcp.json').read_text(encoding='utf8'))

    def setUp(self):
        tmp_dir = PROJECT_ROOT / ".tmp_test"
        tmp_dir.mkdir(parents=True, exist_ok=True)
        self.test_dir = tempfile.TemporaryDirectory(dir=tmp_dir, prefix="test_product_", ignore_cleanup_errors=True)
        self.base = Path(self.test_dir.name).resolve()

        # Set up a mock source tree
        self.src_root = self.base / "src_root"
        self.src_root.mkdir()
        (self.src_root / "src").mkdir()
        (self.src_root / "src" / "core.py").write_text("print('core')\n", encoding="utf-8")
        (self.src_root / "tools").mkdir()
        (self.src_root / "tools" / "mcp_server.py").write_text("print('mcp_server')\n", encoding="utf-8")
        (self.src_root / "tools" / "product_install.py").write_text("print('installer')\n", encoding="utf-8")

        # Set up a mock runtime
        self.rt_dir = self.base / "mock_runtime"
        self.rt_dir.mkdir()
        (self.rt_dir / "python.exe").write_text("fake_python_binary\n", encoding="utf-8")
        (self.rt_dir / "python313.dll").write_text("fake_dll\n", encoding="utf-8")
        (self.rt_dir / "Lib").mkdir()
        (self.rt_dir / "Lib" / "site.py").write_text("print('site')\n", encoding="utf-8")

        # Default valid manifest
        self.manifest_file = self.base / "manifest.json"
        self.manifest_data = [
            "src/core.py",
            "tools/mcp_server.py",
            "tools/product_install.py",
        ]
        self.manifest_file.write_text(json.dumps(self.manifest_data), encoding="utf-8")

    def tearDown(self):
        try:
            self.test_dir.cleanup()
        except Exception:
            pass

    def test_build_bundle_normal_and_deterministic_zip(self):
        out_dir = self.base / "bundle_out"
        zip_file = self.base / "bundle.zip"

        res = build_bundle(
            source_root=self.src_root,
            source_manifest=self.manifest_file,
            runtime_dir=self.rt_dir,
            output_dir=out_dir,
            version="1.0.0",
            create_zip=True,
            zip_path=zip_file,
        )

        self.assertEqual(res["status"], "BUILT")
        self.assertEqual(res["version"], "1.0.0")
        self.assertTrue((out_dir / "application" / "src" / "core.py").is_file())
        self.assertTrue((out_dir / "runtime" / "python.exe").is_file())
        self.assertTrue((out_dir / "Install.ps1").is_file())
        self.assertTrue((out_dir / "bundle_manifest.json").is_file())
        self.assertTrue(zip_file.is_file())

        # Verify deterministic zip: build again into another dir and zip
        out_dir2 = self.base / "bundle_out2"
        zip_file2 = self.base / "bundle2.zip"
        res2 = build_bundle(
            source_root=self.src_root,
            source_manifest=self.manifest_file,
            runtime_dir=self.rt_dir,
            output_dir=out_dir2,
            version="1.0.0",
            create_zip=True,
            zip_path=zip_file2,
        )
        self.assertEqual(sha256_file(zip_file), sha256_file(zip_file2))

    def test_builder_rejects_escape_and_symlinks(self):
        out_dir = self.base / "bundle_fail"

        # 1. Directory escape traversal
        escape_manifest = self.base / "escape.json"
        escape_manifest.write_text(json.dumps(["../outside.txt"]), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "traversal"):
            build_bundle(
                source_root=self.src_root,
                source_manifest=escape_manifest,
                runtime_dir=self.rt_dir,
                output_dir=out_dir,
                version="1.0.0",
            )

        # 2. Symlink rejection
        target_file = self.src_root / "src" / "core.py"
        link_file = self.src_root / "src" / "symlink.py"
        try:
            link_file.symlink_to(target_file)
            symlink_created = True
        except (OSError, NotImplementedError):
            symlink_created = False

        if symlink_created:
            sym_manifest = self.base / "sym.json"
            sym_manifest.write_text(json.dumps(["src/symlink.py"]), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "Symlinks are rejected"):
                build_bundle(
                    source_root=self.src_root,
                    source_manifest=sym_manifest,
                    runtime_dir=self.rt_dir,
                    output_dir=out_dir,
                    version="1.0.0",
                )

    def test_builder_rejects_forbidden_files(self):
        forbidden_cases = [
            "runtime.local.json",
            "executor.local.json",
            "execution.local.json",
            "bootstrap.request.json",
            "binding.local.json",
            "test.log",
            "data.str",
            "surpac2.exe",
        ]
        out_dir = self.base / "bundle_forbidden"
        for name in forbidden_cases:
            bad_manifest = self.base / f"bad_{name}.json"
            bad_manifest.write_text(json.dumps([f"src/{name}"]), encoding="utf-8")
            (self.src_root / "src" / name).write_text("data", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "Forbidden"):
                build_bundle(
                    source_root=self.src_root,
                    source_manifest=bad_manifest,
                    runtime_dir=self.rt_dir,
                    output_dir=out_dir,
                    version="1.0.0",
                )

    def test_install_normal_with_chinese_and_spaces(self):
        bundle_dir = self.base / "bundle_ok"
        build_bundle(
            source_root=self.src_root,
            source_manifest=self.manifest_file,
            runtime_dir=self.rt_dir,
            output_dir=bundle_dir,
            version="0.2.9",
        )

        # Target with Chinese characters and spaces
        target_dir = self.base / "安装 目录 space 2026" / "产品 实例"
        surpac_exe = self.base / "GEOVIA Surpac" / "x64" / "bin" / "surpac2.exe"
        surpac_exe.parent.mkdir(parents=True, exist_ok=True)
        surpac_exe.write_text("surpac", encoding="utf-8")

        res = install(
            bundle=bundle_dir,
            target=target_dir,
            surpac_executable=surpac_exe,
        )

        self.assertEqual(res["status"], "INSTALLED")
        self.assertEqual(res["bundle_version"], "0.2.9")

        # Check application files flattened to root
        self.assertTrue((target_dir / "src" / "core.py").is_file())
        self.assertTrue((target_dir / "tools" / "mcp_server.py").is_file())

        # Check runtime directory
        self.assertTrue((target_dir / "runtime" / "python.exe").is_file())

        # Check runtime.local.json
        rt_json = target_dir / "runtime.local.json"
        self.assertTrue(rt_json.is_file())
        rt_data = json.loads(rt_json.read_text(encoding="utf-8"))
        self.assertEqual(rt_data["schema"], "surpac-runtime/v1")
        self.assertEqual(rt_data["scientific_python"], "runtime/python.exe")
        self.assertEqual(rt_data["surpac_executable"], str(surpac_exe.resolve()))

        # Check mcp.json
        mcp_json = target_dir / "mcp.json"
        self.assertTrue(mcp_json.is_file())
        mcp_data = json.loads(mcp_json.read_text(encoding="utf-8"))
        self.assertIn("surpac-agent", mcp_data["mcpServers"])
        self.assertEqual(mcp_data["mcpServers"]["surpac-agent"]["command"], str(target_dir / "runtime/python.exe"))
        self.assertEqual(mcp_data["mcpServers"]["surpac-agent"]["cwd"], str(target_dir))

        # Check dsh.cordis.patch.yml
        dsh_patch = target_dir / "dsh.cordis.patch.yml"
        self.assertTrue(dsh_patch.is_file())
        dsh_data = json.loads(dsh_patch.read_text(encoding="utf-8"))
        self.assertEqual(dsh_data[0]["insert"][0]["config"]["command"], str(target_dir / "runtime/python.exe"))
        self.assertEqual(dsh_data[0]["insert"][0]["config"]["cwd"], str(target_dir))

        # Check codex.config.toml
        codex_toml = target_dir / "codex.config.toml"
        self.assertTrue(codex_toml.is_file())
        toml_content = codex_toml.read_text(encoding="utf-8")
        self.assertIn("[mcp_servers.surpac]", toml_content)
        self.assertIn((target_dir / "runtime/python.exe").as_posix(), toml_content)

        # Check installed_manifest.json
        inst_manifest = target_dir / "installed_manifest.json"
        self.assertTrue(inst_manifest.is_file())
        inst_data = json.loads(inst_manifest.read_text(encoding="utf-8"))
        self.assertEqual(inst_data["bundle_version"], "0.2.9")

    def test_install_refuses_existing_target(self):
        bundle_dir = self.base / "bundle_ok"
        build_bundle(
            source_root=self.src_root,
            source_manifest=self.manifest_file,
            runtime_dir=self.rt_dir,
            output_dir=bundle_dir,
            version="0.2.9",
        )

        existing_target = self.base / "already_exists"
        existing_target.mkdir()
        surpac_exe = self.base / "surpac2.exe"
        surpac_exe.write_text("surpac", encoding="utf-8")

        with self.assertRaises(FileExistsError):
            install(
                bundle=bundle_dir,
                target=existing_target,
                surpac_executable=surpac_exe,
            )

    def test_install_refuses_tampered_bundle(self):
        bundle_dir = self.base / "bundle_tamper"
        build_bundle(
            source_root=self.src_root,
            source_manifest=self.manifest_file,
            runtime_dir=self.rt_dir,
            output_dir=bundle_dir,
            version="0.2.9",
        )

        # Tamper one byte in application file
        tampered_file = bundle_dir / "application" / "src" / "core.py"
        tampered_file.write_text("corrupted content\n", encoding="utf-8")

        target_dir = self.base / "target_should_not_exist"
        surpac_exe = self.base / "surpac2.exe"
        surpac_exe.write_text("surpac", encoding="utf-8")

        with self.assertRaisesRegex(ValueError, "tampered"):
            install(
                bundle=bundle_dir,
                target=target_dir,
                surpac_executable=surpac_exe,
            )
        self.assertFalse(target_dir.exists())

    def test_install_validates_surpac_executable(self):
        bundle_dir = self.base / "bundle_ok"
        build_bundle(
            source_root=self.src_root,
            source_manifest=self.manifest_file,
            runtime_dir=self.rt_dir,
            output_dir=bundle_dir,
            version="0.2.9",
        )

        # Relative path
        with self.assertRaisesRegex(ValueError, "surpac2.exe"):
            install(
                bundle=bundle_dir,
                target=self.base / "target_bad_surpac",
                surpac_executable="relative/surpac2.exe",
            )

        # Absolute path but wrong binary name
        with self.assertRaisesRegex(ValueError, "surpac2.exe"):
            install(
                bundle=bundle_dir,
                target=self.base / "target_bad_surpac2",
                surpac_executable=self.base / "other.exe",
            )

    def test_doctor_healthy_and_tampered(self):
        bundle_dir = self.base / "bundle_ok"
        build_bundle(
            source_root=self.src_root,
            source_manifest=self.manifest_file,
            runtime_dir=self.rt_dir,
            output_dir=bundle_dir,
            version="0.2.9",
        )

        target_dir = self.base / "target_doctor"
        surpac_exe = self.base / "surpac2.exe"
        surpac_exe.write_text("surpac", encoding="utf-8")

        install(
            bundle=bundle_dir,
            target=target_dir,
            surpac_executable=surpac_exe,
        )

        # Initial doctor check
        res = doctor(root=target_dir)
        self.assertIn(res["status"], ("HEALTHY", "HEALTHY_WITH_EXTERNAL_PREREQUISITES", "WARNING_INTERPRETER"))
        self.assertEqual(res["bindings"]["status"], "VALID")
        self.assertEqual(len(res["tampered_files"]), 0)
        self.assertEqual(len(res["missing_files"]), 0)

        # Tamper an owned file
        (target_dir / "src" / "core.py").write_text("tampered text", encoding="utf-8")
        res_tampered = doctor(root=target_dir)
        self.assertEqual(res_tampered["status"], "UNHEALTHY")
        self.assertEqual(len(res_tampered["tampered_files"]), 1)
        self.assertEqual(res_tampered["tampered_files"][0]["path"], "src/core.py")

        # Delete an owned file
        (target_dir / "tools" / "mcp_server.py").unlink()
        res_missing = doctor(root=target_dir)
        self.assertEqual(res_missing["status"], "UNHEALTHY")
        self.assertIn("tools/mcp_server.py", res_missing["missing_files"])

    def test_update_preserves_unowned_data_and_updates_owned(self):
        # Build bundle v1
        bundle_v1 = self.base / "bundle_v1"
        build_bundle(
            source_root=self.src_root,
            source_manifest=self.manifest_file,
            runtime_dir=self.rt_dir,
            output_dir=bundle_v1,
            version="1.0.0",
        )

        target_dir = self.base / "target_update"
        surpac_exe = self.base / "surpac2.exe"
        surpac_exe.write_text("surpac", encoding="utf-8")
        install(bundle=bundle_v1, target=target_dir, surpac_executable=surpac_exe)

        # User creates unowned data in target
        user_dir = target_dir / "user_data"
        user_dir.mkdir()
        user_file = user_dir / "my_drillholes.csv"
        user_file.write_text("hole_id,x,y,z\nDH01,100,200,300\n", encoding="utf-8")

        # Prepare source for bundle v2
        (self.src_root / "src" / "core.py").write_text("print('core v2')\n", encoding="utf-8")
        (self.src_root / "src" / "new_feature.py").write_text("print('new')\n", encoding="utf-8")
        manifest_v2_file = self.base / "manifest_v2.json"
        manifest_v2_data = [
            "src/core.py",
            "src/new_feature.py",
            "tools/mcp_server.py",
            "tools/product_install.py",
        ]
        manifest_v2_file.write_text(json.dumps(manifest_v2_data), encoding="utf-8")

        bundle_v2 = self.base / "bundle_v2"
        build_bundle(
            source_root=self.src_root,
            source_manifest=manifest_v2_file,
            runtime_dir=self.rt_dir,
            output_dir=bundle_v2,
            version="1.1.0",
        )

        # Run update
        res = update(bundle=bundle_v2, root=target_dir)
        self.assertEqual(res["status"], "UPDATED")
        self.assertEqual(res["new_version"], "1.1.0")

        # Verify owned files updated
        self.assertEqual((target_dir / "src" / "core.py").read_text("utf-8"), "print('core v2')\n")
        self.assertTrue((target_dir / "src" / "new_feature.py").is_file())

        # Verify unowned user data is preserved untouched!
        self.assertTrue(user_file.is_file())
        self.assertEqual(user_file.read_text("utf-8"), "hole_id,x,y,z\nDH01,100,200,300\n")

        # Verify surpac_executable preserved in runtime.local.json
        rt_json = json.loads((target_dir / "runtime.local.json").read_text("utf-8"))
        self.assertEqual(rt_json["surpac_executable"], str(surpac_exe.resolve()))

    def test_update_refuses_modified_owned_file(self):
        bundle_v1 = self.base / "bundle_v1"
        build_bundle(
            source_root=self.src_root,
            source_manifest=self.manifest_file,
            runtime_dir=self.rt_dir,
            output_dir=bundle_v1,
            version="1.0.0",
        )

        target_dir = self.base / "target_update_refuse"
        surpac_exe = self.base / "surpac2.exe"
        surpac_exe.write_text("surpac", encoding="utf-8")
        install(bundle=bundle_v1, target=target_dir, surpac_executable=surpac_exe)

        # User modifies an owned file
        (target_dir / "src" / "core.py").write_text("user customized code", encoding="utf-8")

        bundle_v2 = self.base / "bundle_v2"
        build_bundle(
            source_root=self.src_root,
            source_manifest=self.manifest_file,
            runtime_dir=self.rt_dir,
            output_dir=bundle_v2,
            version="1.1.0",
        )

        with self.assertRaisesRegex(ValueError, "modified by user"):
            update(bundle=bundle_v2, root=target_dir)

        # Verify user file not overwritten
        self.assertEqual((target_dir / "src" / "core.py").read_text("utf-8"), "user customized code")

    def test_update_does_not_back_up_identical_locked_runtime(self):
        bundle = self.base / "bundle_small_update"
        build_bundle(self.src_root, self.manifest_file, self.rt_dir, bundle, "1.0.0")
        native = self.base / "surpac2.exe"
        native.write_text("nonexecuted fixture", encoding="utf8")
        target = self.base / "small_update"
        install(bundle, target, native)
        (self.src_root / "src/core.py").write_text("changed\n", encoding="utf8")
        incoming = self.base / "incoming_small"
        build_bundle(self.src_root, self.manifest_file, self.rt_dir, incoming, "1.1.0")
        original_copy = shutil.copy2
        backed_up = []

        def copy_without_runtime_backup(source, destination, *args, **kwargs):
            dest = Path(destination)
            if any(part.startswith(".update_backup_") for part in dest.parts):
                backed_up.append(Path(source).relative_to(target).as_posix())
                if "runtime" in dest.parts:
                    raise PermissionError("unchanged runtime must not be backed up")
            return original_copy(source, destination, *args, **kwargs)

        with patch("product_install.shutil.copy2", side_effect=copy_without_runtime_backup):
            result = update(incoming, target)
        self.assertEqual(result["status"], "UPDATED")
        self.assertIn("src/core.py", backed_up)
        self.assertIn("installed_manifest.json", backed_up)
        self.assertNotIn("tools/mcp_server.py", backed_up)
        self.assertEqual((target / "src/core.py").read_text("utf8"), "changed\n")

    def test_update_rolls_back_partial_new_file(self):
        bundle = self.base / "bundle_rollback_delta"
        build_bundle(self.src_root, self.manifest_file, self.rt_dir, bundle, "1.0.0")
        native = self.base / "surpac2.exe"
        native.write_text("nonexecuted fixture", encoding="utf8")
        target = self.base / "rollback_delta"
        install(bundle, target, native)
        old_manifest = (target / "installed_manifest.json").read_bytes()
        original_core = (target / "src/core.py").read_bytes()
        (target / "customer.csv").write_text("keep\n", encoding="utf8")
        (self.src_root / "src/new_feature.py").write_text("new\n", encoding="utf8")
        self.manifest_file.write_text(json.dumps([
            "src/new_feature.py", "tools/mcp_server.py", "tools/product_install.py"
        ]), encoding="utf8")
        incoming = self.base / "incoming_rollback_delta"
        build_bundle(self.src_root, self.manifest_file, self.rt_dir, incoming, "1.1.0")
        original_copy = shutil.copy2

        def partial_new_file(source, destination, *args, **kwargs):
            if Path(destination) == target / "src/new_feature.py":
                Path(destination).write_bytes(b"partial")
                raise OSError("interrupted new-file copy")
            return original_copy(source, destination, *args, **kwargs)

        with patch("product_install.shutil.copy2", side_effect=partial_new_file):
            with self.assertRaisesRegex(OSError, "interrupted new-file copy"):
                update(incoming, target)
        self.assertFalse((target / "src/new_feature.py").exists())
        self.assertEqual((target / "src/core.py").read_bytes(), original_core)
        self.assertEqual((target / "installed_manifest.json").read_bytes(), old_manifest)
        self.assertEqual((target / "customer.csv").read_text("utf8"), "keep\n")

    def test_update_restores_removed_file_after_config_failure(self):
        bundle = self.base / "bundle_removed_rollback"
        build_bundle(self.src_root, self.manifest_file, self.rt_dir, bundle, "1.0.0")
        native = self.base / "surpac2.exe"
        native.write_text("nonexecuted fixture", encoding="utf8")
        target = self.base / "removed_rollback"
        install(bundle, target, native)
        core_bytes = (target / "src/core.py").read_bytes()
        manifest_bytes = (target / "installed_manifest.json").read_bytes()
        (self.src_root / "src/new_feature.py").write_text("new\n", encoding="utf8")
        self.manifest_file.write_text(json.dumps([
            "src/new_feature.py", "tools/mcp_server.py", "tools/product_install.py"
        ]), encoding="utf8")
        incoming = self.base / "incoming_removed_rollback"
        build_bundle(self.src_root, self.manifest_file, self.rt_dir, incoming, "1.1.0")

        def config_failure(*args, **kwargs):
            self.assertFalse((target / "src/core.py").exists())
            self.assertTrue((target / "src/new_feature.py").is_file())
            raise RuntimeError("config generation failed after file updates")

        with patch("product_install._generate_target_configs", side_effect=config_failure):
            with self.assertRaisesRegex(RuntimeError, "config generation failed"):
                update(incoming, target)
        self.assertEqual((target / "src/core.py").read_bytes(), core_bytes)
        self.assertEqual((target / "installed_manifest.json").read_bytes(), manifest_bytes)
        self.assertFalse((target / "src/new_feature.py").exists())

    def test_update_rollback_on_failure(self):
        bundle_v1 = self.base / "bundle_v1"
        build_bundle(
            source_root=self.src_root,
            source_manifest=self.manifest_file,
            runtime_dir=self.rt_dir,
            output_dir=bundle_v1,
            version="1.0.0",
        )

        target_dir = self.base / "target_rollback"
        surpac_exe = self.base / "surpac2.exe"
        surpac_exe.write_text("surpac", encoding="utf-8")
        install(bundle=bundle_v1, target=target_dir, surpac_executable=surpac_exe)

        original_core = (target_dir / "src" / "core.py").read_text("utf-8")

        # Bundle v2 with a valid bundle, but we mock failure during copy
        (self.src_root / "src/core.py").write_text("changed for rollback\n", encoding="utf8")
        bundle_v2 = self.base / "bundle_v2"
        build_bundle(
            source_root=self.src_root,
            source_manifest=self.manifest_file,
            runtime_dir=self.rt_dir,
            output_dir=bundle_v2,
            version="1.1.0",
        )

        # Cause failure by replacing a target file with a directory during update or monkeypatch
        def fail_copy(src, dst):
            if "core.py" in str(dst):
                raise RuntimeError("Simulated failure during copy")
            shutil.copy2_orig(src, dst)

        shutil.copy2_orig = shutil.copy2
        try:
            shutil.copy2 = fail_copy
            with self.assertRaisesRegex(RuntimeError, "Simulated failure"):
                update(bundle=bundle_v2, root=target_dir)
        finally:
            shutil.copy2 = shutil.copy2_orig

        # Original core.py must be restored!
        self.assertEqual((target_dir / "src" / "core.py").read_text("utf-8"), original_core)

    def test_remove_preserves_user_data_and_refuses_modified_owned(self):
        bundle_dir = self.base / "bundle_rm"
        build_bundle(
            source_root=self.src_root,
            source_manifest=self.manifest_file,
            runtime_dir=self.rt_dir,
            output_dir=bundle_dir,
            version="1.0.0",
        )

        target_dir = self.base / "target_remove"
        surpac_exe = self.base / "surpac2.exe"
        surpac_exe.write_text("surpac", encoding="utf-8")
        install(bundle=bundle_dir, target=target_dir, surpac_executable=surpac_exe)

        # Add user data file
        user_file = target_dir / "user_notes" / "todo.txt"
        user_file.parent.mkdir()
        user_file.write_text("keep this file\n", encoding="utf-8")

        # 1. User modifies an owned file -> remove refuses
        (target_dir / "src" / "core.py").write_text("modified", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "modified"):
            remove(root=target_dir)

        # Revert modification so it matches original hash
        (target_dir / "src" / "core.py").write_text("print('core')\n", encoding="utf-8")

        # 2. Run remove
        res = remove(root=target_dir)
        self.assertEqual(res["status"], "REMOVED")

        # Owned files and generated files deleted
        self.assertFalse((target_dir / "src" / "core.py").exists())
        self.assertFalse((target_dir / "runtime.local.json").exists())
        self.assertFalse((target_dir / "mcp.json").exists())
        self.assertFalse((target_dir / "installed_manifest.json").exists())

        # User file and user directory are preserved!
        self.assertTrue(user_file.is_file())
        self.assertEqual(user_file.read_text("utf-8"), "keep this file\n")
        self.assertTrue(target_dir.is_dir())

    def test_remove_retains_locked_file(self):
        bundle_dir = self.base / "bundle_rm_lock"
        build_bundle(
            source_root=self.src_root,
            source_manifest=self.manifest_file,
            runtime_dir=self.rt_dir,
            output_dir=bundle_dir,
            version="1.0.0",
        )

        target_dir = self.base / "target_remove_locked"
        surpac_exe = self.base / "surpac2.exe"
        surpac_exe.write_text("surpac", encoding="utf-8")
        install(bundle=bundle_dir, target=target_dir, surpac_executable=surpac_exe)

        # Lock a file by holding an open file handle on Windows
        locked_path = target_dir / "runtime" / "python.exe"
        f_handle = open(locked_path, "r+b")
        try:
            res = remove(root=target_dir)
            # Should report retained locked files without crashing
            self.assertIn(res["status"], ("REMOVED", "PARTIALLY_REMOVED_LOCKED_FILES"))
            if sys.platform == "win32":
                self.assertTrue(res["locked_count"] >= 1)
                self.assertTrue(locked_path.is_file())
                self.assertIn("locked_files_explanation", res)
        finally:
            f_handle.close()

    def test_cli_workflow(self):
        bundle_dir = self.base / "bundle_cli"
        surpac_exe = self.base / "surpac2.exe"
        surpac_exe.write_text("surpac", encoding="utf-8")
        target_dir = self.base / "target_cli"

        # 1. Builder CLI
        code = builder_main([
            "--source-root", str(self.src_root),
            "--source-manifest", str(self.manifest_file),
            "--runtime-dir", str(self.rt_dir),
            "--output-dir", str(bundle_dir),
            "--version", "1.5.0",
            "--zip",
        ])
        self.assertEqual(code, 0)
        self.assertTrue((bundle_dir / "bundle_manifest.json").is_file())
        self.assertTrue((bundle_dir.parent / "surpac-companion-1.5.0-bundle.zip").is_file())

        # 2. Installer CLI: install
        code = installer_main([
            "install",
            "--bundle", str(bundle_dir),
            "--target", str(target_dir),
            "--surpac-executable", str(surpac_exe),
        ])
        self.assertEqual(code, 0)
        self.assertTrue((target_dir / "installed_manifest.json").is_file())

        # 3. Installer CLI: doctor
        code = installer_main([
            "doctor",
            "--root", str(target_dir),
            "--json",
        ])
        self.assertIn(code, (0, 1))

        # 4. Installer CLI: remove
        code = installer_main([
            "remove",
            "--root", str(target_dir),
        ])
        self.assertEqual(code, 0)
        self.assertFalse(target_dir.exists())

    def test_builder_validates_semver(self):
        bad_versions = ["1.0", "v1.0.0", "latest", "1.0.0.0", "1.0.-1", "01.0.0"]
        out_dir = self.base / "bundle_bad_semver"
        for ver in bad_versions:
            with self.assertRaisesRegex(ValueError, "Semantic Version"):
                build_bundle(
                    source_root=self.src_root,
                    source_manifest=self.manifest_file,
                    runtime_dir=self.rt_dir,
                    output_dir=out_dir,
                    version=ver,
                )

    def test_builder_refuses_existing_or_nested_zip(self):
        out_dir = self.base / "bundle_zip_refusal"
        zip_file = self.base / "existing_archive.zip"
        zip_file.write_text("existing content", encoding="utf-8")

        # Refuses existing zip archive
        with self.assertRaises(FileExistsError):
            build_bundle(
                source_root=self.src_root,
                source_manifest=self.manifest_file,
                runtime_dir=self.rt_dir,
                output_dir=out_dir,
                version="1.0.0",
                create_zip=True,
                zip_path=zip_file,
            )

        # Refuses zip destination inside bundle output directory
        nested_zip = out_dir / "nested.zip"
        with self.assertRaisesRegex(ValueError, "cannot be inside"):
            build_bundle(
                source_root=self.src_root,
                source_manifest=self.manifest_file,
                runtime_dir=self.rt_dir,
                output_dir=out_dir,
                version="1.0.0",
                create_zip=True,
                zip_path=nested_zip,
            )

    def test_installer_validates_installed_manifest_schema(self):
        target_dir = self.base / "target_schema_test"
        target_dir.mkdir()
        manifest_file = target_dir / "installed_manifest.json"

        # Missing or wrong schema
        manifest_file.write_text(json.dumps({"schema": "wrong/v1", "files": [{"path": "a.py", "sha256": "0" * 64}]}), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "schema"):
            remove(root=target_dir)

        # file_count mismatch
        manifest_file.write_text(json.dumps({
            "schema": "surpac-installed/v1",
            "file_count": 5,
            "files": [{"path": "a.py", "sha256": "0" * 64}]
        }), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "file_count"):
            remove(root=target_dir)


if __name__ == "__main__":
    unittest.main()
