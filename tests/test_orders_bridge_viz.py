"""Offline unit tests for BridgeClient, wp_index projection, TacticalCompiler, and TacticalVisualizer."""

from __future__ import annotations

import json
import math
import tempfile
import unittest
from pathlib import Path
from typing import Any

import httpx
from PIL import Image

from tactics.bridge import BridgeClient, BridgeError, Snapshot
from tactics.geometry import MAX_ENGINE_INTERACT_DIST
from tactics.map_graph import ExplorationTracker, MapGraph
from tactics.orders import (
    PlannedAction,
    TacticalCompiler,
    project_actions_to_engine_waypoints,
)
from tactics.visualizer import TacticalVisualizer
from tests.fixtures import build_multiroom_house


class _MockBridgeServer:
    """In-memory mock mimicking dk2_ai_bridge v0.2.0-phase1b MoveAndSlide & ActionWP loopback."""

    def __init__(self, geometry: dict[str, Any], state: dict[str, Any]) -> None:
        self.geometry = geometry
        self.state = json.loads(json.dumps(state))
        self.next_action_id = 9000
        self.requests: list[tuple[str, str, Any]] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        body = json.loads(request.content.decode("utf-8")) if request.content else None
        self.requests.append((request.method, path, body))

        if path == "/health":
            return httpx.Response(200, json={"ok": True, "plugin_version": "0.2.0-phase1b", "timestamp_ok": True, "in_mission": True})
        if path == "/geometry":
            return httpx.Response(200, json=self.geometry)
        if path == "/state":
            return httpx.Response(200, json=self.state)
        if path == "/control/pause":
            if body and "paused" in body:
                self.state["mission"]["is_paused"] = bool(body["paused"])
            return httpx.Response(200, json={"ok": True, "pause_action": "called_pause"})
        if path == "/control/roe":
            for tr in self.state["troopers"]:
                if body.get("trooper_id") is None or int(tr["id"]) == int(body["trooper_id"]):
                    if "silent" in body:
                        tr["roe"]["silent"] = bool(body["silent"])
            return httpx.Response(200, json={"ok": True, "affected_troopers": 1})
        if path.startswith("/trooper/") and path.endswith("/path"):
            tid = int(path.split("/")[2])
            tr = next((t for t in self.state["troopers"] if int(t["id"]) == tid), None)
            if tr is None:
                return httpx.Response(404, json={"ok": False, "error": "trooper_not_found"})
            pts = body.get("points", [])
            if not pts:
                tr["path_points"] = []
                tr["waypoint_count"] = 0
                tr["action_waypoints"] = []
                return httpx.Response(200, json={"ok": True, "cleared": True, "waypoint_count": 0})
            # Simulate engine spline subdivision (3x denser waypoints with slight MoveAndSlide offset!)
            engine_pts: list[list[float]] = []
            prev = [float(tr["pos"][0]), float(tr["pos"][2])]
            for target in pts:
                tx, tz = float(target[0]), float(target[1])
                for s in range(1, 4):
                    t = s / 3.0
                    engine_pts.append([round(prev[0] + (tx - prev[0]) * t, 4), round(prev[1] + (tz - prev[1]) * t, 4)])
                prev = [tx, tz]
            tr["path_points"] = engine_pts
            tr["waypoint_count"] = len(engine_pts)
            tr["action_waypoints"] = []
            return httpx.Response(
                200,
                json={"ok": True, "cleared": False, "waypoint_count": len(engine_pts), "path_end": engine_pts[-1]},
            )
        if path.startswith("/trooper/") and path.endswith("/action"):
            tid = int(path.split("/")[2])
            tr = next((t for t in self.state["troopers"] if int(t["id"]) == tid), None)
            if tr is None:
                return httpx.Response(404, json={"ok": False, "error": "trooper_not_found"})
            wp_idx = int(body.get("wp_index", 0))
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
                "gocode_name": str(body.get("gocode", "NONE")).upper(),
                "disabled": False,
                "invalid": False,
                "triggered": False,
            }
            tr["action_waypoints"].append(act_entry)
            return httpx.Response(200, json={"ok": True, "trooper_id": tid, "sent_action": act_entry})
        if path.startswith("/gocode/"):
            code = path.split("/")[2].upper()
            return httpx.Response(200, json={"ok": True, "gocode": code, "matching_waypoints": 1, "triggered": True})
        return httpx.Response(404, json={"ok": False, "error": "not_found"})


