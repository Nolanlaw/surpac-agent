"""Ephemeral Win32 dialog helper; never handles mouse/key/focus requests."""
from __future__ import annotations

import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "tools")]
from surpac_bridge.native_dialogs import execute

if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise ValueError("Specify one internally generated request file")
    request_file = Path(sys.argv[1]).resolve(strict=True)
    state_root = (ROOT / "runs").resolve()
    if not request_file.is_relative_to(state_root):
        raise ValueError("Request file escapes task state directory")
    request = json.loads(request_file.read_text(encoding="utf8"))
    result = execute(ROOT, request)
    sys.stdout.write(json.dumps(result, ensure_ascii=False))
