"""Door Kickers 2 Lean 4-Tool MCP Server (mcp >= 2.4 MCPServer over stdio).

Exposes strictly 4 commander tools over stdio:
  1. observe(include_tactical_map=False)
  2. inspect(target_type, target_id)
  3. plan(orders, roe=None)
  4. execute(gocode=None, max_seconds=5.0, pause_on=None, include_tactical_map=False)

Stdout hygiene (STRICT):
  - Never calls print() or writes non-protocol bytes to stdout.
  - All diagnostic logging goes exclusively to sys.stderr.
"""

from __future__ import annotations

import argparse
import base64
import json
import logging
import os
import sys
from pathlib import Path
from typing import Any, Literal

# Ensure project root is importable regardless of MCP host working directory.
_PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from mcp.server.mcpserver import MCPServer
from mcp.types import ImageContent, TextContent

from mcp_bridge.session import (
    DEFAULT_BRIDGE_URL,
    DEFAULT_MAP_OUTPUT_PATH,
    ObservationResult,
    TacticalSession,
)

logger = logging.getLogger("mcp_bridge.server")

_SERVER_INSTRUCTIONS = (
    "Door Kickers 2 Tactical Commander (Fair Client-Side MCP Bridge).\n"
    "Strictly 4 tools: observe, inspect, plan, execute.\n"
    "Workflow:\n"
    "1) Call observe(include_tactical_map=True) at mission start or after major changes to see rooms, doors, squad (class_name, primary/secondary ammo), visible enemies, and client-visible active_smokes.\n"
    "2) Call inspect('trooper'|'room'|'door', id) only when you need cold details (full 27-slot inventory, move_speed, blind spots, stack spots, breach tools).\n"
    "3) Call plan(orders=[...], roe=...) to batch-assign 1..N troopers atomically (move_and_scan, stack_on_door, breach_and_enter, hold_angle, throw_utility, clear_path). "
    "Omit crouch (default null) to preserve current stance; only pass true/false when intentionally changing stance (idempotent). "
    "move_and_scan sustains look_at_pos/look_dir along the path and returns sampled_waypoints + detour_ratio (warns if >1.8). "
    "In-progress EQUIP_ITEM/THROW_GRENADE animations cannot be cancelled via client network events—always throw utility from cover. "
    "Coordinate synchronized breaches with gocode='A'/'B'/'C'/'D'.\n"
    "4) Call execute(gocode=..., max_seconds=5.0, pause_on=...) to advance until auto-pause (new_visible_enemy, trooper_injured, trooper_killed, trooper_path_done, mission_ended) and directly return the updated observe() delta."
)


def _configure_stderr_logging(level_name: str = "WARNING") -> None:
    level = getattr(logging, level_name.upper(), logging.WARNING)
    root = logging.getLogger()
    # Remove any accidental stdout StreamHandlers while preserving stderr handlers.
    for handler in list(root.handlers):
        if isinstance(handler, logging.StreamHandler) and getattr(handler, "stream", None) is sys.stdout:
            root.removeHandler(handler)
    if not root.handlers:
        stderr_handler = logging.StreamHandler(sys.stderr)
        stderr_handler.setFormatter(logging.Formatter("[%(levelname)s] %(name)s: %(message)s"))
        root.addHandler(stderr_handler)
    root.setLevel(level)


def _to_json_text(payload: dict[str, Any]) -> TextContent:
    return TextContent(
        type="text",
        text=json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
    )


def _observation_to_content(obs: ObservationResult) -> list[TextContent | ImageContent]:
    blocks: list[TextContent | ImageContent] = [_to_json_text(obs.payload)]
    if obs.image_png_bytes:
        b64 = base64.b64encode(obs.image_png_bytes).decode("ascii")
        blocks.append(ImageContent(type="image", data=b64, mimeType="image/png"))
    return blocks


