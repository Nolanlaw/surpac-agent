"""Comprehensive unit tests for image_artifacts module."""
from __future__ import annotations

import hashlib
import io
import os
from pathlib import Path
import shutil
import struct
import sys
import tempfile
import unittest
import zlib

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from PIL import Image
from surpac_bridge.image_artifacts import MAX_AXIS_PIXELS, MAX_FILE_BYTES, MAX_TOTAL_PIXELS, PNG_SIGNATURE, read_png


def _make_png_bytes(width: int = 16, height: int = 16, color: str = "red", mode: str = "RGB") -> bytes:
    """Helper to generate valid synthetic PNG bytes in memory."""
    img = Image.new(mode, (width, height), color)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class TestReadPngSuccess(unittest.TestCase):
    """Tests for valid PNG readback, metadata generation, and byte integrity."""

    def setUp(self) -> None:
        self.test_dir = tempfile.mkdtemp()
        self.root = Path(self.test_dir)
        self.runs_dir = self.root / "runs"
        self.deliverables_dir = self.root / "deliverables"
        self.runs_dir.mkdir(parents=True, exist_ok=True)
        self.deliverables_dir.mkdir(parents=True, exist_ok=True)

    def tearDown(self) -> None:
        shutil.rmtree(self.test_dir, ignore_errors=True)

    def test_valid_rgb_read_under_runs(self) -> None:
        png_bytes = _make_png_bytes(64, 32, "blue", "RGB")
        file_path = self.runs_dir / "test_image.png"
        file_path.write_bytes(png_bytes)
        expected_hash = _sha256_hex(png_bytes)

        meta, raw = read_png(self.root, "runs/test_image.png", expected_hash)

        self.assertIsInstance(meta, dict)
        self.assertIsInstance(raw, bytes)
        self.assertEqual(raw, png_bytes)
        self.assertEqual(meta["artifact"], "runs/test_image.png")
        self.assertEqual(meta["sha256"], expected_hash)
        self.assertEqual(meta["bytes"], len(png_bytes))
        self.assertEqual(meta["width"], 64)
        self.assertEqual(meta["height"], 32)
        self.assertEqual(meta["mime_type"], "image/png")

    def test_valid_rgba_read_under_deliverables(self) -> None:
        sub_dir = self.deliverables_dir / "reports" / "figures"
        sub_dir.mkdir(parents=True, exist_ok=True)
        png_bytes = _make_png_bytes(20, 20, (255, 0, 0, 128), "RGBA")
        file_path = sub_dir / "fig1.png"
        file_path.write_bytes(png_bytes)
        expected_hash = _sha256_hex(png_bytes)

        meta, raw = read_png(self.root, "deliverables/reports/figures/fig1.png", expected_hash)

        self.assertEqual(raw, png_bytes)
        self.assertEqual(meta["width"], 20)
        self.assertEqual(meta["height"], 20)
        self.assertEqual(meta["sha256"], expected_hash)
        self.assertEqual(meta["bytes"], len(png_bytes))
        self.assertEqual(meta["mime_type"], "image/png")

    def test_valid_grayscale_mode(self) -> None:
        png_bytes = _make_png_bytes(10, 10, 128, "L")
        file_path = self.runs_dir / "gray.png"
        file_path.write_bytes(png_bytes)
        expected_hash = _sha256_hex(png_bytes)

        meta, raw = read_png(self.root, "runs/gray.png", expected_hash)
        self.assertEqual(meta["width"], 10)
        self.assertEqual(meta["height"], 10)
        self.assertEqual(raw, png_bytes)

    def test_expected_sha256_case_insensitive(self) -> None:
        png_bytes = _make_png_bytes(8, 8, "green")
        file_path = self.runs_dir / "green.png"
        file_path.write_bytes(png_bytes)
        expected_hash = _sha256_hex(png_bytes)

        # Test with uppercase hex digest
        meta, raw = read_png(self.root, "runs/green.png", expected_hash.upper())
        self.assertEqual(meta["sha256"], expected_hash.lower())
        self.assertEqual(raw, png_bytes)

    def test_windows_backslash_artifact_normalization(self) -> None:
        png_bytes = _make_png_bytes(12, 12, "yellow")
        sub_dir = self.runs_dir / "sub"
        sub_dir.mkdir(parents=True, exist_ok=True)
        file_path = sub_dir / "yellow.png"
        file_path.write_bytes(png_bytes)
        expected_hash = _sha256_hex(png_bytes)

        meta, raw = read_png(self.root, r"runs\sub\yellow.png", expected_hash)
        self.assertEqual(raw, png_bytes)
        self.assertEqual(meta["width"], 12)
        self.assertEqual(meta["height"], 12)

    def test_sha_binds_actual_decoded_pixels(self) -> None:
        """Verify returned bytes decode to the exact pixel values without modification."""
        png_bytes = _make_png_bytes(4, 4, (12, 34, 56), "RGB")
        file_path = self.runs_dir / "pixels.png"
        file_path.write_bytes(png_bytes)
        expected_hash = _sha256_hex(png_bytes)

        meta, raw = read_png(self.root, "runs/pixels.png", expected_hash)
        with Image.open(io.BytesIO(raw)) as img:
            self.assertEqual(img.size, (4, 4))
            for x in range(4):
                for y in range(4):
                    self.assertEqual(img.getpixel((x, y)), (12, 34, 56))


