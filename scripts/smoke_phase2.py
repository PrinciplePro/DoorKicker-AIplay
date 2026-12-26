r"""Phase 2 end-to-end tactical smoke script & offline snapshot recorder.

Usage (from project root with .venv):
  1. Read-only snapshot + tactical overlay capture (never mutates game state):
       .\.venv\Scripts\python.exe scripts\smoke_phase2.py --record-only

  2. Full no-LLM multi-trooper tactical smoke on wooddoorsareeasy.xml (or any unlocked mission):
       .\.venv\Scripts\python.exe scripts\smoke_phase2.py
"""

from __future__ import annotations

import argparse
import json
import math
import sys
import time
from pathlib import Path
from typing import Any

# Ensure project root is importable when invoked as `python scripts/smoke_phase2.py`
_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from tactics import (
    BridgeClient,
    CompiledOrder,
    ExplorationTracker,
    MapGraph,
    Portal,
    TacticalCompiler,
    TacticalVisualizer,
    find_path,
)


def _find_trooper(state: dict[str, Any], trooper_id: int) -> dict[str, Any]:
    for tr in state.get("troopers", []):
        if int(tr["id"]) == trooper_id:
            return tr
    raise RuntimeError(f"Trooper #{trooper_id} missing from /state.")


def _pick_front_door(
    mg: MapGraph,
    tracker: ExplorationTracker,
    state: dict[str, Any],
    preferred_door_id: int | None,
) -> Portal:
    if preferred_door_id is not None:
        door = mg.door_by_entity_id(preferred_door_id)
        if door is None:
            raise RuntimeError(f"Requested --door-id={preferred_door_id} not found in MapGraph.")
        return door

    troopers = [t for t in state.get("troopers", []) if t.get("playable") and float(t.get("health", 0.0)) > 0.0]
    if not troopers:
        raise RuntimeError("No playable alive troopers in /state.")

    trooper_pts = [(float(t["pos"][0]), float(t["pos"][2])) for t in troopers]
    start_rooms = {mg.room_at(*pt) for pt in trooper_pts}
    start_rooms.discard(None)

    candidates: list[tuple[tuple[float, float, float], Portal]] = []
    for portal in mg.doors():
        if portal.opened or portal.destroyed or portal.entity_id is None:
            continue
        # Must border a room occupied by our squad (or be reachable directly from a trooper).
        touches_start = (portal.room_a in start_rooms) or (portal.room_b in start_rooms)
        other_room = None
        if portal.room_a in start_rooms:
            other_room = portal.room_b
        elif portal.room_b in start_rooms:
            other_room = portal.room_a

        min_dist = min(math.hypot(pt[0] - portal.center[0], pt[1] - portal.center[1]) for pt in trooper_pts)
        other_cov = 1.0
        if other_room is not None and other_room in mg.rooms:
            other_cov = float(tracker.room_status(other_room, max_blind_spots=0)["coverage"])

        # Prefer: touches starting room > unlocked > lower coverage on far room > closer distance.
        key = (
            0.0 if touches_start else 1.0,
            0.0 if not portal.locked else 1.0,
            other_cov,
            min_dist,
        )
        candidates.append((key, portal))

    if not candidates:
        # Fallback to any open/remaining door if all are already opened
        all_doors = mg.doors()
        if not all_doors:
            raise RuntimeError("Map has no building doors in /geometry.")
        return all_doors[0]

    candidates.sort(key=lambda item: item[0])
    return candidates[0][1]


