"""Internal isolated executor; launched only by the prepared host controller."""
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "tools")]
from surpac_bridge.guest_worker import GuestWorker, serve

if __name__ == "__main__":
    serve(GuestWorker(ROOT).call)