class TestArgumentTypesAndFormatValidation(unittest.TestCase):
    """Tests for rejection of invalid argument types and malformed hashes."""

    def setUp(self) -> None:
        self.test_dir = tempfile.mkdtemp()
        self.root = Path(self.test_dir)
        (self.root / "runs").mkdir()

    def tearDown(self) -> None:
        shutil.rmtree(self.test_dir, ignore_errors=True)

    def test_root_invalid_types(self) -> None:
        valid_hash = "a" * 64
        with self.assertRaises(TypeError):
            read_png(str(self.root), "runs/test.png", valid_hash)  # type: ignore
        with self.assertRaises(TypeError):
            read_png(12345, "runs/test.png", valid_hash)  # type: ignore
        with self.assertRaises(TypeError):
            read_png(None, "runs/test.png", valid_hash)  # type: ignore

    def test_artifact_invalid_types(self) -> None:
        valid_hash = "b" * 64
        with self.assertRaises(TypeError):
            read_png(self.root, Path("runs/test.png"), valid_hash)  # type: ignore
        with self.assertRaises(TypeError):
            read_png(self.root, 42, valid_hash)  # type: ignore
        with self.assertRaises(TypeError):
            read_png(self.root, None, valid_hash)  # type: ignore
        with self.assertRaises(TypeError):
            read_png(self.root, True, valid_hash)  # type: ignore

    def test_expected_sha256_invalid_types(self) -> None:
        with self.assertRaises(TypeError):
            read_png(self.root, "runs/test.png", b"a" * 64)  # type: ignore
        with self.assertRaises(TypeError):
            read_png(self.root, "runs/test.png", 123456)  # type: ignore
        with self.assertRaises(TypeError):
            read_png(self.root, "runs/test.png", None)  # type: ignore
        with self.assertRaises(TypeError):
            read_png(self.root, "runs/test.png", False)  # type: ignore

    def test_expected_sha256_invalid_formats(self) -> None:
        # Length not 64
        with self.assertRaises(ValueError):
            read_png(self.root, "runs/test.png", "a" * 63)
        with self.assertRaises(ValueError):
            read_png(self.root, "runs/test.png", "a" * 65)
        with self.assertRaises(ValueError):
            read_png(self.root, "runs/test.png", "")
        # Non-hex characters
        with self.assertRaises(ValueError):
            read_png(self.root, "runs/test.png", "g" * 64)
        with self.assertRaises(ValueError):
            read_png(self.root, "runs/test.png", "z" * 64)


