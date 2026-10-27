"""Project-local Agent transport for hosts without a project MCP mount.

Calls the same FastMCP registry/schemas/backend in this process. A short-lived
stdio client on Windows owns a kill-on-close Job that would also kill an opened
Surpac child. Native MCP hosts keep their normal persistent stdio connection;
this shell-host entry does not create or weaken a Job or sandbox.
"""
from __future__ import annotations

import argparse
import asyncio
from datetime import datetime, timezone
import json
from pathlib import Path
import sys
from uuid import uuid4

from mcp.server.fastmcp.exceptions import ToolError
from mcp.types import CallToolResult, TextContent

PROJECT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(PROJECT / 'tools'), str(PROJECT / 'src'), str(PROJECT)]


def emit(value):
    print(json.dumps(value, ensure_ascii=False), flush=True)


def select_tools(tools, query):
    words = query.casefold().split()
    return [tool for tool in tools if all(word in (tool.name + " " + (tool.description or "")).casefold()
                                        for word in words)]


def read_arguments(args):
    if args.arguments_file:
        path = Path(args.arguments_file).resolve(strict=True)
        if not path.is_relative_to(PROJECT.resolve()):
            raise ValueError("Arguments file must be inside this project")
        value = json.loads(path.read_text(encoding="utf-8-sig"))
    else:
        value = json.loads(args.arguments)
    if not isinstance(value, dict):
        raise ValueError("Tool arguments must be an object; use the exact schema")
    return value


async def run(args):
    ledger = PROJECT / "runs" / "agent-tool-calls"
    if not ledger.resolve().is_relative_to(PROJECT.resolve() / "runs"):
        raise ValueError("Call evidence directory resolves outside project runs/")
    ledger.mkdir(parents=True, exist_ok=True)
    call_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S") + "-" + uuid4().hex[:12]
    receipt = ledger / (call_id + ".json")
    record = {"schema": "surpac-agent-call/v1", "call_id": call_id, "operation": args.operation,
              "transport": "in-process-fastmcp", "state": "STARTING",
              "started_at": datetime.now(timezone.utc).isoformat()}
    receipt.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf8")
    calling = False
    try:
        native_first = (PROJECT / 'tools' / 'agent_mcp.py').is_file()
        isolated = not native_first and (PROJECT / 'tools' / 'isolated_mcp.py').is_file()
        if native_first:
            import agent_mcp as server
        elif isolated:
            import isolated_mcp as server
        else:
            import mcp_server as server

        listed = await server.mcp.list_tools()
        tools = {tool.name: tool for tool in listed}
        if args.operation == "discover":
            selected = select_tools(listed, args.query)
            value = {"instructions": server.mcp.instructions,
                "total_tools": len(tools), "matched": len(selected),
                "tools": [{"name": tool.name,
                           "description": (tool.description or "").split("\n", 1)[0],
                           "read_only": bool(tool.annotations and tool.annotations.readOnlyHint)}
                          for tool in selected],
                "next": "schema TOOL for exact input; call TOOL --arguments-file PROJECT_FILE to execute"}
        elif args.tool not in tools:
            raise ValueError("Unknown tool. Run discover with a task keyword; do not invent names")
        elif args.operation == "schema":
            value = tools[args.tool].model_dump(mode="json", exclude_none=True)
        else:
            arguments = read_arguments(args)
            if native_first and args.tool.startswith(('surpac_ui_','surpac_gui_')):
                raise ValueError('Isolated GUI tasks require a persistent MCP host; the one-shot CLI may not close a guest job with unsaved work.')
            if isolated and args.tool not in ('surpac_get_execution_status','surpac_get_capabilities','surpac_stage_inputs'):
                raise ValueError('Native tasks require the persistent isolated MCP connection in your Agent host. A one-shot CLI must not close a guest job containing unsaved Surpac work.')
            record.update(tool=args.tool, arguments=arguments, state="CALLING")
            receipt.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf8")
            calling = True
            raw = await server.mcp.call_tool(args.tool, arguments)
            if isinstance(raw, CallToolResult):
                result = raw
                if result.isError:
                    raise ToolError(' | '.join(part.text for part in result.content if part.type == 'text'))
                content, structured = result.content, result.structuredContent
            elif isinstance(raw, tuple):
                content, structured = raw
            elif isinstance(raw, dict):
                structured = raw
                content = [TextContent(type="text", text=json.dumps(raw, ensure_ascii=False))]
            else:
                content, structured = raw, None
            result = CallToolResult(content=list(content), structuredContent=structured)
            record["tool_result"] = result.model_dump(mode="json", exclude_none=True)
            value = result.structuredContent
            if value is None:
                chunks = [part.text for part in result.content if part.type == "text"]
                try:
                    value = json.loads("\n".join(chunks))
                except json.JSONDecodeError:
                    value = {"content": chunks}
        record.update(state="RETURNED", value=value)
        emit({"ok": True, "result": value, "receipt": str(receipt)})
        return 0
    except ToolError as error:
        record.update(state="TOOL_ERROR", error=str(error), tool_result=CallToolResult(
            isError=True, content=[TextContent(type="text", text=str(error))]).model_dump(mode="json"))
        emit({"ok": False, "state": record["state"], "error": str(error), "receipt": str(receipt),
              "next": "Read the tool error. Reconcile the original backend command/task ID before retrying an uncertain write"})
        return 2
    except Exception as error:
        record.update(state="OUTCOME_UNKNOWN" if calling else "NOT_CALLED", error=str(error))
        emit({"ok": False, "state": record["state"], "error": str(error), "receipt": str(receipt),
              "next": "Inspect this receipt and backend command/task state before retrying an uncertain write; keep its command_id"})
        return 3
    finally:
        record["completed_at"] = datetime.now(timezone.utc).isoformat()
        receipt.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf8")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="operation", required=True)
    discover = sub.add_parser("discover", help="Find current tools by optional task keywords")
    discover.add_argument("query", nargs="?", default="")
    schema = sub.add_parser("schema", help="Read one actual MCP tool input schema")
    schema.add_argument("tool")
    call = sub.add_parser("call", help="Execute one selected tool using the same MCP backend")
    call.add_argument("tool")
    values = call.add_mutually_exclusive_group()
    values.add_argument("--arguments", default="{}", help="JSON object, including the params wrapper where required")
    values.add_argument("--arguments-file", help="UTF-8 JSON object in this project, preferred for complex arguments")
    return asyncio.run(run(parser.parse_args()))


if __name__ == "__main__":
    raise SystemExit(main())
