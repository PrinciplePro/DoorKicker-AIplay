r"""End-to-end stdio JSON-RPC handshake smoke test for mcp_bridge/server.py.

Spawns mcp_bridge/server.py as a real child process via mcp.client.stdio,
verifies zero stdout frame corruption, checks exact 4-tool listing
(observe, inspect, plan, execute), and performs a clean disconnect-safe
observe() call against an unused local port to verify structured error handling.

Usage:
  .\.venv\Scripts\python.exe scripts\smoke_mcp_stdio.py
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

from mcp.client.session import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client
from mcp.types import TextContent

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SERVER_SCRIPT = PROJECT_ROOT / "mcp_bridge" / "server.py"
EXPECTED_TOOLS = ["observe", "inspect", "plan", "execute"]


async def _run_smoke() -> int:
    # Point at an unused local port so this smoke test is 100% deterministic offline
    # and never interferes with any running Door Kickers 2 instance.
    server_params = StdioServerParameters(
        command=sys.executable,
        args=[str(SERVER_SCRIPT), "--bridge-url", "http://127.0.0.1:19999"],
        cwd=str(PROJECT_ROOT),
    )

    async with stdio_client(server_params) as (read_stream, write_stream):
        async with ClientSession(read_stream, write_stream) as session:
            init_result = await session.initialize()
            print(
                f"[1/3] MCP stdio initialize OK: server={init_result.server_info.name} "
                f"ver={init_result.server_info.version}"
            )

            tools_res = await session.list_tools()
            tool_names = [t.name for t in tools_res.tools]
            print(f"[2/3] Listed tools ({len(tool_names)}): {tool_names}")
            if tool_names != EXPECTED_TOOLS:
                print(
                    f"FAIL: expected exact tools {EXPECTED_TOOLS}, got {tool_names}",
                    file=sys.stderr,
                )
                return 1
            for tool in tools_res.tools:
                if not tool.description:
                    print(f"FAIL: tool '{tool.name}' is missing description.", file=sys.stderr)
                    return 1

            # Verify live JSON-RPC tool invocation returns structured error JSON (never crashes server)
            call_res = await session.call_tool("observe", {"include_tactical_map": False})
            if not call_res.content or not isinstance(call_res.content[0], TextContent):
                print(f"FAIL: unexpected observe() response: {call_res}", file=sys.stderr)
                return 1
            payload = json.loads(call_res.content[0].text)
            print(
                f"[3/3] observe() offline disconnect resilience OK: "
                f"ok={payload.get('ok')} error_code={payload.get('error_code')}"
            )
            if payload.get("ok") is not False or payload.get("error_code") != "bridge_unreachable":
                print(f"FAIL: expected bridge_unreachable error payload, got {payload}", file=sys.stderr)
                return 1

    print("PASS: MCP stdio handshake, exact 4-tool listing, and disconnect-safe tool call verified.")
    return 0


def main() -> int:
    return asyncio.run(_run_smoke())


if __name__ == "__main__":
    raise SystemExit(main())
