"""Read an explicitly selected, hash-bound text result without native execution."""
import hashlib
from pathlib import Path, PurePosixPath
import re

MAX_FILE_BYTES = 8 * 1024 * 1024
ENCODINGS = {"utf-8", "utf-8-sig", "gb18030", "utf-16"}


def read_text_artifact(root: Path, artifact: str, expected_sha256: str, *,
                       encoding: str = "utf-8-sig", offset: int = 0,
                       max_chars: int = 16000) -> dict:
    if not isinstance(artifact, str) or not artifact or "\x00" in artifact or ":" in artifact:
        raise ValueError("Artifact must be a relative path under runs/ or deliverables/")
    parts = artifact.replace("\\", "/").split("/")
    if len(parts) < 2 or parts[0] not in {"runs", "deliverables"} or any(
            part in {"", ".", ".."} or part.endswith((" ", ".")) for part in parts):
        raise ValueError("Artifact path must stay under runs/ or deliverables/")
    if not isinstance(expected_sha256, str) or not re.fullmatch(r"[0-9a-fA-F]{64}", expected_sha256):
        raise ValueError("Expected SHA256 must be 64 hexadecimal characters")
    if encoding not in ENCODINGS:
        raise ValueError("Unsupported explicit encoding; use utf-8-sig, utf-8, gb18030 or utf-16")
    if type(offset) is not int or offset < 0 or type(max_chars) is not int or not 1 <= max_chars <= 32000:
        raise ValueError("Offset must be nonnegative and max_chars must be 1..32000")
    root = root.resolve()
    boundary = (root / parts[0]).resolve()
    target = (root / PurePosixPath(*parts)).resolve()
    if not boundary.is_relative_to(root) or not target.is_relative_to(boundary) or target == boundary:
        raise ValueError("Artifact resolved outside its allowed boundary")
    if not target.is_file():
        raise ValueError("Artifact is not a regular file")
    if target.stat().st_size > MAX_FILE_BYTES:
        raise ValueError("Text artifact exceeds the 8 MiB limit")
    with target.open("rb") as stream:
        raw = stream.read(MAX_FILE_BYTES + 1)
    if len(raw) > MAX_FILE_BYTES:
        raise ValueError("Text artifact exceeds the 8 MiB limit")
    actual_sha256 = hashlib.sha256(raw).hexdigest()
    if actual_sha256 != expected_sha256.lower():
        raise ValueError("SHA256 mismatch; rediscover the actual artifact before reading")
    try:
        text = raw.decode(encoding, errors="strict")
    except UnicodeError as error:
        raise ValueError(f"Cannot decode the artifact with encoding {encoding}; choose its sourced encoding, no replacement text was returned") from error
    if any(ord(char) < 32 and char not in "\t\r\n\f" for char in text):
        raise ValueError("Binary/control content is not a text artifact")
    if offset > len(text):
        raise ValueError("Offset exceeds the decoded character count")
    content = text[offset:offset + max_chars]
    end = offset + len(content)
    return dict(artifact="/".join(parts), sha256=actual_sha256, bytes=len(raw),
                encoding=encoding, offset=offset, returned_chars=len(content), total_chars=len(text),
                next_offset=end if end < len(text) else None, complete=end == len(text),
                offset_unit="UNICODE_CHARACTERS", content=content,
                scope="HASH_BOUND_TEXT_ARTIFACT_NOT_CURRENT_NATIVE_STATE")
