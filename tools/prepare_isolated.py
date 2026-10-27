"""Prepare this installation's private worker copy; never opens Sandbox or changes Windows features."""
import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "tools")]
from surpac_bridge.isolated_executor import prepare

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--surpac-root", type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps(prepare(ROOT, args.surpac_root), ensure_ascii=False, indent=2))