class TestPathSecurityAndTraversal(unittest.TestCase):
    """Tests for path traversal, absolute/drive paths, and junction escaping."""

    def setUp(self) -> None:
        self.test_dir = tempfile.mkdtemp()
        self.root = Path(self.test_dir)
        self.runs = self.root / "runs"
        self.deliverables = self.root / "deliverables"
        self.runs.mkdir()
        self.deliverables.mkdir()
        self.dummy_hash = "0" * 64

    def tearDown(self) -> None:
        shutil.rmtree(self.test_dir, ignore_errors=True)

    def test_empty_or_whitespace_artifact(self) -> None:
        with self.assertRaises(ValueError):
            read_png(self.root, "", self.dummy_hash)
        with self.assertRaises(ValueError):
            read_png(self.root, "   ", self.dummy_hash)

    def test_null_bytes_in_path(self) -> None:
        with self.assertRaises(ValueError):
            read_png(self.root, "runs/\x00evil.png", self.dummy_hash)

    def test_absolute_paths_rejected(self) -> None:
        with self.assertRaises(ValueError):
            read_png(self.root, "/runs/test.png", self.dummy_hash)
        with self.assertRaises(ValueError):
            read_png(self.root, "\\runs\\test.png", self.dummy_hash)
        with self.assertRaises(ValueError):
            read_png(self.root, "C:/runs/test.png", self.dummy_hash)
        with self.assertRaises(ValueError):
            read_png(self.root, "D:\\runs\\test.png", self.dummy_hash)

    def test_directory_traversal_rejected(self) -> None:
        with self.assertRaises(ValueError):
            read_png(self.root, "runs/../runs/foo.png", self.dummy_hash)
        with self.assertRaises(ValueError):
            read_png(self.root, "runs/../../foo.png", self.dummy_hash)
        with self.assertRaises(ValueError):
            read_png(self.root, "../deliverables/foo.png", self.dummy_hash)

    def test_disallowed_top_level_directory(self) -> None:
        with self.assertRaises(ValueError):
            read_png(self.root, "sources/foo.png", self.dummy_hash)
        with self.assertRaises(ValueError):
            read_png(self.root, "data/foo.png", self.dummy_hash)
        with self.assertRaises(ValueError):
            read_png(self.root, "foo.png", self.dummy_hash)

    def test_directory_only_without_filename(self) -> None:
        with self.assertRaises(ValueError):
            read_png(self.root, "runs", self.dummy_hash)
        with self.assertRaises(ValueError):
            read_png(self.root, "runs/", self.dummy_hash)
        with self.assertRaises(ValueError):
            read_png(self.root, "deliverables", self.dummy_hash)

    def test_non_png_extension_rejected(self) -> None:
        with self.assertRaises(ValueError):
            read_png(self.root, "runs/image.jpg", self.dummy_hash)
        with self.assertRaises(ValueError):
            read_png(self.root, "runs/image.txt", self.dummy_hash)
        with self.assertRaises(ValueError):
            read_png(self.root, "runs/image.png.bak", self.dummy_hash)

    def test_nonexistent_root_raises_not_found(self) -> None:
        non_existent = self.root / "does_not_exist"
        with self.assertRaises(FileNotFoundError):
            read_png(non_existent, "runs/image.png", self.dummy_hash)

    def test_root_is_a_file_raises_error(self) -> None:
        file_as_root = self.root / "file_root.txt"
        file_as_root.write_text("not a dir")
        with self.assertRaises(ValueError):
            read_png(file_as_root, "runs/image.png", self.dummy_hash)

    def test_nonexistent_artifact_file_raises_not_found(self) -> None:
        with self.assertRaises(FileNotFoundError):
            read_png(self.root, "runs/missing.png", self.dummy_hash)

    def test_artifact_is_directory_raises_error(self) -> None:
        sub = self.runs / "subdir.png"
        sub.mkdir()
        with self.assertRaises(ValueError):
            read_png(self.root, "runs/subdir.png", self.dummy_hash)

    def test_escaped_junction_rejected(self) -> None:
        """Verify that directory junctions pointing outside runs/ are rejected."""
        outside_dir = tempfile.mkdtemp()
        try:
            secret_png = Path(outside_dir) / "secret.png"
            png_bytes = _make_png_bytes(10, 10, "red")
            secret_png.write_bytes(png_bytes)
            secret_hash = _sha256_hex(png_bytes)

            junc_dir = self.runs / "linked"
            # Create native Windows directory junction
            try:
                import _winapi
                _winapi.CreateJunction(outside_dir, str(junc_dir))
            except (ImportError, OSError):
                self.skipTest("Windows junction creation not available in this test environment")

            with self.assertRaises(ValueError):
                read_png(self.root, "runs/linked/secret.png", secret_hash)
        finally:
            shutil.rmtree(outside_dir, ignore_errors=True)

    def test_top_level_runs_junction_cannot_redefine_the_project_boundary(self):
        import _winapi
        with tempfile.TemporaryDirectory(dir=self.root.parent) as outside_name:
            outside = Path(outside_name)
            data = _make_png_bytes()
            (outside / "outside.png").write_bytes(data)
            self.runs.rmdir()
            _winapi.CreateJunction(str(outside), str(self.runs))
            try:
                self.assertEqual(self.runs.resolve(), outside.resolve())
                with self.assertRaises(ValueError):
                    read_png(self.root, "runs/outside.png", _sha256_hex(data))
            finally:
                self.runs.rmdir()
                self.runs.mkdir()

    def test_nested_drive_or_alternate_stream_syntax_is_rejected_before_file_lookup(self):
        for artifact in ("runs/C:/image.png", "runs/file.png:stream.png"):
            with self.subTest(artifact=artifact), self.assertRaises(ValueError):
                read_png(self.root, artifact, self.dummy_hash)


