"""Guest-only binding preparation; writes no host global configuration and opens no application."""
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from surpac_bridge.isolated_executor import bootstrap

if __name__ == "__main__":
    print(json.dumps(bootstrap(ROOT), ensure_ascii=False))
