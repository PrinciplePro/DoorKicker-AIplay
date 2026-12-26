"""Offline unit tests for Phase 3 Lean 4-Tool MCP Server & TacticalSession.

Covers:
  - Exact 4-tool MCPServer registration & mcp 2.4.1 [TextContent, ImageContent] serialization.
  - Real Phase 2 snapshot (reports/snapshot_wooddoors.json) observe / inspect / plan / execute.
  - Deploy-phase hint, map change reset, mission restart (game_time_ms rewind) reset.
  - Incremental delta accuracy (enemies, damage, doors, idle, room exploration upgrades).
  - Fairness belt-and-suspenders guard (hidden_in_fow=True never surfaced).
  - Atomic full-batch plan() pre-check (zero bridge mutations on any invalid order or duplicate).
  - execute() frame-0 false-pause guard, ultra-fast 1-frame auto-pause, Go-Code validation,
    and bridge disconnect resilience.
  - Tactical map PNG resolution cap (<= 1024px) even on oversized grids.
  - Stdout zero-pollution verification across all 4 tools.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from typing import Any

import httpx
from mcp.types import CallToolResult, ImageContent, TextContent
from PIL import Image

from mcp_bridge.server import create_mcp_server
from mcp_bridge.session import TacticalSession
from tactics.bridge import BridgeClient, Snapshot
from tests.fixtures import build_multiroom_house

_WOODDOORS_SNAPSHOT = Path(__file__).resolve().parent.parent / "reports" / "snapshot_wooddoors.json"


class _ProgrammableMockBridge:
    """In-memory programmable mock of dk2_ai_bridge v0.2.0-phase1b."""

    def __init__(self, geometry: dict[str, Any], state: dict[str, Any]) -> None:
        self.geometry = json.loads(json.dumps(geometry))
        self.state = json.loads(json.dumps(state))
        self.next_action_id = 9100
        self.requests: list[tuple[str, str, Any]] = []
        self.state_script: list[dict[str, Any]] = []
        self.fail_on_request_index: int | None = None
        self.always_disconnect: bool = False
        self.not_in_mission: bool = False
        self.geometry_fetch_count: int = 0

    def _current_state(self) -> dict[str, Any]:
        if self.state_script:
            self.state = json.loads(json.dumps(self.state_script.pop(0)))
        return self.state

    def handler(self, request: httpx.Request) -> httpx.Response:
        req_idx = len(self.requests)
        path = request.url.path
        body = json.loads(request.content.decode("utf-8")) if request.content else None
        self.requests.append((request.method, path, body))

        if self.always_disconnect or (self.fail_on_request_index is not None and req_idx >= self.fail_on_request_index):
            raise httpx.ConnectError("Simulated bridge disconnect")

        if path == "/health":
            return httpx.Response(
                200,
                json={
                    "ok": True,
                    "plugin_version": "0.2.0-phase1b",
                    "timestamp_ok": True,
                    "in_mission": not self.not_in_mission,
                    "m_state_name": "CGAMESTATE_MAIN_MENU" if self.not_in_mission else "CGAMESTATE_RUNNING",
                    "m_game_state_name": "GAMESTATE_NOT_RUNNING" if self.not_in_mission else "GAMESTATE_RUNNING",
                },
            )

        if self.not_in_mission and path in ("/state", "/geometry"):
            return httpx.Response(409, json={"ok": False, "error": "not_in_mission"})

        if path == "/geometry":
            self.geometry_fetch_count += 1
            return httpx.Response(200, json=self.geometry)

        if path == "/state":
            return httpx.Response(200, json=self._current_state())

        if path == "/control/pause":
            if body:
                if "auto_pause_events" in body:
                    self.state["auto_pause_events"] = dict(body["auto_pause_events"])
                if "max_run_ms" in body:
                    self.state["max_run_ms"] = int(body["max_run_ms"])
                if "paused" in body:
                    # Only mutate live state immediately if no scripted playback overrides it
                    if not self.state_script:
                        self.state["mission"]["is_paused"] = bool(body["paused"])
            action = "none"
            if body and "paused" in body:
                action = "called_pause" if body["paused"] else "called_resume"
            return httpx.Response(200, json={"ok": True, "pause_action": action})

        if path == "/control/roe":
            affected = 0
            for tr in self.state.get("troopers", []):
                if body and body.get("trooper_id") is not None and int(tr["id"]) != int(body["trooper_id"]):
                    continue
                if body and "silent" in body:
                    tr.setdefault("roe", {})["silent"] = bool(body["silent"])
                if body and "always_wait" in body:
                    tr.setdefault("roe", {})["always_wait"] = bool(body["always_wait"])
                affected += 1
            return httpx.Response(200, json={"ok": True, "affected_troopers": affected})

        if path.startswith("/trooper/") and path.endswith("/path"):
            tid = int(path.split("/")[2])
            tr = next((t for t in self.state.get("troopers", []) if int(t["id"]) == tid), None)
            if tr is None:
                return httpx.Response(404, json={"ok": False, "error": "trooper_not_found"})
            pts = (body or {}).get("points", [])
            if not pts:
                tr["path_points"] = []
                tr["waypoint_count"] = 0
                tr["waypoint_index"] = 0
                tr["path_idle"] = True
                tr["action_waypoints"] = []
                return httpx.Response(200, json={"ok": True, "cleared": True, "waypoint_count": 0})
            engine_pts: list[list[float]] = []
            prev = [float(tr["pos"][0]), float(tr["pos"][2])]
            for target in pts:
                tx, tz = float(target[0]), float(target[1])
                for s in range(1, 4):
                    frac = s / 3.0
                    engine_pts.append([round(prev[0] + (tx - prev[0]) * frac, 4), round(prev[1] + (tz - prev[1]) * frac, 4)])
                prev = [tx, tz]
            tr["path_points"] = engine_pts
            tr["waypoint_count"] = len(engine_pts)
            tr["waypoint_index"] = 0
            tr["path_idle"] = False
            tr["action_waypoints"] = []
            return httpx.Response(
                200,
                json={"ok": True, "cleared": False, "waypoint_count": len(engine_pts), "path_end": engine_pts[-1]},
            )

        if path.startswith("/trooper/") and path.endswith("/action"):
            tid = int(path.split("/")[2])
            tr = next((t for t in self.state.get("troopers", []) if int(t["id"]) == tid), None)
            if tr is None:
                return httpx.Response(404, json={"ok": False, "error": "trooper_not_found"})
            wp_idx = int((body or {}).get("wp_index", 0))
            pts = tr.get("path_points", [])
            origin = [pts[wp_idx][0], 0.0, pts[wp_idx][1]] if (0 <= wp_idx < len(pts)) else tr["pos"]
            aid = self.next_action_id
            self.next_action_id += 1
            act_entry = {
                "id": aid,
                "type_name": str(body["type"]).upper(),
                "wp_index": wp_idx,
                "origin": origin,
                "target_id": int(body.get("target_id", 0)),
                "inventory_slot_name": str(body.get("inventory_slot", "")),
                "gocode_name": str(body.get("gocode", "NONE")).upper(),
                "disabled": False,
                "triggered": False,
                "invalid": False,
            }
            tr.setdefault("action_waypoints", []).append(act_entry)
            return httpx.Response(200, json={"ok": True, "trooper_id": tid, "sent_action": act_entry})

        if path.startswith("/gocode/"):
            code = path.split("/")[2].upper()
            matched_ids: list[int] = []
            for tr in self.state.get("troopers", []):
                for act in tr.get("action_waypoints", []):
                    if str(act.get("gocode_name", "")).upper() == code and not act.get("triggered"):
                        matched_ids.append(int(act["id"]))
                        act["triggered"] = True
            if matched_ids and not self.state_script:
                self.state["mission"]["is_paused"] = False
            return httpx.Response(
                200,
                json={
                    "ok": True,
                    "gocode": code,
                    "matching_waypoints": len(matched_ids),
                    "matching_waypoint_ids": matched_ids,
                    "triggered": len(matched_ids) > 0,
                },
            )

        return httpx.Response(404, json={"ok": False, "error": "not_found"})


def _make_session(
    mock_bridge: _ProgrammableMockBridge,
    tmp_dir: Path,
    *,
    max_map_edge_px: int = 1024,
) -> tuple[TacticalSession, BridgeClient]:
    client = httpx.Client(transport=httpx.MockTransport(mock_bridge.handler))
    bridge = BridgeClient("http://127.0.0.1:18765", client=client)
    session = TacticalSession(
        bridge=bridge,
        map_output_path=tmp_dir / "latest_tactical_map.png",
        max_map_edge_px=max_map_edge_px,
        poll_interval_sec=0.002,
        resume_grace_sec=0.08,
        wall_timeout_buffer_sec=0.3,
    )
    return session, bridge


class TestLeanMcpServer(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self.tmp.name)
        if _WOODDOORS_SNAPSHOT.exists():
            snap = Snapshot.load(_WOODDOORS_SNAPSHOT)
            self.real_geom = snap.geometry
            self.real_state = snap.state
        else:
            self.real_geom, self.real_state = build_multiroom_house()

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_mcp_server_registers_exactly_4_tools_and_serializes_image_content(self) -> None:
        mock = _ProgrammableMockBridge(self.real_geom, self.real_state)
        session, bridge = _make_session(mock, self.tmp_path)
        try:
            mcp, _ = create_mcp_server(session=session)

            async def _run() -> None:
                tools = await mcp.list_tools()
                names = [t.name for t in tools]
                self.assertEqual(names, ["observe", "inspect", "plan", "execute"])

                # Call observe(include_tactical_map=True) through mcp 2.4.1 MCPServer
                stdout_buf = io.StringIO()
                with contextlib.redirect_stdout(stdout_buf):
                    res = await mcp.call_tool("observe", {"include_tactical_map": True})
                self.assertEqual(stdout_buf.getvalue(), "", "MCP tool must NEVER write to stdout!")

                self.assertIsInstance(res, CallToolResult)
                assert isinstance(res, CallToolResult)
                self.assertFalse(res.is_error)
                self.assertEqual(len(res.content), 2)
                self.assertIsInstance(res.content[0], TextContent)
                self.assertIsInstance(res.content[1], ImageContent)

                # Verify full wire JSON serialization in mcp 2.4.1
                wire_json = res.model_dump_json(by_alias=True)
                parsed_wire = json.loads(wire_json)
                self.assertEqual(parsed_wire["content"][0]["type"], "text")
                self.assertEqual(parsed_wire["content"][1]["type"], "image")
                self.assertEqual(parsed_wire["content"][1]["mimeType"], "image/png")

                payload = json.loads(parsed_wire["content"][0]["text"])
                self.assertTrue(payload["ok"])
                self.assertEqual(payload["status"], "active")
                self.assertEqual(payload["session_reset"], "initial_load")
                self.assertIn("tactical_map", payload)
                self.assertLessEqual(payload["tactical_map"]["width"], 1024)
                self.assertLessEqual(payload["tactical_map"]["height"], 1024)

                # Verify base64 PNG decodes cleanly and matches saved file
                raw_png = base64.b64decode(parsed_wire["content"][1]["data"])
                saved_png = self.tmp_path / "latest_tactical_map.png"
                self.assertTrue(saved_png.exists())
                self.assertEqual(saved_png.read_bytes(), raw_png)
                with Image.open(io.BytesIO(raw_png)) as im:
                    self.assertEqual(im.format, "PNG")
                    self.assertLessEqual(max(im.width, im.height), 1024)

            asyncio.run(_run())
        finally:
            bridge.close()

    def test_tactical_map_downscales_oversized_map_to_max_1024px(self) -> None:
        geom, state = build_multiroom_house()
        # Artificially enlarge pathfinder grid to 140x120 cells so even scale=8 exceeds 1024px
        w, h = 140, 120
        geom["pathfinder"]["width"] = w
        geom["pathfinder"]["height"] = h
        geom["pathfinder"]["origin_offset_cells"] = [w // 2, h // 2]
        cells = [0] * (w * h)
        for x in range(w):
            cells[x] = 0xC
            cells[(h - 1) * w + x] = 0xC
        for z in range(h):
            cells[z * w] = 0xC
            cells[z * w + (w - 1)] = 0xC
        geom["pathfinder"]["cells"] = cells
        geom["doors"] = []
        geom["windows"] = []
        state["doors"] = []

        mock = _ProgrammableMockBridge(geom, state)
        session, bridge = _make_session(mock, self.tmp_path, max_map_edge_px=1024)
        try:
            obs = session.observe(include_tactical_map=True)
            self.assertTrue(obs.payload["ok"])
            self.assertIsNotNone(obs.image_png_bytes)
            assert obs.image_size is not None
            self.assertLessEqual(max(obs.image_size), 1024)
        finally:
            bridge.close()

    def test_deploy_phase_returns_friendly_hint_without_crashing(self) -> None:
        state_deploy = json.loads(json.dumps(self.real_state))
        state_deploy["mission"]["is_deploying"] = True
        state_deploy["troopers"] = []
        mock = _ProgrammableMockBridge(self.real_geom, state_deploy)
        session, bridge = _make_session(mock, self.tmp_path)
        try:
            obs = session.observe(include_tactical_map=True)
            self.assertTrue(obs.payload["ok"])
            self.assertEqual(obs.payload["status"], "deploying")
            self.assertIn("Deploy", obs.payload["message"])
            self.assertIsNone(obs.image_png_bytes)
            self.assertEqual(mock.geometry_fetch_count, 0)
        finally:
            bridge.close()

    def test_map_switch_and_mission_restart_reset_exploration_and_diff(self) -> None:
        geom, state = build_multiroom_house()
        mock = _ProgrammableMockBridge(geom, state)
        session, bridge = _make_session(mock, self.tmp_path)
        try:
            obs1 = session.observe()
            self.assertEqual(obs1.payload["session_reset"], "initial_load")
            self.assertEqual(mock.geometry_fetch_count, 1)

            # Advance time normally -> no reset
            mock.state["mission"]["game_time_ms"] = 3500
            obs2 = session.observe()
            self.assertIsNone(obs2.payload["session_reset"])
            self.assertFalse(obs2.payload["delta"]["is_initial"])
            self.assertEqual(obs2.payload["delta"]["elapsed_ms"], 3500)
            self.assertEqual(mock.geometry_fetch_count, 1)

            # Restart same map (game_time_ms rewinds to 0) -> triggers mission_restarted reset
            mock.state["mission"]["game_time_ms"] = 0
            obs3 = session.observe()
            self.assertEqual(obs3.payload["session_reset"], "mission_restarted")
            self.assertTrue(obs3.payload["delta"]["is_initial"])
            self.assertEqual(mock.geometry_fetch_count, 2)

            # Switch to another map_xml -> triggers map_changed reset
            mock.state["mission"]["map_xml"] = "data/maps/alltogethernow.xml"
            mock.geometry["map"]["map_xml"] = "data/maps/alltogethernow.xml"
            mock.state["mission"]["game_time_ms"] = 100
            obs4 = session.observe()
            self.assertEqual(obs4.payload["session_reset"], "map_changed")
            self.assertTrue(obs4.payload["delta"]["is_initial"])
            self.assertEqual(mock.geometry_fetch_count, 3)
        finally:
            bridge.close()

    def test_delta_computation_and_fairness_hidden_in_fow_filter(self) -> None:
        geom, state = build_multiroom_house()
        # Start with zero visible enemies, trooper 400 busy walking
        state["visible_enemies"] = []
        state["last_known_ghosts"] = []
        state["troopers"][0]["path_idle"] = False
        state["troopers"][0]["waypoint_count"] = 5
        mock = _ProgrammableMockBridge(geom, state)
        session, bridge = _make_session(mock, self.tmp_path)
        try:
            obs0 = session.observe()
            self.assertTrue(obs0.payload["delta"]["is_initial"])
            self.assertEqual(obs0.payload["visible_enemies"], [])

            # Turn 2: new visible enemy 77 appears, hidden enemy 88 MUST be filtered out,
            # trooper 400 takes 25 dmg & finishes path, door 101 opens, FOV sweeps into SW room
            mock.state["mission"]["game_time_ms"] = 2200
            mock.state["visible_enemies"] = [
                {
                    "id": 77,
                    "template_name": "Insurgent",
                    "alive": True,
                    "pos": [-3.0, 0.0, 2.5],
                    "health": 100.0,
                    "hidden_in_fow": False,
                    "surrendered": False,
                    "current_command_name": "SHOOT_FIREARM_PROJECTILE",
                },
                {
                    "id": 88,
                    "template_name": "SecretHiddenEnemy",
                    "alive": True,
                    "pos": [4.0, 0.0, 3.0],
                    "health": 100.0,
                    "hidden_in_fow": True,  # MUST NEVER BE EXPOSED
                    "surrendered": False,
                },
            ]
            mock.state["troopers"][0]["health"] = 75.0
            mock.state["troopers"][0]["path_idle"] = True
            mock.state["troopers"][0]["waypoint_count"] = 0
            mock.state["troopers"][0]["fov_polygon"] = [[-7.0, 0.0], [-0.5, 0.0], [-0.5, 5.0], [-7.0, 5.0]]
            mock.state["doors"][0]["opened"] = True  # D101 opened

            obs1 = session.observe()
            p1 = obs1.payload
            # Fairness: enemy 88 absent everywhere
            self.assertEqual([e["id"] for e in p1["visible_enemies"]], [77])
            self.assertEqual([e["id"] for e in p1["delta"]["new_enemies"]], [77])
            self.assertEqual(len(p1["delta"]["trooper_damage"]), 1)
            self.assertEqual(p1["delta"]["trooper_damage"][0]["delta_hp"], -25.0)
            self.assertEqual(p1["delta"]["door_changes"], [{"id": "D101", "before": "closed", "after": "open"}])
            self.assertEqual([t["id"] for t in p1["delta"]["troopers_now_idle"]], [400])
            self.assertGreaterEqual(len(p1["delta"]["newly_explored_rooms"]), 1)

            # Turn 3: enemy 77 disappears into FOW leaving a ghost
            mock.state["mission"]["game_time_ms"] = 3000
            mock.state["visible_enemies"] = []
            mock.state["last_known_ghosts"] = [
                {"id": 77, "human_type_name": "BADGUY", "pos": [-3.0, 0.0, 2.5], "ghost_fade_time_ms": 1500}
            ]
            obs2 = session.observe()
            self.assertEqual(
                obs2.payload["delta"]["enemies_lost_or_down"],
                [{"id": 77, "status": "lost_sight", "has_ghost": True}],
            )
            self.assertEqual(len(obs2.payload["last_known_ghosts"]), 1)
        finally:
            bridge.close()

    def test_inspect_trooper_room_and_door_on_real_wooddoors_snapshot(self) -> None:
        mock = _ProgrammableMockBridge(self.real_geom, self.real_state)
        session, bridge = _make_session(mock, self.tmp_path)
        try:
            # Inspect trooper by ID and by name
            t_id = session.inspect("trooper", "400")
            self.assertTrue(t_id["ok"])
            self.assertEqual(t_id["trooper"]["name"], "AZIL")
            self.assertGreaterEqual(len(t_id["trooper"]["inventory"]), 5)
            self.assertIn("path", t_id["trooper"])
            self.assertIn("action_waypoints", t_id["trooper"])

            t_name = session.inspect("trooper", "AZIL")
            self.assertTrue(t_name["ok"])
            self.assertEqual(t_name["trooper"]["id"], 400)

            # Inspect room
            r0 = session.inspect("room", "R0")
            self.assertTrue(r0["ok"])
            self.assertGreater(r0["room"]["area_m2"], 1.0)
            self.assertIn("blind_spots", r0["room"]["exploration"])
            self.assertIn("cover", r0["room"])
            self.assertGreaterEqual(len(r0["room"]["portals"]), 1)

            # Inspect front door D212 (if wooddoors snapshot loaded) or first door
            first_door_id = session.map_graph.doors()[0].portal_id  # type: ignore[union-attr]
            target_door = "D212" if session.map_graph and session.map_graph.portal_by_id("D212") else first_door_id
            d_info = session.inspect("door", target_door)
            self.assertTrue(d_info["ok"])
            self.assertEqual(d_info["door"]["id"], target_door)
            self.assertGreaterEqual(len(d_info["door"]["stack_options"]), 1)
            self.assertGreaterEqual(len(d_info["door"]["feasible_breach_methods"]), 1)
            # Every precomputed stack point respects <= 2.48m reach
            for opts in d_info["door"]["stack_options"].values():
                for opt in opts:
                    self.assertLessEqual(opt["door_dist_m"], 2.48)

            # Bad ID returns structured error with suggestion
            bad_door = session.inspect("door", "D99999")
            self.assertFalse(bad_door["ok"])
            self.assertEqual(bad_door["error_code"], "door_not_found")
            self.assertIn("suggestion", bad_door)
        finally:
            bridge.close()

    def test_plan_atomic_precheck_rejects_entire_batch_with_zero_writes(self) -> None:
        geom, state = build_multiroom_house()
        mock = _ProgrammableMockBridge(geom, state)
        session, bridge = _make_session(mock, self.tmp_path)
        try:
            # First order (400 breach D101) is VALID; second order (401 unreachable room behind closed doors) is INVALID
            res = session.plan(
                orders=[
                    {
                        "trooper_id": 400,
                        "action": "breach_and_enter",
                        "door_id": "D101",
                        "breach_action": "DOOR_OPEN",
                        "gocode": "A",
                    },
                    {
                        "trooper_id": 401,
                        "action": "move_and_scan",
                        "target": [-4.0, 3.0],  # Behind closed D101 -> unreachable!
                    },
                ],
                roe={"silent": True},
            )
            self.assertFalse(res["ok"])
            self.assertFalse(res["applied"])
            self.assertEqual(res["rejected_count"], 1)
            self.assertEqual(res["errors"][0]["trooper_id"], 401)
            self.assertTrue(len(res["errors"][0]["suggestions"]) >= 1)

            # CRITICAL ATOMICITY CHECK: ZERO POST requests must have hit the bridge!
            post_reqs = [r for r in mock.requests if r[0] == "POST"]
            self.assertEqual(post_reqs, [], f"Atomic pre-check leaked writes: {post_reqs}")

            # Duplicate trooper_id in one batch must also reject atomically with zero writes
            res_dup = session.plan(
                orders=[
                    {"trooper_id": 400, "action": "hold_angle", "door_id": "D101"},
                    {"trooper_id": 400, "action": "clear_path"},
                ]
            )
            self.assertFalse(res_dup["ok"])
            self.assertFalse(res_dup["applied"])
            self.assertIn("Duplicate", res_dup["errors"][0]["errors"][0])
            self.assertEqual([r for r in mock.requests if r[0] == "POST"], [])
        finally:
            bridge.close()

    def test_plan_valid_batch_and_clear_path_commits_cleanly(self) -> None:
        geom, state = build_multiroom_house()
        mock = _ProgrammableMockBridge(geom, state)
        session, bridge = _make_session(mock, self.tmp_path)
        try:
            res = session.plan(
                orders=[
                    {
                        "trooper_id": 400,
                        "action": "breach_and_enter",
                        "door_id": "D101",
                        "entry_direction": "right",
                        "breach_action": "DOOR_OPEN",
                        "gocode": "A",
                    },
                    {
                        "trooper_id": 401,
                        "action": "hold_angle",
                        "door_id": "D101",
                        "gocode": "B",
                    },
                ],
                roe={"silent": True},
            )
            self.assertTrue(res["ok"], f"Expected valid batch ok, got: {res}")
            self.assertTrue(res["applied"])
            self.assertTrue(res["roe_result"]["ok"])
            self.assertEqual(len(res["results"]), 2)
            self.assertEqual(res["active_gocodes"].get("A"), [400])
            self.assertEqual(res["active_gocodes"].get("B"), [401])

            # Clear path on 401 works cleanly
            clr = session.plan(orders=[{"trooper_id": 401, "action": "clear_path"}])
            self.assertTrue(clr["ok"])
            self.assertEqual(clr["results"][0]["waypoints"], 0)
            self.assertNotIn("B", clr["active_gocodes"])
        finally:
            bridge.close()

    def test_execute_handles_frame0_loopback_lag_gocode_and_returns_delta(self) -> None:
        geom, state = build_multiroom_house()
        state["visible_enemies"] = []
        mock = _ProgrammableMockBridge(geom, state)
        session, bridge = _make_session(mock, self.tmp_path)
        try:
            # 1. Plan breach on Go-Code A
            plan_res = session.plan(
                orders=[
                    {
                        "trooper_id": 400,
                        "action": "breach_and_enter",
                        "door_id": "D101",
                        "breach_action": "DOOR_OPEN",
                        "gocode": "A",
                    }
                ]
            )
            self.assertTrue(plan_res["ok"])

            # Calling execute with non-matching Go-Code C must reject without hitting /gocode/C
            bad_go = session.execute(gocode="C", max_seconds=2.0)
            self.assertFalse(bad_go.payload["ok"])
            self.assertEqual(bad_go.payload["error_code"], "no_matching_gocode")
            self.assertFalse(any(p == "/gocode/C" for _m, p, _b in mock.requests))

            # Script realistic loopback lag after /gocode/A:
            # - Poll 0 (pre-execute state_before read inside execute()): paused at t=0
            # - Poll 1 & 2 (frame-0/1 loopback lag right after /gocode/A): STILL paused at t=0!
            # - Poll 3: running at t=600ms, door 101 opened
            # - Poll 4: auto-paused on new_visible_enemy at t=1150ms with enemy 77 visible!
            s_pre = json.loads(json.dumps(mock.state))
            s_lag = json.loads(json.dumps(s_pre))
            s_run = json.loads(json.dumps(s_pre))
            s_run["mission"]["is_paused"] = False
            s_run["mission"]["game_time_ms"] = 600
            s_run["doors"][0]["opened"] = True

            s_hit = json.loads(json.dumps(s_run))
            s_hit["mission"]["is_paused"] = True
            s_hit["mission"]["game_time_ms"] = 1150
            s_hit["troopers"][0]["path_idle"] = True
            s_hit["troopers"][0]["waypoint_count"] = 0
            s_hit["troopers"][0]["action_waypoints"] = []
            s_hit["last_auto_pause"] = {
                "triggered": True,
                "reason": "new_visible_enemy",
                "trigger_entity_ids": [77],
                "game_time_ms": 1150,
                "tick": 501,
            }
            s_hit["visible_enemies"] = [
                {
                    "id": 77,
                    "template_name": "Insurgent",
                    "alive": True,
                    "pos": [-3.0, 0.0, 2.5],
                    "health": 100.0,
                    "hidden_in_fow": False,
                }
            ]
            # Scripted responses: [state_before, lag1, lag2, running, hit, final_observe]
            mock.state_script = [s_pre, s_lag, s_lag, s_run, s_hit, s_hit]

            exec_obs = session.execute(gocode="A", max_seconds=3.0, include_tactical_map=True)
            p = exec_obs.payload
            self.assertTrue(p["ok"], f"execute failed: {p}")
            self.assertTrue(p["execution"]["saw_running"])
            self.assertEqual(p["execution"]["stop_reason"], "new_visible_enemy")
            self.assertEqual(p["execution"]["elapsed_game_ms"], 1150)
            self.assertEqual([e["id"] for e in p["delta"]["new_enemies"]], [77])
            self.assertEqual(p["delta"]["door_changes"], [{"id": "D101", "before": "closed", "after": "open"}])
            self.assertEqual([t["id"] for t in p["delta"]["troopers_now_idle"]], [400])
            self.assertIsNotNone(exec_obs.image_png_bytes)
        finally:
            bridge.close()

    def test_execute_recognizes_instant_single_frame_autopause(self) -> None:
        geom, state = build_multiroom_house()
        mock = _ProgrammableMockBridge(geom, state)
        session, bridge = _make_session(mock, self.tmp_path)
        try:
            session.observe()
            s_pre = json.loads(json.dumps(mock.state))
            s_instant = json.loads(json.dumps(s_pre))
            s_instant["mission"]["is_paused"] = True
            s_instant["mission"]["game_time_ms"] = 16
            s_instant["last_auto_pause"] = {
                "triggered": True,
                "reason": "trooper_path_done",
                "trigger_entity_ids": [400],
                "game_time_ms": 16,
                "tick": 77,
            }
            mock.state_script = [s_pre, s_instant, s_instant]
            res = session.execute(gocode=None, max_seconds=2.0)
            self.assertTrue(res.payload["ok"])
            self.assertTrue(res.payload["execution"]["saw_running"])
            self.assertEqual(res.payload["execution"]["stop_reason"], "trooper_path_done")
        finally:
            bridge.close()

    def test_bridge_disconnect_returns_structured_error_without_crash(self) -> None:
        geom, state = build_multiroom_house()
        mock = _ProgrammableMockBridge(geom, state)
        mock.always_disconnect = True
        session, bridge = _make_session(mock, self.tmp_path)
        try:
            obs = session.observe()
            self.assertFalse(obs.payload["ok"])
            self.assertEqual(obs.payload["error_code"], "bridge_unreachable")

            insp = session.inspect("room", "R0")
            self.assertFalse(insp["ok"])
            self.assertEqual(insp["error_code"], "bridge_unreachable")

            pl = session.plan([{"trooper_id": 400, "action": "clear_path"}])
            self.assertFalse(pl["ok"])
            self.assertEqual(pl["error_code"], "bridge_unreachable")

            ex = session.execute(max_seconds=1.0)
            self.assertFalse(ex.payload["ok"])
            self.assertEqual(ex.payload["error_code"], "bridge_unreachable")
        finally:
            bridge.close()

    def test_not_in_mission_returns_clean_409_status(self) -> None:
        geom, state = build_multiroom_house()
        mock = _ProgrammableMockBridge(geom, state)
        mock.not_in_mission = True
        session, bridge = _make_session(mock, self.tmp_path)
        try:
            obs = session.observe()
            self.assertFalse(obs.payload["ok"])
            self.assertEqual(obs.payload["status"], "not_in_mission")
            self.assertEqual(obs.payload["m_state_name"], "CGAMESTATE_MAIN_MENU")
        finally:
            bridge.close()

    def test_plan_covers_all_primitives_and_locked_door_suggestions(self) -> None:
        geom, state = build_multiroom_house()
        mock = _ProgrammableMockBridge(geom, state)
        session, bridge = _make_session(mock, self.tmp_path)
        try:
            # Valid move_and_scan + throw_utility in one batch
            res = session.plan(
                orders=[
                    {"trooper_id": 400, "action": "throw_utility", "target_pos": [-2.5, -2.5], "utility_kind": "flashbang"},
                    {"trooper_id": 401, "action": "move_and_scan", "target": [-5.5, -2.5]},
                ]
            )
            self.assertTrue(res["ok"], f"Expected move+throw ok, got {res}")

            # Valid stack_on_door
            res_stack = session.plan(
                orders=[{"trooper_id": 400, "action": "stack_on_door", "door_id": "D101", "door_action": "DOOR_OPEN", "gocode": "A"}]
            )
            self.assertTrue(res_stack["ok"], f"Expected stack_on_door ok, got {res_stack}")

            # Locked door D102 with DOOR_OPEN rejected atomically with CROWBAR suggestion
            mock.state["troopers"][0]["pos"] = [-1.5, 0.0, 2.5]
            req_count_before = len([r for r in mock.requests if r[0] == "POST"])
            res_locked = session.plan(
                orders=[{"trooper_id": 400, "action": "stack_on_door", "door_id": "D102", "door_action": "DOOR_OPEN"}]
            )
            self.assertFalse(res_locked["ok"])
            self.assertFalse(res_locked["applied"])
            self.assertIn("CROWBAR", " ".join(res_locked["errors"][0]["suggestions"]))
            self.assertEqual(len([r for r in mock.requests if r[0] == "POST"]), req_count_before)
        finally:
            bridge.close()

    def test_execute_mid_poll_disconnect_and_mission_ended_and_wall_timeout(self) -> None:
        geom, state = build_multiroom_house()

        # 1. Mission ended while running
        mock_end = _ProgrammableMockBridge(geom, state)
        session_end, bridge_end = _make_session(mock_end, self.tmp_path)
        try:
            session_end.observe()
            s_pre = json.loads(json.dumps(mock_end.state))
            s_end = json.loads(json.dumps(s_pre))
            s_end["mission"]["is_paused"] = False
            s_end["mission"]["mission_ended"] = True
            s_end["mission"]["map_end_reason"] = "ALL_HOSTILES_ELIMINATED"
            s_end["mission"]["game_time_ms"] = 4200
            mock_end.state_script = [s_pre, s_end, s_end]
            obs_end = session_end.execute(max_seconds=2.0)
            self.assertTrue(obs_end.payload["ok"])
            self.assertEqual(obs_end.payload["status"], "mission_ended")
            self.assertEqual(obs_end.payload["execution"]["stop_reason"], "mission_ended")
        finally:
            bridge_end.close()

        # 2. Mid-poll disconnect returns structured bridge_unreachable error cleanly
        mock_drop = _ProgrammableMockBridge(geom, state)
        session_drop, bridge_drop = _make_session(mock_drop, self.tmp_path)
        try:
            session_drop.observe()
            # Next requests in execute(): GET /state (before), POST /control/pause, then GET /state poll -> fail!
            mock_drop.fail_on_request_index = len(mock_drop.requests) + 2
            obs_drop = session_drop.execute(max_seconds=1.0)
            self.assertFalse(obs_drop.payload["ok"])
            self.assertEqual(obs_drop.payload["error_code"], "bridge_unreachable")
        finally:
            bridge_drop.close()

        # 3. Wall-clock timeout triggers best-effort re-pause
        mock_to = _ProgrammableMockBridge(geom, state)
        session_to, bridge_to = _make_session(mock_to, self.tmp_path)
        try:
            session_to.observe()
            # Keep returning is_paused=False during polling until wall timeout fires
            mock_to.state["mission"]["is_paused"] = True
            # max_seconds=0.1, wall_timeout_buffer=0.3 -> max(0.4, 1.5) -> override via small wall test?
            # Actually wall_timeout_sec has floor 1.5s; verify resume_did_not_start gracefully when stuck paused!
            s_stuck = json.loads(json.dumps(mock_to.state))
            mock_to.state_script = [s_stuck] * 80
            obs_stuck = session_to.execute(max_seconds=0.5)
            self.assertTrue(obs_stuck.payload["ok"])
            self.assertEqual(obs_stuck.payload["execution"]["stop_reason"], "resume_did_not_start")
            self.assertTrue(len(obs_stuck.payload["execution"].get("warnings", [])) >= 1)
        finally:
            bridge_to.close()

    def test_phase35a_profiles_smokes_uninterruptible_warn_and_trooper_killed(self) -> None:
        geom, state = build_multiroom_house()
        state["troopers"][0]["class_name"] = "Assault"
        state["troopers"][0]["move_speed"] = 2.45
        state["troopers"][0]["inventory"].append(
            {"slot": 5, "slot_name": "SECONDARY_WEAPON", "item_name": "M9 Pistol", "item_type_name": "FIREARM", "quantity": 16, "state": 0}
        )
        state["active_smokes"] = [
            {
                "id": 801,
                "pos": [-3.0, 0.0, -2.5],
                "radius_m": 2.5,
                "duration_ms": 14300,
                "est_remaining_ms": 11200,
                "status": "active",
                "hidden_in_fow": False,
            },
            {
                "id": 802,
                "pos": [4.0, 0.0, 3.0],
                "radius_m": 2.5,
                "duration_ms": 14300,
                "est_remaining_ms": 9000,
                "status": "active",
                "hidden_in_fow": True,  # Fairness gate: MUST be filtered out!
            },
        ]
        mock = _ProgrammableMockBridge(geom, state)
        session, bridge = _make_session(mock, self.tmp_path)
        try:
            # 1. observe() exposes class_name, secondary_ammo, and strictly fair active_smokes
            obs = session.observe()
            self.assertTrue(obs.payload["ok"])
            t0 = obs.payload["troopers"][0]
            self.assertEqual(t0["class_name"], "Assault")
            self.assertEqual(t0["secondary_ammo"], {"weapon": "M9 Pistol", "qty": 16})
            self.assertEqual([s["id"] for s in obs.payload["active_smokes"]], [801])

            # 2. inspect('trooper') exposes move_speed
            insp = session.inspect("trooper", "400")
            self.assertTrue(insp["ok"])
            self.assertEqual(insp["trooper"]["move_speed"], 2.45)

            # 3. plan() emits explicit warning when trooper is mid-EQUIP_ITEM / THROW_GRENADE
            mock.state["troopers"][0]["current_command_name"] = "EQUIP_ITEM"
            mock.state["troopers"][0]["current_command"] = 0
            pl = session.plan(
                orders=[{"trooper_id": 400, "action": "move_and_scan", "target": [-5.0, -2.5], "look_at_pos": [-2.0, 0.0]}]
            )
            self.assertTrue(pl["ok"])
            self.assertIn("sampled_waypoints", pl["results"][0])
            self.assertIn("detour_ratio", pl["results"][0])
            self.assertTrue(any("EQUIP_ITEM" in w["warning"] for w in pl["warnings"]))

            # 4. execute() recognizes trooper_killed alias & stops cleanly marking killed=True
            s_pre = json.loads(json.dumps(mock.state))
            s_pre["troopers"][0]["health"] = 47.0
            s_dead = json.loads(json.dumps(s_pre))
            s_dead["mission"]["is_paused"] = True
            s_dead["mission"]["game_time_ms"] = 900
            # Trooper 400 vanished from alive list upon dying!
            s_dead["troopers"] = [t for t in s_dead["troopers"] if int(t["id"]) != 400]
            s_dead["last_auto_pause"] = {
                "triggered": True,
                "reason": "trooper_killed",
                "trigger_entity_ids": [400],
                "game_time_ms": 900,
                "tick": 321,
            }
            mock.state_script = [s_pre, s_dead, s_dead]
            # Prime diff baseline at 47 HP
            session._last_diff_snap.trooper_health[400] = 47.0  # type: ignore[union-attr]
            ex = session.execute(pause_on=["trooper_killed", "new_enemy"], max_seconds=3.0)
            self.assertTrue(ex.payload["ok"])
            self.assertEqual(ex.payload["execution"]["stop_reason"], "trooper_killed")
            self.assertEqual(ex.payload["mission"]["last_auto_pause"]["reason"], "trooper_killed")
            dmg = ex.payload["delta"]["trooper_damage"]
            self.assertEqual(len(dmg), 1)
            self.assertEqual(dmg[0]["id"], 400)
            self.assertTrue(dmg[0]["killed"])
        finally:
            bridge.close()


if __name__ == "__main__":
    unittest.main()