class TestDriftAndHashMismatch(unittest.TestCase):
    """Tests for expected SHA256 mismatches and file mutation (drift) detection."""

    def setUp(self) -> None:
        self.test_dir = tempfile.mkdtemp()
        self.root = Path(self.test_dir)
        self.runs = self.root / "runs"
        self.runs.mkdir()

    def tearDown(self) -> None:
        shutil.rmtree(self.test_dir, ignore_errors=True)

    def test_sha256_mismatch_rejected(self) -> None:
        png_bytes = _make_png_bytes(8, 8, "white")
        file_path = self.runs / "white.png"
        file_path.write_bytes(png_bytes)
        wrong_hash = "f" * 64

        with self.assertRaises(ValueError) as ctx:
            read_png(self.root, "runs/white.png", wrong_hash)
        self.assertIn("SHA256 mismatch", str(ctx.exception))

    def test_drift_detected_when_file_mutated(self) -> None:
        """File modified on disk after hash was expected is caught and rejected."""
        png_bytes_v1 = _make_png_bytes(8, 8, "white")
        file_path = self.runs / "drift.png"
        file_path.write_bytes(png_bytes_v1)
        hash_v1 = _sha256_hex(png_bytes_v1)

        # Disk content mutates to version 2
        png_bytes_v2 = _make_png_bytes(8, 8, "black")
        file_path.write_bytes(png_bytes_v2)

        # Calling read_png with original expected hash v1 must fail
        with self.assertRaises(ValueError) as ctx:
            read_png(self.root, "runs/drift.png", hash_v1)
        self.assertIn("SHA256 mismatch", str(ctx.exception))

    def test_returned_payload_isolated_from_subsequent_file_mutation(self) -> None:
        """Original returned bytes are unchanged even if file on disk is deleted or changed."""
        png_bytes = _make_png_bytes(10, 10, "red")
        file_path = self.runs / "temp.png"
        file_path.write_bytes(png_bytes)
        expected_hash = _sha256_hex(png_bytes)

        meta, raw = read_png(self.root, "runs/temp.png", expected_hash)
        # Overwrite file on disk
        file_path.write_bytes(b"corrupted")

        # Returned bytes remain the original verified PNG
        self.assertEqual(raw, png_bytes)
        self.assertEqual(_sha256_hex(raw), expected_hash)


