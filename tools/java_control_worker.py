"""Ephemeral Java accessibility API helper; never handles mouse/key/focus requests."""
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "tools")]
from surpac_bridge.java_controls import execute

if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise ValueError("Specify one internally generated request file")
    request_file = Path(sys.argv[1]).resolve(strict=True)
    state_root = (ROOT / "runs/java-controls").resolve()
    if not state_root.is_relative_to(ROOT) or not request_file.is_relative_to(state_root) or not request_file.name.endswith(".request.json"):
        raise ValueError("Request file must be inside this installation's Java control state")
    request = json.loads(request_file.read_text(encoding="utf8"))
    print(json.dumps(execute(ROOT, request), ensure_ascii=False, allow_nan=False))