def create_mcp_server(
    *,
    session: TacticalSession | None = None,
    bridge_url: str | None = None,
    map_output_path: str | Path = DEFAULT_MAP_OUTPUT_PATH,
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = "WARNING",
) -> tuple[MCPServer, TacticalSession]:
    """Instantiate the Lean 4-tool MCPServer and its backing TacticalSession."""
    resolved_url = bridge_url or os.environ.get("DK2_BRIDGE_URL") or DEFAULT_BRIDGE_URL
    active_session = session if session is not None else TacticalSession(
        bridge_url=resolved_url,
        map_output_path=map_output_path,
    )

    mcp = MCPServer(
        name="dk2-ai-commander",
        instructions=_SERVER_INSTRUCTIONS,
        version="0.3.0-phase3",
        log_level=log_level,
    )

    @mcp.tool(
        name="observe",
        description=(
            "Get a compact hot tactical summary + incremental battlefield delta since the last observe/execute "
            "(mission status, rooms/doors exploration, all 1..N troopers with class_name & primary/secondary ammo, "
            "fair visible enemies & ghosts, and client-visible active_smokes). "
            "Handles Deploy-phase hints and auto-resets topology on map change or restart. "
            "Set include_tactical_map=True to also receive a crisp annotated top-down PNG (<=1024px) saved to reports/latest_tactical_map.png."
        ),
        structured_output=False,
    )
    def observe(include_tactical_map: bool = False) -> list[TextContent | ImageContent]:
        obs = active_session.observe(include_tactical_map=include_tactical_map)
        return _observation_to_content(obs)

    @mcp.tool(
        name="inspect",
        description=(
            "Query cold detailed data on demand. "
            "target_type='trooper': full 27-slot non-empty inventory, path summary, and all action waypoints; "
            "target_type='room': area, blind-spot coordinates, cover summary, connected portals, and units; "
            "target_type='door': coordinates, state, adjacent rooms, pre-computed safe left/right stack spots, and feasible breach methods."
        ),
        structured_output=False,
    )
    def inspect(
        target_type: Literal["trooper", "room", "door"],
        target_id: str,
    ) -> list[TextContent]:
        data = active_session.inspect(target_type=target_type, target_id=target_id)
        return [_to_json_text(data)]

    @mcp.tool(
        name="plan",
        description=(
            "Atomically pre-check and batch-apply tactical orders for 1..N troopers plus optional ROE change. "
            "If ANY order fails pre-check (unreachable, locked door without breach tool, >2.48m reach, depleted utility, bad ID), "
            "the ENTIRE batch is rejected with zero game mutations, returning readable errors and fix suggestions. "
            "Each item in orders requires {'trooper_id': int, 'action': 'move_and_scan'|'stack_on_door'|'breach_and_enter'|'hold_angle'|'throw_utility'|'clear_path', ...}. "
            "crouch defaults to null (idempotent; omit to keep stance). move_and_scan sustains look_at_pos/look_dir along the path and returns sampled_waypoints + detour_ratio (warns >1.8). "
            "Note: once EQUIP_ITEM/THROW_GRENADE starts, DK2's client protocol cannot cancel it mid-animation (only queued un-triggered ActionWPs are cleared). "
            "Optional roe: {'silent'?: bool, 'always_wait'?: bool, 'trooper_id'?: int, 'toggle_silent'?: bool, 'allow_shoot'?: bool}."
        ),
        structured_output=False,
    )
    def plan(
        orders: list[dict[str, Any]],
        roe: dict[str, Any] | None = None,
    ) -> list[TextContent]:
        data = active_session.plan(orders=orders, roe=roe)
        return [_to_json_text(data)]

    @mcp.tool(
        name="execute",
        description=(
            "Advance simulation by triggering an optional Go-Code ('A'|'B'|'C'|'D') or unpausing, "
            "configuring auto-pause triggers (default: ['new_enemy','trooper_injured','trooper_path_done','mission_ended']) "
            "and max_seconds time window. Waits safely past loopback sync latency until auto-pause or mission end, "
            "continuously accumulates visual exploration, and directly returns the new observe() delta summary."
        ),
        structured_output=False,
    )
    def execute(
        gocode: Literal["A", "B", "C", "D"] | None = None,
        max_seconds: float = 5.0,
        pause_on: list[str] | None = None,
        include_tactical_map: bool = False,
    ) -> list[TextContent | ImageContent]:
        obs = active_session.execute(
            gocode=gocode,
            max_seconds=max_seconds,
            pause_on=pause_on,
            include_tactical_map=include_tactical_map,
        )
        return _observation_to_content(obs)

    return mcp, active_session


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Run Door Kickers 2 Lean 4-Tool MCP Server over stdio."
    )
    parser.add_argument(
        "--bridge-url",
        default=os.environ.get("DK2_BRIDGE_URL", DEFAULT_BRIDGE_URL),
        help="Base URL of dk2_ai_bridge HTTP server (default: http://127.0.0.1:18765).",
    )
    parser.add_argument(
        "--log-level",
        choices=["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"],
        default=os.environ.get("DK2_MCP_LOG_LEVEL", "WARNING").upper(),
        help="Stderr logging verbosity (default: WARNING).",
    )
    args = parser.parse_args(argv)

    _configure_stderr_logging(args.log_level)
    mcp, session = create_mcp_server(
        bridge_url=args.bridge_url,
        log_level=args.log_level,
    )
    try:
        mcp.run(transport="stdio")
    finally:
        session.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