class TestSizeAndDimensionLimitsWithoutGiantAllocations(unittest.TestCase):
    """Tests for file size (>3MiB) and dimension limits (>4096 or >16M pixels)."""

    def setUp(self) -> None:
        self.test_dir = tempfile.mkdtemp()
        self.root = Path(self.test_dir)
        self.runs = self.root / "runs"
        self.runs.mkdir()
    def tearDown(self) -> None:
        shutil.rmtree(self.test_dir, ignore_errors=True)

    def test_file_size_exceeds_3mib_rejected(self) -> None:
        """Verify file >3MiB rejected without memory bloat using sparse write."""
        oversized_path = self.runs / "oversized.png"
        target_size = MAX_FILE_BYTES + 1  # 3,145,729 bytes
        # Write PNG signature at beginning and seek to end to create file
        with open(oversized_path, "wb") as f:
            f.write(PNG_SIGNATURE)
            f.seek(target_size - 1)
            f.write(b"\x00")

        self.assertEqual(oversized_path.stat().st_size, target_size)
        with open(oversized_path, "rb") as f:
            digest = hashlib.sha256(f.read()).hexdigest()

        with self.assertRaises(ValueError) as ctx:
            read_png(self.root, "runs/oversized.png", digest)
        self.assertIn("exceeds maximum limit of 3MiB", str(ctx.exception))

    def test_width_exceeds_4096_rejected_without_giant_allocation(self) -> None:
        """Crafted tiny PNG (<100 bytes) with IHDR width=4097 rejected immediately."""
        valid_data = bytearray(_make_png_bytes(10, 10, "red"))
        # Update IHDR width to 4097
        valid_data[16:20] = struct.pack(">I", 4097)
        # Recalculate IHDR CRC (chunk type + data: bytes 12..29)
        crc = zlib.crc32(valid_data[12:29]) & 0xFFFFFFFF
        valid_data[29:33] = struct.pack(">I", crc)
        crafted_bytes = bytes(valid_data)

        self.assertLess(len(crafted_bytes), 200)
        file_path = self.runs / "wide.png"
        file_path.write_bytes(crafted_bytes)
        digest = _sha256_hex(crafted_bytes)

        with self.assertRaises(ValueError) as ctx:
            read_png(self.root, "runs/wide.png", digest)
        self.assertIn("exceeds maximum axis limit of 4096", str(ctx.exception))

    def test_height_exceeds_4096_rejected_without_giant_allocation(self) -> None:
        """Crafted tiny PNG (<100 bytes) with IHDR height=4097 rejected immediately."""
        valid_data = bytearray(_make_png_bytes(10, 10, "blue"))
        # Update IHDR height to 4097
        valid_data[20:24] = struct.pack(">I", 4097)
        crc = zlib.crc32(valid_data[12:29]) & 0xFFFFFFFF
        valid_data[29:33] = struct.pack(">I", crc)
        crafted_bytes = bytes(valid_data)

        self.assertLess(len(crafted_bytes), 200)
        file_path = self.runs / "tall.png"
        file_path.write_bytes(crafted_bytes)
        digest = _sha256_hex(crafted_bytes)

        with self.assertRaises(ValueError) as ctx:
            read_png(self.root, "runs/tall.png", digest)
        self.assertIn("exceeds maximum axis limit of 4096", str(ctx.exception))

    def test_pixels_exceed_16m_rejected_without_giant_allocation(self) -> None:
        """Crafted tiny PNG (<100 bytes) with 4000x4001=16,004,000 pixels rejected immediately."""
        valid_data = bytearray(_make_png_bytes(10, 10, "green"))
        # Width 4000, Height 4001 (both <= 4096, but product > 16,000,000)
        valid_data[16:20] = struct.pack(">I", 4000)
        valid_data[20:24] = struct.pack(">I", 4001)
        crc = zlib.crc32(valid_data[12:29]) & 0xFFFFFFFF
        valid_data[29:33] = struct.pack(">I", crc)
        crafted_bytes = bytes(valid_data)

        self.assertLess(len(crafted_bytes), 200)
        file_path = self.runs / "giant_pixels.png"
        file_path.write_bytes(crafted_bytes)
        digest = _sha256_hex(crafted_bytes)

        with self.assertRaises(ValueError) as ctx:
            read_png(self.root, "runs/giant_pixels.png", digest)
        self.assertIn("exceeds maximum limit of 16000000", str(ctx.exception))

    def test_zero_dimension_rejected(self) -> None:
        valid_data = bytearray(_make_png_bytes(10, 10, "red"))
        valid_data[16:20] = struct.pack(">I", 0)  # Width 0
        crc = zlib.crc32(valid_data[12:29]) & 0xFFFFFFFF
        valid_data[29:33] = struct.pack(">I", crc)
        crafted_bytes = bytes(valid_data)

        file_path = self.runs / "zero_width.png"
        file_path.write_bytes(crafted_bytes)
        digest = _sha256_hex(crafted_bytes)

        with self.assertRaises(ValueError):
            read_png(self.root, "runs/zero_width.png", digest)