def _run_record_only(bridge: BridgeClient, args: argparse.Namespace) -> int:
    print(f"=== Phase 2 Record-Only Snapshot ({bridge.base_url}) ===")
    health = bridge.wait_for_health(timeout_sec=args.wait_health_sec)
    print(
        f"[1/3] /health OK: ver={health.get('plugin_version')} ts_ok={health.get('timestamp_ok')} "
        f"state={health.get('m_state_name')}/{health.get('m_game_state_name')}"
    )
    if not health.get("in_mission") and health.get("m_game_state_name") != "GAMESTATE_ENDED":
        print("      Waiting for active mission to load...")
        bridge.wait_for_mission(timeout_sec=args.wait_mission_sec)

    snap = bridge.capture_snapshot(include_fov=True, include_health=True)
    snap_path = snap.save(args.snapshot_out)
    print(f"[2/3] Snapshot saved: {snap_path.resolve()}")

    mg = MapGraph(snap.geometry, snap.state)
    tracker = ExplorationTracker(mg)
    fov_stats = tracker.update(snap.state)

    viz = TacticalVisualizer(scale_px_per_cell=args.scale)
    overlay_path = Path(args.overlay_out)
    viz.render(
        mg,
        state=snap.state,
        exploration=tracker,
        title=f"DK2 Snapshot | {mg.map_xml} | Rooms={len(mg.rooms)} Doors={len(mg.doors())}",
        out_path=overlay_path,
    )
    print(f"[3/3] Overlay rendered: {overlay_path.resolve()}")
    print(
        f"      Map={mg.map_xml} grid={mg.width}x{mg.height} rooms={len(mg.rooms)} "
        f"doors={len(mg.doors())} windows={len(mg.windows())} fov_troopers={fov_stats['troopers_with_fov']}"
    )
    for rid, rinfo in tracker.all_room_status().items():
        r = mg.rooms[rid]
        print(
            f"      {rid}: area={r.area_m2:.1f}m^2 portals={r.portal_ids} "
            f"status={rinfo['status']} ({int(round(rinfo['coverage'] * 100))}%)"
        )
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Phase 2 no-LLM tactical planner smoke test & offline snapshot recorder."
    )
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=18765)
    parser.add_argument(
        "--record-only",
        action="store_true",
        help="Read-only mode: record full (state?include_fov=1, geometry) snapshot and overlay PNG without writing orders.",
    )
    parser.add_argument("--door-id", type=int, default=None, help="Optional explicit door ID to breach/enter.")
    parser.add_argument(
        "--breach-action",
        choices=["DOOR_OPEN", "DOOR_KICK", "AUTO"],
        default="DOOR_OPEN",
        help="Breach action for lead trooper (default: DOOR_OPEN).",
    )
    parser.add_argument("--single-trooper", action="store_true", help="Only command lead trooper even if squad has >=2.")
    parser.add_argument("--wait-health-sec", type=float, default=15.0)
    parser.add_argument("--wait-mission-sec", type=float, default=90.0)
    parser.add_argument("--watch-sec", type=float, default=22.0)
    parser.add_argument("--max-run-ms", type=int, default=18000)
    parser.add_argument("--scale", type=int, default=18, help="Pixels per 0.25m cell in overlay PNG.")
    parser.add_argument("--snapshot-out", default="reports/snapshot_wooddoors.json")
    parser.add_argument("--overlay-out", default="reports/phase2_overlay.png")
    parser.add_argument("--out", default="reports/smoke_phase2.json")
    args = parser.parse_args()

    base_url = f"http://{args.host}:{args.port}"
    with BridgeClient(base_url=base_url) as bridge:
        if args.record_only:
            return _run_record_only(bridge, args)

        print(f"=== Phase 2 Tactical Smoke Test ({base_url}) ===")
        report: dict[str, Any] = {
            "ok": False,
            "assertions": {},
            "orders": [],
            "timeline": [],
        }

        # 1. Health & unlocked mission ready
        health = bridge.wait_for_health(timeout_sec=args.wait_health_sec)
        print(
            f"[1/7] /health OK: ver={health.get('plugin_version')} ts_ok={health.get('timestamp_ok')} "
            f"state={health.get('m_state_name')}/{health.get('m_game_state_name')}"
        )
        if not health.get("timestamp_ok"):
            print("FAIL: PE timestamp mismatch.", file=sys.stderr)
            return 2

        health_mission = bridge.wait_for_mission(timeout_sec=args.wait_mission_sec)
        report["health_mission"] = health_mission

        # Ensure paused and configure full auto-pause safeguards
        pause_cfg = bridge.set_pause(
            paused=True,
            reset_seen_enemies=True,
            auto_pause_events={
                "new_enemy": True,
                "trooper_injured": True,
                "trooper_path_done": True,
                "mission_ended": True,
            },
            max_run_ms=args.max_run_ms,
        )
        report["pause_config"] = pause_cfg
        bridge.wait_pause_state(True, timeout_sec=1.5)

        # 2. Capture full initial (state?include_fov=1, geometry) snapshot & build MapGraph
        snap0 = bridge.capture_snapshot(include_fov=True, include_health=True)
        snap_path = snap0.save(args.snapshot_out)
        report["snapshot_path"] = str(snap_path.resolve())

        mg = MapGraph(snap0.geometry, snap0.state)
        tracker = ExplorationTracker(mg)
        tracker.update(snap0.state)
        report["map_topology_initial"] = mg.summary_dict()
        report["exploration_initial"] = tracker.all_room_status()

        mission0 = snap0.state.get("mission", {})
        print(
            f"[2/7] Mission={mission0.get('map_xml')} grid={mg.width}x{mg.height} "
            f"rooms={len(mg.rooms)} doors={len(mg.doors())} windows={len(mg.windows())}"
        )

        # Clear any pre-existing leftover paths on playable troopers
        playable = [t for t in snap0.state.get("troopers", []) if t.get("playable") and float(t.get("health", 0.0)) > 0.0]
        if not playable:
            raise RuntimeError("No playable alive troopers found.")
        for tr in playable:
            if int(tr.get("waypoint_count", 0)) > 0:
                bridge.clear_path(int(tr["id"]))

        state_clean = bridge.get_state(include_fov=True)
        tracker.update(state_clean)

        # 3. Dynamically select front breach door & compile 2-man CQB breach plan (zero hardcoded coords!)
        target_door = _pick_front_door(mg, tracker, state_clean, args.door_id)
        assert target_door.entity_id is not None
        door_id = target_door.entity_id

        playable_sorted = sorted(
            [t for t in state_clean.get("troopers", []) if t.get("playable") and float(t.get("health", 0.0)) > 0.0],
            key=lambda t: math.hypot(
                float(t["pos"][0]) - target_door.center[0],
                float(t["pos"][2]) - target_door.center[1],
            ),
        )
        lead = playable_sorted[0]
        lead_id = int(lead["id"])
        print(
            f"[3/7] Auto-selected target door {target_door.portal_id} ({target_door.template_name}) "
            f"at {target_door.center} linking {target_door.room_a} <-> {target_door.room_b}"
        )

        compiler = TacticalCompiler(mg, bridge=bridge, exploration=tracker)
        compiled_list: list[CompiledOrder] = []
        commanded_ids: list[int] = []

        # Lead trooper: stack off-funnel -> Go-Code A -> breach/open -> enter right with auto-pie
        lead_compiled = compiler.compile_breach_and_enter(
            state_clean,
            lead_id,
            door_id,
            entry_direction="right",
            breach_action=args.breach_action,
            stack_side="auto",
            gocode="A",
            depth_meters=2.1,
        )
        if not lead_compiled.ok:
            raise RuntimeError(f"Lead trooper breach_and_enter precheck failed: {lead_compiled.errors}")
        compiled_list.append(lead_compiled)

        lead_exec = compiler.execute(lead_compiled)
        commanded_ids.append(lead_id)
        report["orders"].append(
            {
                "role": "breacher",
                "trooper_id": lead_id,
                "order": lead_compiled.order_name,
                "metadata": lead_compiled.metadata,
                "ok": lead_exec.ok,
                "errors": lead_exec.errors,
                "engine_waypoints": len(lead_exec.engine_path_points),
                "projected_actions": [
                    {
                        "type": p.planned.action_type,
                        "wp_index": p.wp_index,
                        "proj_err_m": p.projection_error_m,
                        "target_dist_m": p.target_distance_m,
                        "reason": p.planned.reason,
                    }
                    for p in lead_exec.projected_actions
                ],
            }
        )
        print(
            f"      Lead #{lead_id} ({lead.get('name')}): ok={lead_exec.ok} stack={lead_compiled.metadata.get('stack_side')} "
            f"door_dist={lead_compiled.metadata.get('door_dist_m')}m "
            f"engine_wps={len(lead_exec.engine_path_points)} actions={len(lead_exec.projected_actions)}"
        )
        if not lead_exec.ok:
            raise RuntimeError(f"Lead trooper execution failed: {lead_exec.errors}")

        # Second trooper (if available): overwatch & staggered dynamic entry left on Go-Code B
        # Holding Wingman on Go-Code B ensures Breacher opens the door and enters FIRST under live
        # overwatch before Wingman flows in behind on Go-Code B (prevents overtaking the breacher!).
        wingman_id: int | None = None
        wingman_uses_gocode_b = False
        if len(playable_sorted) >= 2 and not args.single_trooper:
            wingman = playable_sorted[1]
            wingman_id = int(wingman["id"])
            lead_side = lead_compiled.metadata.get("stack_side", "auto")
            opp_side = "left" if lead_side == "right" else ("right" if lead_side == "left" else "auto")

            wing_compiled = compiler.compile_breach_and_enter(
                state_clean,
                wingman_id,
                door_id,
                entry_direction="left",
                breach_action=None,
                stack_side=opp_side,  # type: ignore[arg-type]
                stack_standoff_normal=1.45,
                gocode="B",
                depth_meters=2.0,
            )
            if not wing_compiled.ok:
                # Fallback to hold_angle covering the doorway on Go-Code B if cramped geometry prevents follow-in
                wing_compiled = compiler.compile_hold_angle(
                    state_clean,
                    wingman_id,
                    door_id=door_id,
                    gocode="B",
                )
            if wing_compiled.ok:
                wingman_uses_gocode_b = True
                compiled_list.append(wing_compiled)
                wing_exec = compiler.execute(wing_compiled)
                commanded_ids.append(wingman_id)
                report["orders"].append(
                    {
                        "role": "overwatch_followup",
                        "trooper_id": wingman_id,
                        "order": wing_compiled.order_name,
                        "metadata": wing_compiled.metadata,
                        "ok": wing_exec.ok,
                        "errors": wing_exec.errors,
                        "engine_waypoints": len(wing_exec.engine_path_points),
                        "projected_actions": [
                            {
                                "type": p.planned.action_type,
                                "wp_index": p.wp_index,
                                "proj_err_m": p.projection_error_m,
                                "target_dist_m": p.target_distance_m,
                                "reason": p.planned.reason,
                            }
                            for p in wing_exec.projected_actions
                        ],
                    }
                )
                print(
                    f"      Wingman #{wingman_id} ({wingman.get('name')}): order={wing_compiled.order_name} "
                    f"ok={wing_exec.ok} engine_wps={len(wing_exec.engine_path_points)} "
                    f"actions={len(wing_exec.projected_actions)}"
                )
                if not wing_exec.ok:
                    raise RuntimeError(f"Wingman execution failed: {wing_exec.errors}")

        # 4. Render pre-execution tactical overlay (showing planned paths, stack spots, LookAts)
        viz = TacticalVisualizer(scale_px_per_cell=args.scale)
        state_planned = bridge.get_state(include_fov=True)
        overlay_before = Path(args.overlay_out).with_name(f"{Path(args.overlay_out).stem}_before.png")
        viz.render(
            mg,
            state=state_planned,
            exploration=tracker,
            compiled_orders=compiled_list,
            title=f"Phase 2 Plan (Pre-Breach) | {mg.map_xml} | Target={target_door.portal_id}",
            out_path=overlay_before,
        )
        viz.render(
            mg,
            state=state_planned,
            exploration=tracker,
            compiled_orders=compiled_list,
            title=f"Phase 2 Plan | {mg.map_xml} | Target={target_door.portal_id}",
            out_path=args.overlay_out,
        )
        print(f"[4/7] Pre-plan overlay written: {overlay_before.resolve()}")

        # 5. Unpause and wait for commanded troopers to stage on Go-Code A
        bridge.set_pause(paused=False)
        resumed = bridge.wait_pause_state(False, timeout_sec=2.0)
        report["assertions"]["resumed_ok"] = resumed
        print(f"[5/7] Unpaused (resumed={resumed}); staging squad on Go-Code A...")

        start_positions = {
            tid: (float(_find_trooper(state_clean, tid)["pos"][0]), float(_find_trooper(state_clean, tid)["pos"][2]))
            for tid in commanded_ids
        }
        wait_origins: dict[int, tuple[float, float] | None] = {}
        for tid in commanded_ids:
            tr_p = _find_trooper(state_planned, tid)
            wait_act = next(
                (a for a in tr_p.get("action_waypoints", []) if a.get("type_name") == "WAIT_FOR_GOCODE"),
                None,
            )
            wait_origins[tid] = (
                (float(wait_act["origin"][0]), float(wait_act["origin"][2])) if wait_act is not None else None
            )
        max_moved = {tid: 0.0 for tid in commanded_ids}

        stage_deadline = time.monotonic() + min(12.0, args.watch_sec * 0.5)
        staged_ready = False
        while time.monotonic() < stage_deadline:
            st = bridge.get_state(include_fov=True)
            tracker.update(st)
            all_waiting = True
            for tid in commanded_ids:
                tr = _find_trooper(st, tid)
                tx, tz = float(tr["pos"][0]), float(tr["pos"][2])
                d = math.hypot(tx - start_positions[tid][0], tz - start_positions[tid][1])
                max_moved[tid] = max(max_moved[tid], d)
                w_orig = wait_origins.get(tid)
                dist_wait = math.hypot(tx - w_orig[0], tz - w_orig[1]) if w_orig is not None else 99.0
                in_wait = (tr.get("current_command_name") in ("WAIT", "LOOK_AIM_WAIT")) or (dist_wait < 0.18)
                if not in_wait:
                    all_waiting = False
            lap = st.get("last_auto_pause", {})
            if lap.get("triggered"):
                report["timeline"].append({"event": "early_autopause", "last_auto_pause": lap})
                break
            if all_waiting:
                time.sleep(0.25)
                staged_ready = True
                report["timeline"].append(
                    {
                        "event": "squad_staged_gocode_a",
                        "t_ms": st["mission"]["game_time_ms"],
                        "trooper_ids": commanded_ids,
                    }
                )
                print(f"      Squad staged on Go-Code A at t={st['mission']['game_time_ms']}ms!")
                break
            time.sleep(0.12)

        # 6. Execute Go-Code A (Lead breach & point entry); fire Go-Code B once door opens for Wingman follow-in
        pre_go_tick = int(bridge.get_state(include_fov=False).get("last_auto_pause", {}).get("tick", 0))
        go_resp = bridge.execute_gocode("A")
        report["gocode_resp"] = go_resp
        report["assertions"]["gocode_a_triggered"] = bool(go_resp.get("triggered"))
        print(
            f"[6/7] POST /gocode/A -> matching={go_resp.get('matching_waypoints')} triggered={go_resp.get('triggered')}"
        )

        watch_deadline = time.monotonic() + args.watch_sec
        door_opened = False
        gocode_b_sent = False
        autopause_hit: dict[str, Any] | None = None
        last_st: dict[str, Any] = state_planned

        while time.monotonic() < watch_deadline:
            st = bridge.get_state(include_fov=True)
            last_st = st
            tracker.update(st)
            for tid in commanded_ids:
                tr = _find_trooper(st, tid)
                d = math.hypot(float(tr["pos"][0]) - start_positions[tid][0], float(tr["pos"][2]) - start_positions[tid][1])
                max_moved[tid] = max(max_moved[tid], d)

            cur_door = next((d for d in st.get("doors", []) if int(d["id"]) == door_id), None)
            if cur_door and (cur_door.get("opened") or float(cur_door.get("health", 1.0)) <= 0.0):
                if not door_opened:
                    door_opened = True
                    report["timeline"].append({"event": "door_opened", "t_ms": st["mission"]["game_time_ms"]})
                    print(f"      Door {target_door.portal_id} opened at t={st['mission']['game_time_ms']}ms!")
                    if wingman_uses_gocode_b and not gocode_b_sent and not st.get("mission", {}).get("is_paused"):
                        go_b_resp = bridge.execute_gocode("B")
                        gocode_b_sent = True
                        report["gocode_b_resp"] = go_b_resp
                        report["timeline"].append(
                            {
                                "event": "gocode_b_released",
                                "t_ms": st["mission"]["game_time_ms"],
                                "triggered": bool(go_b_resp.get("triggered")),
                            }
                        )
                        print(
                            f"      POST /gocode/B (wingman follow-in) -> "
                            f"matching={go_b_resp.get('matching_waypoints')} triggered={go_b_resp.get('triggered')}"
                        )

            lap = st.get("last_auto_pause", {})
            if lap.get("triggered") and int(lap.get("tick", 0)) > pre_go_tick:
                if not st.get("mission", {}).get("is_paused"):
                    bridge.wait_pause_state(True, timeout_sec=1.5)
                    st = bridge.get_state(include_fov=True)
                    last_st = st
                    tracker.update(st)
                    lap = st.get("last_auto_pause", lap)
                autopause_hit = {
                    "last_auto_pause": lap,
                    "is_paused": bool(st.get("mission", {}).get("is_paused")),
                    "visible_enemies": len(st.get("visible_enemies", [])),
                }
                print(
                    f"      AUTO-PAUSE HIT: reason={lap.get('reason')} entities={lap.get('trigger_entity_ids')} "
                    f"vis_enemies={autopause_hit['visible_enemies']}"
                )
                break
            time.sleep(0.12)

        # 7. Refresh topology & render post-execution overlay
        geom_final = bridge.get_geometry()
        mg.refresh(geom_final, last_st)
        tracker.update(last_st)
        report["exploration_final"] = tracker.all_room_status()
        report["autopause_observed"] = autopause_hit

        overlay_after = Path(args.overlay_out).with_name(f"{Path(args.overlay_out).stem}_after.png")
        viz.render(
            mg,
            state=last_st,
            exploration=tracker,
            compiled_orders=compiled_list,
            title=f"Phase 2 After Execution | {mg.map_xml} | {autopause_hit['last_auto_pause']['reason'] if autopause_hit else 'timeout'}",
            out_path=overlay_after,
        )
        viz.render(
            mg,
            state=last_st,
            exploration=tracker,
            compiled_orders=compiled_list,
            title=f"Phase 2 Tactical Overlay | {mg.map_xml}",
            out_path=args.overlay_out,
        )
        print(f"[7/7] Post-execution overlay written: {Path(args.overlay_out).resolve()}")

        squad_max_moved = max(max_moved.values(), default=0.0)
        report["assertions"].update(
            {
                "rooms_segmented": len(mg.rooms) >= 2,
                "all_orders_executed": all(o["ok"] for o in report["orders"]),
                "lead_door_dist_under_2_48m": float(lead_compiled.metadata["door_dist_m"]) <= 2.48,
                "staged_gocode_a": staged_ready,
                "squad_moved": squad_max_moved >= 0.5,
                "lead_moved_or_staged": max_moved[lead_id] >= 0.25 or staged_ready,
                "max_moved_meters": {str(k): round(v, 3) for k, v in max_moved.items()},
                "door_opened": door_opened,
                "autopause_triggered": autopause_hit is not None and bool(autopause_hit.get("is_paused")),
                "autopause_reason": autopause_hit["last_auto_pause"]["reason"] if autopause_hit else None,
            }
        )
        report["ok"] = bool(
            report["assertions"]["rooms_segmented"]
            and report["assertions"]["all_orders_executed"]
            and report["assertions"]["lead_door_dist_under_2_48m"]
            and report["assertions"]["gocode_a_triggered"]
            and report["assertions"]["squad_moved"]
            and report["assertions"]["lead_moved_or_staged"]
            and report["assertions"]["door_opened"]
            and report["assertions"]["autopause_triggered"]
        )

    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"\nAssertions: {json.dumps(report['assertions'], ensure_ascii=False)}")
    print(f"Report written to: {out_path.resolve()}")
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
