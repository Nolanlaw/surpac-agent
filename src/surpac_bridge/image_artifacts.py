"""Safe artifact reader for project image transport."""
from __future__ import annotations

import hashlib
import io
from pathlib import Path, PurePath
import struct
import zlib
from typing import Any, Tuple

MAX_FILE_BYTES: int = 3 * 1024 * 1024  # 3 MiB limit
MAX_AXIS_PIXELS: int = 4096            # Max width or height
MAX_TOTAL_PIXELS: int = 16_000_000     # 16 million pixels limit
PNG_SIGNATURE: bytes = b"\x89PNG\r\n\x1a\n"
ALLOWED_TOP_DIRS: tuple[str, ...] = ("runs", "deliverables")
ANIMATED_PNG_CHUNKS: frozenset[bytes] = frozenset({b"acTL", b"fcTL", b"fdAT"})


def read_png_transport(root: Path, artifact: str, expected_sha256: str) -> Tuple[dict[str, Any], bytes]:
    """Read selected bytes and validate path, hash, chunks, CRC and size limits.

    This internal transport stage does not decode pixels. Public image results
    must additionally pass read_png on the host before being forwarded.

    Args:
        root: Path to the project root directory.
        artifact: Relative path to the PNG artifact under runs/ or deliverables/.
        expected_sha256: 64-character hexadecimal SHA-256 digest of expected PNG bytes.

    Returns:
        tuple[dict, bytes]: (metadata, raw_bytes) where metadata contains:
            {artifact, sha256, bytes, width, height, mime_type}
        and raw_bytes is the unmodified original PNG byte payload.

    Raises:
        TypeError: If arguments have invalid types.
        ValueError: If path is unsafe/escaped, file is non-PNG, SHA mismatch,
                    file exceeds limits, data is malformed, or image is animated.
        FileNotFoundError: If root or artifact file does not exist.
    """
    # 1. Strict argument type validation
    if not isinstance(root, Path):
        raise TypeError(f"root must be a pathlib.Path instance, got {type(root).__name__}")
    if not isinstance(artifact, str) or isinstance(artifact, bool):
        raise TypeError(f"artifact must be a str, got {type(artifact).__name__}")
    if not isinstance(expected_sha256, str) or isinstance(expected_sha256, bool):
        raise TypeError(f"expected_sha256 must be a str, got {type(expected_sha256).__name__}")

    # 2. Validate expected SHA-256 format
    expected_clean = expected_sha256.strip().lower()
    if len(expected_clean) != 64 or not all(c in "0123456789abcdef" for c in expected_clean):
        raise ValueError(
            f"expected_sha256 must be a 64-character hexadecimal string, got '{expected_sha256}'"
        )

    # 3. Path safety validation
    if not artifact or not artifact.strip():
        raise ValueError("artifact path cannot be empty")
    if "\x00" in artifact:
        raise ValueError("artifact path contains null bytes")

    # Reject absolute paths, drive syntax, UNC paths
    if artifact.startswith(("/", "\\")) or (len(artifact) > 1 and artifact[1] == ":"):
        raise ValueError(f"artifact must be a relative path: '{artifact}'")

    norm_path = artifact.replace("\\", "/")
    if ":" in norm_path:
        raise ValueError("Drive and alternate-stream syntax is not an image artifact path")
    pure = PurePath(norm_path)
    if pure.is_absolute() or pure.drive or pure.root:
        raise ValueError(f"artifact must be a relative path without drive or root: '{artifact}'")

    parts = pure.parts
    if not parts or parts[0] not in ALLOWED_TOP_DIRS:
        raise ValueError(
            f"artifact must be located under project 'runs/' or 'deliverables/', got '{artifact}'"
        )
    if len(parts) < 2:
        raise ValueError(f"artifact must specify a file path under '{parts[0]}/', got '{artifact}'")
    if any(p in ("..", "") for p in parts):
        raise ValueError(f"Directory traversal not permitted: '{artifact}'")

    # Filename extension check
    if pure.suffix.lower() != ".png":
        raise ValueError(f"artifact must have a .png extension, got '{pure.suffix}'")

    # 4. Root existence and directory verification
    if not root.exists():
        raise FileNotFoundError(f"Project root does not exist: {root}")
    if not root.is_dir():
        raise ValueError(f"Project root is not a directory: {root}")

    root_resolved = root.resolve()
    allowed_top_dir = (root_resolved / parts[0]).resolve()
    if not allowed_top_dir.is_relative_to(root_resolved):
        raise ValueError("Artifact top-level directory escaped the project root")
    if not allowed_top_dir.exists():
        raise FileNotFoundError(f"Directory '{parts[0]}' does not exist under project root: {root}")

    target_path = root / pure
    if not target_path.exists():
        raise FileNotFoundError(f"Artifact not found: {target_path}")
    if not target_path.is_file():
        raise ValueError(f"Artifact is not a regular file: {target_path}")

    # Resolve symlinks / junctions and verify boundary containment
    target_resolved = target_path.resolve()
    try:
        if not target_resolved.is_relative_to(allowed_top_dir) or target_resolved == allowed_top_dir:
            raise ValueError(
                f"Artifact path escaped '{parts[0]}/' boundary: resolved to '{target_resolved}'"
            )
    except ValueError as exc:
        raise ValueError(
            f"Artifact path escaped '{parts[0]}/' boundary: resolved to '{target_resolved}'"
        ) from exc

    # 5. File size limits check before reading
    stat_info = target_resolved.stat()
    if stat_info.st_size > MAX_FILE_BYTES:
        raise ValueError(
            f"File size ({stat_info.st_size} bytes) exceeds maximum limit of 3MiB ({MAX_FILE_BYTES} bytes)"
        )
    if stat_info.st_size < len(PNG_SIGNATURE):
        raise ValueError("File is too small to be a valid PNG")

    # Read raw bytes once
    with target_resolved.open("rb") as stream:
        raw_bytes = stream.read(MAX_FILE_BYTES + 1)
    byte_count = len(raw_bytes)
    if byte_count > MAX_FILE_BYTES:
        raise ValueError(
            f"File size ({byte_count} bytes) exceeds maximum limit of 3MiB ({MAX_FILE_BYTES} bytes)"
        )

    # 6. PNG signature check
    if not raw_bytes.startswith(PNG_SIGNATURE):
        raise ValueError("Invalid PNG signature (file is not a PNG)")

    # 7. Strict SHA-256 validation (binds actual raw bytes)
    actual_sha256 = hashlib.sha256(raw_bytes).hexdigest()
    if actual_sha256 != expected_clean:
        raise ValueError(
            f"SHA256 mismatch for artifact '{artifact}': expected {expected_clean}, got {actual_sha256}"
        )

    # 8. Structural PNG chunk validation & animated PNG check
    offset = len(PNG_SIGNATURE)
    first_chunk = True
    ihdr_width: int | None = None
    ihdr_height: int | None = None
    has_iend = False

    while offset < byte_count:
        if offset + 8 > byte_count:
            raise ValueError("Malformed PNG: incomplete chunk header")
        chunk_length, chunk_type = struct.unpack(">I4s", raw_bytes[offset:offset + 8])
        data_start = offset + 8
        data_end = data_start + chunk_length
        crc_end = data_end + 4

        if crc_end > byte_count:
            raise ValueError(
                f"Malformed PNG: truncated chunk '{chunk_type.decode('latin1', 'replace')}'"
            )

        # Verify chunk CRC-32
        expected_crc = struct.unpack(">I", raw_bytes[data_end:crc_end])[0]
        calc_crc = zlib.crc32(raw_bytes[offset + 4:data_end]) & 0xFFFFFFFF
        if expected_crc != calc_crc:
            raise ValueError(
                f"Malformed PNG: CRC mismatch in chunk '{chunk_type.decode('latin1', 'replace')}'"
            )

        if first_chunk:
            if chunk_type != b"IHDR" or chunk_length != 13:
                raise ValueError("Malformed PNG: first chunk must be IHDR of length 13")
            ihdr_width, ihdr_height = struct.unpack(">II", raw_bytes[data_start:data_start + 8])
            first_chunk = False

        # Reject animated PNG chunks
        if chunk_type in ANIMATED_PNG_CHUNKS:
            raise ValueError(
                f"Animated PNG rejected: found '{chunk_type.decode('latin1', 'replace')}' chunk"
            )

        if chunk_type == b"IEND":
            has_iend = True
            if crc_end != byte_count:
                raise ValueError(
                    f"Malformed PNG: {byte_count - crc_end} trailing bytes found after IEND chunk"
                )
            break

        offset = crc_end

    if not has_iend:
        raise ValueError("Malformed PNG: missing IEND chunk")

    # 9. Dimension and total pixel limits check
    if ihdr_width is None or ihdr_height is None or ihdr_width <= 0 or ihdr_height <= 0:
        raise ValueError(f"Invalid PNG dimensions: {ihdr_width}x{ihdr_height}")

    if ihdr_width > MAX_AXIS_PIXELS or ihdr_height > MAX_AXIS_PIXELS:
        raise ValueError(
            f"Image dimension ({ihdr_width}x{ihdr_height}) exceeds maximum axis limit of {MAX_AXIS_PIXELS}"
        )

    total_pixels = ihdr_width * ihdr_height
    if total_pixels > MAX_TOTAL_PIXELS:
        raise ValueError(
            f"Image total pixels ({total_pixels}) exceeds maximum limit of {MAX_TOTAL_PIXELS}"
        )

    metadata: dict[str, Any] = {
        "artifact": artifact, "sha256": actual_sha256, "bytes": byte_count,
        "width": ihdr_width, "height": ihdr_height, "mime_type": "image/png",
    }
    return metadata, raw_bytes