class TestMalformedAndCorruptedFormats(unittest.TestCase):
    """Tests for non-PNG formats, truncated files, corrupt chunks, and missing IEND."""

    def setUp(self) -> None:
        self.test_dir = tempfile.mkdtemp()
        self.root = Path(self.test_dir)
        self.runs = self.root / "runs"
        self.runs.mkdir()

    def tearDown(self) -> None:
        shutil.rmtree(self.test_dir, ignore_errors=True)

    def test_empty_file_rejected(self) -> None:
        file_path = self.runs / "empty.png"
        file_path.write_bytes(b"")
        digest = _sha256_hex(b"")

        with self.assertRaises(ValueError):
            read_png(self.root, "runs/empty.png", digest)

    def test_non_png_magic_signature_rejected(self) -> None:
        garbage = b"This is a text file masquerading as PNG."
        file_path = self.runs / "fake.png"
        file_path.write_bytes(garbage)
        digest = _sha256_hex(garbage)

        with self.assertRaises(ValueError) as ctx:
            read_png(self.root, "runs/fake.png", digest)
        self.assertIn("Invalid PNG signature", str(ctx.exception))

    def test_jpeg_named_png_rejected(self) -> None:
        # Generate real JPEG bytes
        img = Image.new("RGB", (16, 16), "blue")
        buf = io.BytesIO()
        img.save(buf, format="JPEG")
        jpeg_bytes = buf.getvalue()

        file_path = self.runs / "jpeg.png"
        file_path.write_bytes(jpeg_bytes)
        digest = _sha256_hex(jpeg_bytes)

        with self.assertRaises(ValueError) as ctx:
            read_png(self.root, "runs/jpeg.png", digest)
        self.assertIn("Invalid PNG signature", str(ctx.exception))

    def test_truncated_png_rejected(self) -> None:
        valid_data = _make_png_bytes(16, 16)
        truncated = valid_data[:len(valid_data) - 15]
        file_path = self.runs / "truncated.png"
        file_path.write_bytes(truncated)
        digest = _sha256_hex(truncated)

        with self.assertRaises(ValueError):
            read_png(self.root, "runs/truncated.png", digest)

    def test_corrupt_chunk_crc_rejected(self) -> None:
        valid_data = bytearray(_make_png_bytes(16, 16))
        # Corrupt CRC of IHDR chunk (bytes 29..33)
        valid_data[30] ^= 0xFF
        corrupt_bytes = bytes(valid_data)

        file_path = self.runs / "bad_crc.png"
        file_path.write_bytes(corrupt_bytes)
        digest = _sha256_hex(corrupt_bytes)

        with self.assertRaises(ValueError) as ctx:
            read_png(self.root, "runs/bad_crc.png", digest)
        self.assertIn("CRC mismatch", str(ctx.exception))

    def test_trailing_data_after_iend_rejected(self) -> None:
        valid_data = _make_png_bytes(16, 16)
        data_with_trailing = valid_data + b"\x00\x00TRAILER_GARBAGE\x00"
        file_path = self.runs / "trailing.png"
        file_path.write_bytes(data_with_trailing)
        digest = _sha256_hex(data_with_trailing)

        with self.assertRaises(ValueError) as ctx:
            read_png(self.root, "runs/trailing.png", digest)
        self.assertIn("trailing bytes found after IEND", str(ctx.exception))

    def test_missing_iend_chunk_rejected(self) -> None:
        valid_data = _make_png_bytes(16, 16)
        # Strip IEND chunk (last 12 bytes: 4 len + 4 'IEND' + 4 crc)
        without_iend = valid_data[:-12]
        file_path = self.runs / "no_iend.png"
        file_path.write_bytes(without_iend)
        digest = _sha256_hex(without_iend)

        with self.assertRaises(ValueError) as ctx:
            read_png(self.root, "runs/no_iend.png", digest)
        self.assertIn("missing IEND chunk", str(ctx.exception))

    def test_first_chunk_not_ihdr_rejected(self) -> None:
        valid_data = bytearray(_make_png_bytes(16, 16))
        # Replace 'IHDR' with 'IDAT' in chunk type
        valid_data[12:16] = b"IDAT"
        crc = zlib.crc32(valid_data[12:29]) & 0xFFFFFFFF
        valid_data[29:33] = struct.pack(">I", crc)
        file_path = self.runs / "bad_first_chunk.png"
        file_path.write_bytes(bytes(valid_data))
        digest = _sha256_hex(bytes(valid_data))

        with self.assertRaises(ValueError) as ctx:
            read_png(self.root, "runs/bad_first_chunk.png", digest)
        self.assertIn("first chunk must be IHDR", str(ctx.exception))

    def test_corrupted_idat_decompression_failure(self) -> None:
        valid_data = bytearray(_make_png_bytes(32, 32, "purple"))
        # Find IDAT chunk
        idat_idx = valid_data.find(b"IDAT")
        self.assertNotEqual(idat_idx, -1)
        length = struct.unpack(">I", valid_data[idat_idx - 4:idat_idx])[0]
        # Corrupt data payload
        for i in range(idat_idx + 4, idat_idx + 4 + min(length, 8)):
            valid_data[i] = (valid_data[i] + 7) % 256
        # Recalculate CRC so chunk header check passes, but decompression fails
        crc = zlib.crc32(valid_data[idat_idx:idat_idx + 4 + length]) & 0xFFFFFFFF
        valid_data[idat_idx + 4 + length:idat_idx + 8 + length] = struct.pack(">I", crc)

        corrupt_bytes = bytes(valid_data)
        file_path = self.runs / "corrupt_idat.png"
        file_path.write_bytes(corrupt_bytes)
        digest = _sha256_hex(corrupt_bytes)

        with self.assertRaises(ValueError) as ctx:
            read_png(self.root, "runs/corrupt_idat.png", digest)
        self.assertTrue(
            "Pillow Image.verify failed" in str(ctx.exception)
            or "Pillow image decode validation failed" in str(ctx.exception)
        )


