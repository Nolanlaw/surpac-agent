"""Portable legacy filename entry; package as tools/mcp_server.py.

Keep exactly one Agent implementation so existing harness paths do not diverge.
The source checkout's historical tools/mcp_server.py remains a separate lab API.
"""
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "tools"), str(ROOT / "src"), str(ROOT)]
from agent_mcp import mcp

if __name__ == "__main__":
    mcp.run(transport="stdio")