class TestOrdersBridgeVisualizer(unittest.TestCase):
    def setUp(self) -> None:
        self.geom, self.state = build_multiroom_house()
        self.mg = MapGraph(self.geom, self.state)
        self.tracker = ExplorationTracker(self.mg)
        self.tracker.update(self.state)

    def test_snapshot_save_and_load_roundtrip(self) -> None:
        snap = Snapshot(state=self.state, geometry=self.geom, health={"ok": True})
        with tempfile.TemporaryDirectory() as tmp:
            p = snap.save(Path(tmp) / "snap.json")
            loaded = Snapshot.load(p)
            self.assertEqual(loaded.geometry["map"]["map_xml"], self.geom["map"]["map_xml"])
            self.assertEqual(len(loaded.state["troopers"]), 2)

    def test_project_actions_to_engine_waypoints_monotonic_and_dist_guard(self) -> None:
        d101 = self.mg.door_by_entity_id(101)
        assert d101 is not None
        # Dense engine points running from y=-3.0 south past door center (y=-0.625) to y=+2.0
        engine_pts = [(d101.center[0] - 0.8, -3.0 + 0.1 * k) for k in range(51)]
        stack_approx = (d101.center[0] - 0.8, d101.center[1] - 0.65)
        entry_approx = (d101.center[0] - 0.8, d101.center[1] + 1.5)

        planned = [
            PlannedAction("LOOK_AT_DIR", desired_pos=stack_approx, direction=(0.0, 1.0)),
            PlannedAction("WAIT_FOR_GOCODE", desired_pos=stack_approx, gocode="A", place_before_next=True),
            PlannedAction("DOOR_OPEN", desired_pos=stack_approx, target_id=101),
            PlannedAction("LOOK_AT_DIR", desired_pos=entry_approx, direction=(-1.0, 0.0)),
        ]
        projected, errors = project_actions_to_engine_waypoints(planned, engine_pts, map_graph=self.mg)
        self.assertEqual(errors, [])
        self.assertEqual(len(projected), 4)
        # Strictly monotonic AND distinct wp_index slots (LookAt < WaitForGoCode < DoorOpen < EntryLookAt)
        self.assertLess(projected[0].wp_index, projected[1].wp_index)
        self.assertLess(projected[1].wp_index, projected[2].wp_index)
        self.assertLess(projected[2].wp_index, projected[3].wp_index)
        assert projected[2].target_distance_m is not None
        self.assertLessEqual(projected[2].target_distance_m, MAX_ENGINE_INTERACT_DIST)

        # If ALL engine waypoints are > 2.48m away from target door, projection MUST reject!
        far_pts = [(-6.5, -5.0), (-6.0, -5.0)]
        _proj_bad, bad_errors = project_actions_to_engine_waypoints(
            [PlannedAction("DOOR_OPEN", desired_pos=(-6.0, -5.0), target_id=101)],
            far_pts,
            map_graph=self.mg,
        )
        self.assertTrue(len(bad_errors) >= 1)

    def test_prechecks_reject_invalid_orders_cleanly(self) -> None:
        compiler = TacticalCompiler(self.mg, exploration=self.tracker)

        # 1. Unknown trooper
        c1 = compiler.compile_move_and_scan(self.state, 999, (-4.0, -2.0))
        self.assertFalse(c1.ok)
        self.assertIn("not found", c1.errors[0].lower())

        # 2. Unreachable target behind closed doors without passable_door_ids
        c2 = compiler.compile_move_and_scan(self.state, 400, (-4.0, 3.0))
        self.assertFalse(c2.ok)
        self.assertIn("unreachable", c2.errors[0].lower())

        # 3. DOOR_OPEN / DOOR_KICK on locked door D102 rejected
        # Place trooper inside SW room adjacent to locked D102
        state_sw = json.loads(json.dumps(self.state))
        state_sw["troopers"][0]["pos"] = [-1.5, 0.0, 2.5]
        state_sw["troopers"][1]["pos"] = [-1.5, 0.0, 3.5]
        c3 = compiler.compile_stack_on_door(state_sw, 400, 102, action="DOOR_OPEN")
        self.assertFalse(c3.ok)
        self.assertIn("locked", c3.errors[0].lower())

        # 4. CROWBAR (reusable, quantity=0 in DK2!) ACCEPTED on Trooper #400 for locked door D102
        c4 = compiler.compile_stack_on_door(state_sw, 400, 102, action="CROWBAR")
        self.assertTrue(c4.ok, f"Expected CROWBAR to pass precheck, got errors={c4.errors}")

        # 5. Depleted EXPLOSIVE_CHARGE (quantity=0) REJECTED on Trooper #401
        c5 = compiler.compile_stack_on_door(state_sw, 401, 102, action="PLANT_EXPLOSIVES")
        self.assertFalse(c5.ok)
        self.assertIn("lacks required", c5.errors[0].lower())

        # 6. Depleted Flashbang (quantity=0) REJECTED on Trooper #401
        c6 = compiler.compile_throw_utility(self.state, 401, (-3.0, -2.5), utility_kind="flashbang")
        self.assertFalse(c6.ok)

        # 7. Valid Flashbang throw with LOS ACCEPTED on Trooper #400, but wall-blocked throw REJECTED
        c7_ok = compiler.compile_throw_utility(self.state, 400, (-2.5, -2.5), utility_kind="flashbang")
        self.assertTrue(c7_ok.ok, f"Expected open-room flashbang OK, got {c7_ok.errors}")
        c7_wall = compiler.compile_throw_utility(self.state, 400, (-4.0, 3.0), utility_kind="flashbang")
        self.assertFalse(c7_wall.ok)
        self.assertIn("trajectory", c7_wall.errors[0].lower())

    def test_breach_and_enter_end_to_end_with_mock_bridge_and_remapped_wp_index(self) -> None:
        mock_srv = _MockBridgeServer(self.geom, self.state)
        http_client = httpx.Client(transport=httpx.MockTransport(mock_srv.handler))
        with BridgeClient("http://127.0.0.1:18765", client=http_client) as bridge:
            compiler = TacticalCompiler(self.mg, bridge=bridge, exploration=self.tracker)

            res = compiler.breach_and_enter(
                self.state,
                400,
                101,
                entry_direction="right",
                breach_action="DOOR_OPEN",
                gocode="A",
                execute=True,
            )
            assert not isinstance(res, list)
            self.assertTrue(res.ok, f"Expected execution ok, errors={res.errors}")
            # Engine subdivided path should be denser than Python polyline
            self.assertGreater(len(res.engine_path_points), len(res.compiled.polyline))

            # Verify POST /path happened BEFORE any POST /action
            req_paths = [f"{m} {p}" for m, p, _b in mock_srv.requests]
            first_path_idx = req_paths.index("POST /trooper/400/path")
            first_action_idx = next(i for i, rp in enumerate(req_paths) if rp == "POST /trooper/400/action")
            self.assertLess(first_path_idx, first_action_idx)

            # Verify every projected action synced & door action lies within <= 2.48m of D101
            self.assertTrue(all(r.get("synced") for r in res.action_results))
            door_proj = next(p for p in res.projected_actions if p.planned.action_type == "DOOR_OPEN")
            assert door_proj.target_distance_m is not None
            self.assertLessEqual(door_proj.target_distance_m, MAX_ENGINE_INTERACT_DIST)

            # Verify hold_angle + ROE + gocode execution on wingman #401
            hold_res = compiler.hold_angle(self.state, 401, door_id=101, silent=True, execute=True)
            self.assertTrue(hold_res.ok, f"Expected hold_angle ok, errors={hold_res.errors}")
            go_resp = bridge.execute_gocode("A")
            self.assertTrue(go_resp["triggered"])

            # Verify BridgeError on invalid trooper endpoint
            with self.assertRaises(BridgeError) as ctx:
                bridge.set_path(9999, [[0.0, 0.0]])
            self.assertEqual(ctx.exception.status_code, 404)

    def test_visualizer_renders_valid_png_with_all_overlays(self) -> None:
        compiler = TacticalCompiler(self.mg, exploration=self.tracker)
        ord1 = compiler.compile_breach_and_enter(self.state, 400, 101, entry_direction="right", gocode="A")
        ord2 = compiler.compile_hold_angle(self.state, 401, door_id=101)
        self.assertTrue(ord1.ok and ord2.ok)

        viz = TacticalVisualizer(scale_px_per_cell=12)
        with tempfile.TemporaryDirectory() as tmp:
            out_png = Path(tmp) / "debug_overlay.png"
            img = viz.render(
                self.mg,
                state=self.state,
                exploration=self.tracker,
                compiled_orders=[ord1, ord2],
                out_path=out_png,
            )
            self.assertTrue(out_png.exists())
            self.assertGreater(out_png.stat().st_size, 5000)
            with Image.open(out_png) as reopened:
                self.assertEqual(reopened.mode, "RGB")
                self.assertEqual(reopened.size, img.size)
                self.assertGreaterEqual(reopened.width, self.mg.width * 12)

    def test_real_phase1b_wooddoors_state_inventory_compatibility(self) -> None:
        report_path = Path("reports/smoke_phase1b.json")
        if not report_path.exists():
            self.skipTest("reports/smoke_phase1b.json not present locally")
        data = json.loads(report_path.read_text(encoding="utf-8"))
        real_state = data["state_initial"]

        from tactics.orders import _find_matching_inventory_slot, _find_playable_trooper

        tr, err = _find_playable_trooper(real_state, 400)
        self.assertIsNone(err)
        assert tr is not None

        # Real wooddoorsareeasy.xml Ranger loadout: Flashbang(2), Frag(2), Crowbar(qty=0 reusable)
        fb_slot, fb_err = _find_matching_inventory_slot(tr, "THROW_GRENADE", preferred_name_substr="flashbang")
        self.assertIsNone(fb_err)
        self.assertEqual(fb_slot, "UTILITY_POUCH1")

        frag_slot, frag_err = _find_matching_inventory_slot(tr, "THROW_GRENADE", preferred_name_substr="frag")
        self.assertIsNone(frag_err)
        self.assertEqual(frag_slot, "UTILITY_POUCH2")

        cb_slot, cb_err = _find_matching_inventory_slot(tr, "CROWBAR")
        self.assertIsNone(cb_err)
        self.assertEqual(cb_slot, "SUPPORT_GEAR3")

        exp_slot, exp_err = _find_matching_inventory_slot(tr, "PLANT_EXPLOSIVES")
        self.assertIsNone(exp_slot)
        self.assertIsNotNone(exp_err)

    def test_real_wooddoors_snapshot_regression_walls_pie_and_staggered_stack(self) -> None:
        snap_path = Path("reports/snapshot_wooddoors.json")
        if not snap_path.exists():
            self.skipTest("reports/snapshot_wooddoors.json not present locally")

        snap = Snapshot.load(snap_path)
        mg = MapGraph(snap.geometry, snap.state)
        tracker = ExplorationTracker(mg)
        tracker.update(snap.state)

        # 1. Wall outlines MUST be translated by wall['pos'] into [-8.3, 8.3] x [-4.8, 4.8] world bounds
        self.assertGreaterEqual(len(mg.wall_outlines), 10)
        for poly in mg.wall_outlines:
            for wx, wz in poly:
                self.assertGreaterEqual(wx, -8.5)
                self.assertLessEqual(wx, 8.5)
                self.assertGreaterEqual(wz, -5.0)
                self.assertLessEqual(wz, 5.0)

        # 2. Lead breacher (400) stacks tighter than staggered overwatch/followup (401)
        compiler = TacticalCompiler(mg, exploration=tracker)
        lead = compiler.compile_breach_and_enter(
            snap.state, 400, 212, entry_direction="right", breach_action="DOOR_OPEN", gocode="A", depth_meters=2.1
        )
        self.assertTrue(lead.ok, f"lead failed: {lead.errors}")
        wing = compiler.compile_breach_and_enter(
            snap.state,
            401,
            212,
            entry_direction="left",
            breach_action=None,
            stack_side="left",
            stack_standoff_normal=1.45,
            gocode="B",
            depth_meters=2.0,
        )
        self.assertTrue(wing.ok, f"wing failed: {wing.errors}")

        d212 = mg.door_by_entity_id(212)
        assert d212 is not None
        lead_dn = abs(lead.metadata["stack_pos"][1] - d212.center[1])
        wing_dn = abs(wing.metadata["stack_pos"][1] - d212.center[1])
        self.assertLessEqual(lead.metadata["door_dist_m"], MAX_ENGINE_INTERACT_DIST)
        self.assertLess(lead_dn, 0.85, f"Expected tight breacher stack dn<0.85m, got {lead_dn:.3f}m")
        self.assertGreater(wing_dn, lead_dn + 0.35, f"Expected staggered wingman dn ({wing_dn:.3f}m) > lead ({lead_dn:.3f}m)")

        # 3. Post-breach entry LookAts MUST NOT stare back at passed doorway D212!
        for label, order in (("lead", lead), ("wing", wing)):
            entry_looks = [a for a in order.planned_actions if a.reason.startswith("entry_")]
            self.assertGreaterEqual(len(entry_looks), 1, f"{label} should have entry LookAt actions")
            for act in entry_looks:
                self.assertNotIn("D212", act.reason, f"{label} entry LookAt stared back at D212: {act}")
                assert act.direction is not None
                # Entering south (+Z), muzzle must NOT point straight north back out the door (dz < -0.5)
                self.assertGreaterEqual(act.direction[1], -0.45, f"{label} entry LookAt pointed backward: {act}")

    def test_move_and_scan_sustained_aiming_crouch_idempotency_and_azil_detour(self) -> None:
        compiler = TacticalCompiler(self.mg, exploration=self.tracker)

        # 1. Sustained look_at_pos emits start + intermediate + end LOOK_AT_POINT waypoints
        ord_pt = compiler.compile_move_and_scan(
            self.state, 400, (-1.0, -2.5), look_at_pos=(-2.0, 2.0), crouch=None
        )
        self.assertTrue(ord_pt.ok, f"Expected ok, got {ord_pt.errors}")
        pt_looks = [a for a in ord_pt.planned_actions if a.action_type == "LOOK_AT_POINT"]
        self.assertGreaterEqual(len(pt_looks), 3)
        self.assertEqual(pt_looks[0].desired_pos, ord_pt.polyline[0])
        self.assertEqual(pt_looks[-1].wp_index_hint, -1)
        self.assertIn("sampled_waypoints", ord_pt.metadata)
        self.assertIn("detour_ratio", ord_pt.metadata)

        # 2. Sustained look_dir emits LOOK_AT_DIR_LOCKED stations along the path
        ord_dir = compiler.compile_move_and_scan(
            self.state, 400, (-1.0, -2.5), look_dir=(1.0, 0.0), crouch=False
        )
        self.assertTrue(ord_dir.ok)
        dir_looks = [a for a in ord_dir.planned_actions if a.action_type == "LOOK_AT_DIR_LOCKED"]
        self.assertGreaterEqual(len(dir_looks), 3)
        # Already standing -> NO CROUCH_TOGGLE emitted!
        self.assertEqual([a for a in ord_dir.planned_actions if a.action_type == "CROUCH_TOGGLE"], [])

        # Already crouched with crouch=True -> NO CROUCH_TOGGLE; crouch=False -> ONE CROUCH_TOGGLE
        st_crouch = json.loads(json.dumps(self.state))
        st_crouch["troopers"][0]["crouched"] = True
        ord_same = compiler.compile_move_and_scan(st_crouch, 400, (-5.0, -2.5), crouch=True)
        self.assertEqual([a for a in ord_same.planned_actions if a.action_type == "CROUCH_TOGGLE"], [])
        ord_stand = compiler.compile_move_and_scan(st_crouch, 400, (-5.0, -2.5), crouch=False)
        self.assertEqual(len([a for a in ord_stand.planned_actions if a.action_type == "CROUCH_TOGGLE"]), 1)

        # 3. Real wooddoorsareeasy.xml AZIL detour regression: [3.59, -0.53] -> [5.35, -0.35]
        snap_path = Path("reports/snapshot_wooddoors.json")
        if snap_path.exists():
            snap = Snapshot.load(snap_path)
            mg_real = MapGraph(snap.geometry, snap.state)
            st_azil = json.loads(json.dumps(snap.state))
            st_azil["troopers"][0]["pos"] = [3.59, 0.0, -0.53]
            comp_real = TacticalCompiler(mg_real)
            azil_ord = comp_real.compile_move_and_scan(
                st_azil, 400, (5.35, -0.35), look_at_pos=(-7.38, 0.88)
            )
            self.assertTrue(azil_ord.ok, f"Expected AZIL detour order ok, got {azil_ord.errors}")
            self.assertGreater(azil_ord.metadata["detour_ratio"], 1.8)
            self.assertGreaterEqual(len(azil_ord.metadata["sampled_waypoints"]), 3)
            joined_warns = " ".join(azil_ord.warnings).lower()
            self.assertIn("detour_ratio", joined_warns)
            self.assertIn("obstacle", joined_warns)

    def test_visualizer_renders_active_and_inflight_smokes(self) -> None:
        state_smk = json.loads(json.dumps(self.state))
        state_smk["active_smokes"] = [
            {
                "id": 701,
                "pos": [-3.0, 0.0, -2.5],
                "radius_m": 2.5,
                "duration_ms": 14300,
                "est_remaining_ms": 9500,
                "status": "active",
                "hidden_in_fow": False,
            },
            {
                "id": 702,
                "pos": [-1.5, 0.0, -2.5],
                "radius_m": 2.0,
                "duration_ms": 14300,
                "est_remaining_ms": 14300,
                "status": "in_flight",
                "hidden_in_fow": False,
            },
            {
                "id": 703,
                "pos": [3.0, 0.0, 3.0],
                "radius_m": 2.5,
                "duration_ms": 14300,
                "est_remaining_ms": 10000,
                "status": "active",
                "hidden_in_fow": True,  # MUST be skipped
            },
        ]
        viz = TacticalVisualizer(scale_px_per_cell=12)
        img_plain = viz.render(self.mg, state=self.state, exploration=self.tracker)
        img_smoke = viz.render(self.mg, state=state_smk, exploration=self.tracker)
        # Pixel output around visible smoke (-3.0, -2.5) must differ; hidden smoke (3.0, 3.0) must match!
        px_vis = (int((-3.0 / self.mg.cell_size + self.mg.origin_offset[0]) * 12), viz.header_px + int((-2.5 / self.mg.cell_size + self.mg.origin_offset[1]) * 12))
        px_hid = (int((3.0 / self.mg.cell_size + self.mg.origin_offset[0]) * 12), viz.header_px + int((3.0 / self.mg.cell_size + self.mg.origin_offset[1]) * 12))
        self.assertNotEqual(img_plain.getpixel(px_vis), img_smoke.getpixel(px_vis))
        self.assertEqual(img_plain.getpixel(px_hid), img_smoke.getpixel(px_hid))


if __name__ == "__main__":
    unittest.main()