class TestAnimatedPngRejection(unittest.TestCase):
    """Tests for rejection of multi-frame animated PNGs (APNG)."""

    def setUp(self) -> None:
        self.test_dir = tempfile.mkdtemp()
        self.root = Path(self.test_dir)
        self.runs = self.root / "runs"
        self.runs.mkdir()

    def tearDown(self) -> None:
        shutil.rmtree(self.test_dir, ignore_errors=True)

    def test_pillow_generated_apng_rejected(self) -> None:
        frame1 = Image.new("RGB", (16, 16), "red")
        frame2 = Image.new("RGB", (16, 16), "blue")
        buf = io.BytesIO()
        frame1.save(buf, format="PNG", save_all=True, append_images=[frame2])
        apng_bytes = buf.getvalue()

        file_path = self.runs / "animated.png"
        file_path.write_bytes(apng_bytes)
        digest = _sha256_hex(apng_bytes)

        with self.assertRaises(ValueError) as ctx:
            read_png(self.root, "runs/animated.png", digest)
        self.assertIn("Animated PNG rejected", str(ctx.exception))

    def test_handcrafted_actl_chunk_rejected(self) -> None:
        """Verify explicit detection of acTL chunk even if single frame."""
        valid_data = bytearray(_make_png_bytes(10, 10))
        # Insert acTL chunk between IHDR and IDAT
        # IHDR ends at 8 + 4 + 4 + 13 + 4 = 33
        actl_data = struct.pack(">II", 2, 0)  # 2 frames, infinite loop
        actl_chunk = struct.pack(">I4s", 8, b"acTL") + actl_data
        actl_crc = zlib.crc32(b"acTL" + actl_data) & 0xFFFFFFFF
        actl_chunk += struct.pack(">I", actl_crc)

        apng_data = valid_data[:33] + actl_chunk + valid_data[33:]
        file_path = self.runs / "actl.png"
        file_path.write_bytes(apng_data)
        digest = _sha256_hex(apng_data)

        with self.assertRaises(ValueError) as ctx:
            read_png(self.root, "runs/actl.png", digest)
        self.assertIn("Animated PNG rejected", str(ctx.exception))

    def test_handcrafted_fctl_and_fdat_chunks_rejected(self) -> None:
        """Verify detection of fcTL and fdAT animation chunks."""
        valid_data = bytearray(_make_png_bytes(10, 10))
        for chunk_tag in (b"fcTL", b"fdAT"):
            chunk_payload = b"\x00" * 8
            chunk = struct.pack(">I4s", len(chunk_payload), chunk_tag) + chunk_payload
            crc = zlib.crc32(chunk_tag + chunk_payload) & 0xFFFFFFFF
            chunk += struct.pack(">I", crc)
            corrupt = valid_data[:33] + chunk + valid_data[33:]
            file_path = self.runs / f"{chunk_tag.decode('latin1')}.png"
            file_path.write_bytes(corrupt)
            digest = _sha256_hex(corrupt)
            with self.assertRaises(ValueError) as ctx:
                read_png(self.root, f"runs/{chunk_tag.decode('latin1')}.png", digest)
            self.assertIn("Animated PNG rejected", str(ctx.exception))


class TestNoGlobalSettingsMutation(unittest.TestCase):
    """Verify running read_png causes zero global configuration drift in Pillow."""

    def setUp(self) -> None:
        self.test_dir = tempfile.mkdtemp()
        self.root = Path(self.test_dir)
        self.runs = self.root / "runs"
        self.runs.mkdir()

    def tearDown(self) -> None:
        shutil.rmtree(self.test_dir, ignore_errors=True)

    def test_pillow_global_settings_unaltered(self) -> None:
        initial_max_pixels = Image.MAX_IMAGE_PIXELS
        png_bytes = _make_png_bytes(8, 8, "white")
        file_path = self.runs / "check_global.png"
        file_path.write_bytes(png_bytes)
        digest = _sha256_hex(png_bytes)

        read_png(self.root, "runs/check_global.png", digest)

        self.assertEqual(Image.MAX_IMAGE_PIXELS, initial_max_pixels)


if __name__ == "__main__":
    unittest.main()

