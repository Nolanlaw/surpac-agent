"""Explicit Sandbox setup after reboot; can briefly affect focus. Never called automatically by MCP tools."""
import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from surpac_bridge.isolated_executor import connect_during_setup

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Explicitly connect the prepared isolated worker; may briefly affect focus")
    parser.add_argument("--sandbox-id", help="Exact ID of the dedicated, already-running Windows Sandbox. Never starts a VM")
    args = parser.parse_args()
    print(json.dumps(connect_during_setup(ROOT, expected_sandbox_id=args.sandbox_id), ensure_ascii=False, indent=2))