def read_png(root: Path, artifact: str, expected_sha256: str) -> Tuple[dict[str, Any], bytes]:
    """Read the exact selected PNG and fully verify/decode it before public use."""
    metadata, raw_bytes = read_png_transport(root, artifact, expected_sha256)
    _validate_png_decoding(raw_bytes, metadata["width"], metadata["height"])
    return metadata, raw_bytes


def _validate_png_decoding(raw_bytes: bytes, ihdr_width: int, ihdr_height: int) -> None:
    from PIL import Image
    # Full verification remains on the host, with no global settings changes.
    # Pass 1: verify chunk integrity and structure
    try:
        with Image.open(io.BytesIO(raw_bytes)) as img:
            if img.format != "PNG":
                raise ValueError(f"Pillow detected non-PNG format: '{img.format}'")
            img.verify()
    except Exception as exc:
        if isinstance(exc, ValueError):
            raise
        raise ValueError(f"Pillow Image.verify failed: {exc}") from exc

    # Pass 2: decode validation
    try:
        with Image.open(io.BytesIO(raw_bytes)) as img:
            if getattr(img, "is_animated", False) or getattr(img, "n_frames", 1) > 1:
                raise ValueError("Animated PNG rejected: multi-frame image detected by decoder")
            if img.width != ihdr_width or img.height != ihdr_height:
                raise ValueError(
                    f"Dimension mismatch between header ({ihdr_width}x{ihdr_height}) "
                    f"and decoder ({img.width}x{img.height})"
                )
            # Force full decoding of image data
            img.load()
    except Exception as exc:
        if isinstance(exc, ValueError):
            raise
        raise ValueError(f"Pillow image decode validation failed: {exc}") from exc


