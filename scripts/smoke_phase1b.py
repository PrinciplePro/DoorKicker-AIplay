"""Phase 1B end-to-end smoke verification script for dk2_ai_bridge.

Verifies native path injection, ActionWP creation (LOOK_AT_DIR / DOOR_OPEN or DOOR_KICK /
WAIT_FOR_GOCODE), Go-Code A execution, state readback, and upgraded event-driven auto-pause.

Run with:
    py scripts/smoke_phase1b.py
"""

from __future__ import annotations

import argparse
import json
import math
import sys
import time
from pathlib import Path
from typing import Any

import httpx


def poll_health(client: httpx.Client, base_url: str, timeout_sec: float) -> dict[str, Any]:
    deadline = time.monotonic() + timeout_sec
    last_err: str | None = None
    while time.monotonic() < deadline:
        try:
            r = client.get(f"{base_url}/health", timeout=2.0)
            if r.status_code == 200:
                return r.json()
            last_err = f"HTTP {r.status_code}: {r.text[:200]}"
        except Exception as exc:
            last_err = str(exc)
        time.sleep(0.5)
    raise RuntimeError(f"Bridge /health unreachable after {timeout_sec:.0f}s (last error: {last_err})")


def wait_for_mission(client: httpx.Client, base_url: str, timeout_sec: float) -> dict[str, Any]:
    deadline = time.monotonic() + timeout_sec
    last_msg: str | None = None
    while time.monotonic() < deadline:
        r = client.get(f"{base_url}/health", timeout=2.0)
        if r.status_code == 200:
            data = r.json()
            in_mission = bool(data.get("in_mission"))
            is_deploying = bool(data.get("is_deploying"))
            tut_blocked = bool(data.get("unpause_blocked_by_tutorial"))
            if in_mission and not is_deploying and not tut_blocked:
                return data
            if not in_mission:
                msg = (
                    f"[wait] Bridge alive (m_state={data.get('m_state_name')}, "
                    f"m_game_state={data.get('m_game_state_name')}). "
                    "Please enter a non-tutorial Single Mission (e.g. 'WOOD DOORS ARE EASY' / Pack 1 #4)..."
                )
            elif is_deploying:
                msg = (
                    "[wait] Mission loaded in Deploy phase (is_deploying=True). "
                    "Please click the green Start/Deploy button in-game to enter planning pause..."
                )
            else:
                msg = (
                    "[wait] Current map has interactive tutorial unpause lock (unpause_blocked_by_tutorial=True). "
                    "Please switch to a non-tutorial mission (e.g. 'WOOD DOORS ARE EASY' / Pack 1 #4)..."
                )
            if msg != last_msg:
                print(msg)
                last_msg = msg
        time.sleep(0.5)
    raise RuntimeError(f"Timed out after {timeout_sec:.0f}s waiting for an active unlocked mission.")


def get_state(client: httpx.Client, base_url: str) -> dict[str, Any]:
    r = client.get(f"{base_url}/state", timeout=3.0)
    r.raise_for_status()
    return r.json()


def is_usable_door(door: dict[str, Any]) -> bool:
    tpl = str(door.get("template_name", "")).lower()
    if any(k in tpl for k in ("imobile", "immobile", "sedan", "pickup", "hatchback", "van", "truck")):
        return False
    return (not bool(door.get("opened"))) and (not bool(door.get("locked"))) and float(door.get("health", 0.0)) > 0.0


def pick_trooper_and_door(
    state: dict[str, Any],
    preferred_trooper_id: int | None,
    preferred_door_id: int | None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    troopers = [t for t in state.get("troopers", []) if t.get("playable")]
    doors = state.get("doors", [])
    if not troopers:
        raise RuntimeError("No playable alive troopers found in /state.")
    if not doors:
        raise RuntimeError("No doors found in /state.")

    map_xml = str(state.get("mission", {}).get("map_xml", "")).lower()

    # 1. Pick target door first if map preset or explicit --door-id applies
    door: dict[str, Any] | None = None
    if preferred_door_id is not None:
        door = next((d for d in doors if int(d["id"]) == preferred_door_id), None)
        if door is None:
            raise RuntimeError(f"Requested door_id={preferred_door_id} not found in /state.")
    elif "wooddoorsareeasy" in map_xml and "tut_" not in map_xml:
        # Door #212 at (3.0, -1.625) opens directly from the starting room into the insurgent room.
        door = next((d for d in doors if int(d["id"]) == 212 and is_usable_door(d)), None)
    elif "alltogethernow" in map_xml:
        # Door #1589 at (0.75, 1.50) is the left front double-door right ahead of the south spawn sidewalk.
        door = next((d for d in doors if int(d["id"]) in (1589, 1587) and is_usable_door(d)), None)
    elif "tut_basics" in map_xml:
        door = next((d for d in doors if int(d["id"]) == 41), None)

    # 2. Pick trooper (explicit ID, or closest playable trooper to chosen door, or closest overall pair)
    if preferred_trooper_id is not None:
        trooper = next((t for t in troopers if int(t["id"]) == preferred_trooper_id), None)
        if trooper is None:
            raise RuntimeError(f"Requested trooper_id={preferred_trooper_id} not found among playable troopers.")
        if door is None:
            pool = [d for d in doors if is_usable_door(d)] or doors
            tx, _, tz = trooper["pos"]
            pool.sort(key=lambda d: math.hypot(d["pos"][0] - tx, d["pos"][2] - tz))
            door = pool[0]
        return trooper, door

    if door is not None:
        dx, _, dz = door["pos"]
        troopers_sorted = sorted(troopers, key=lambda t: math.hypot(t["pos"][0] - dx, t["pos"][2] - dz))
        return troopers_sorted[0], door

    # Generic map: pick globally closest (playable trooper, usable closed door) pair
    pool = [d for d in doors if is_usable_door(d)] or doors
    best_pair = min(
        ((t, d) for t in troopers for d in pool),
        key=lambda td: math.hypot(td[0]["pos"][0] - td[1]["pos"][0], td[0]["pos"][2] - td[1]["pos"][2]),
    )
    return best_pair


def find_trooper(state: dict[str, Any], trooper_id: int) -> dict[str, Any]:
    for t in state.get("troopers", []):
        if int(t["id"]) == trooper_id:
            return t
    raise RuntimeError(f"Trooper #{trooper_id} not found in /state.")


def build_approach_polyline(
    state: dict[str, Any],
    trooper: dict[str, Any],
    door: dict[str, Any],
) -> tuple[list[list[float]], list[float]]:
    """Return (polyline_xz, look_dir_xz) approaching ~0.85m in front of target door on trooper's side."""
    tx, _, tz = trooper["pos"]
    dx, _, dz = door["pos"]
    map_xml = str(state.get("mission", {}).get("map_xml", "")).lower()

    if "wooddoorsareeasy" in map_xml and "tut_" not in map_xml and int(door["id"]) == 212:
        # Starting room is north of Z=-1.625 (X in [1.0, 7.875], Z in [-4.375, -1.625]).
        # Approach cleanly to 0.85m north of Door #212 with a gentle dogleg, looking south (+Z) into the room.
        stand_x = dx
        stand_z = dz - 0.85
        mid_x = 0.5 * (tx + stand_x)
        mid_z = min(tz, stand_z) - 0.55
        polyline = [
            [round(mid_x, 3), round(mid_z, 3)],
            [round(stand_x, 3), round(stand_z, 3)],
        ]
        look_dir = [0.0, 1.0]
        return polyline, look_dir

    if "alltogethernow" in map_xml and int(door["id"]) in (1589, 1587):
        # Rangers start on the unobstructed south sidewalk (Z=+2.25) facing the south wall at Z=+1.50.
        stand_x = dx
        stand_z = dz + 0.85
        mid_x = 0.5 * (tx + stand_x)
        mid_z = max(tz, stand_z) + 0.35
        polyline = [
            [round(mid_x, 3), round(mid_z, 3)],
            [round(stand_x, 3), round(stand_z, 3)],
        ]
        look_dir = [0.0, -1.0]
        return polyline, look_dir

    if "tut_basics" in map_xml and int(door["id"]) == 41:
        stand_x = dx + 0.90
        stand_z = dz
        polyline = [
            [round(max(tx + 2.5, -2.5), 3), 1.25],
            [round(dx + 1.25, 3), 1.25],
            [round(stand_x, 3), round(stand_z, 3)],
        ]
        look_dir = [round(dx - stand_x, 4), round(dz - stand_z, 4)]
        return polyline, look_dir

    # Generic fallback for arbitrary non-tutorial maps: use door AABB orientation to pick stand-off on trooper's side.
    aabb_min = door.get("aabb_min", [dx, 0.0, dz])
    aabb_max = door.get("aabb_max", [dx, 0.0, dz])
    span_x = abs(float(aabb_max[0]) - float(aabb_min[0]))
    span_z = abs(float(aabb_max[2]) - float(aabb_min[2]))
    if span_x >= span_z:
        # Door sits on an East-West wall -> normal is along Z
        nz = -1.0 if tz < dz else 1.0
        nx = 0.0
    else:
        # Door sits on a North-South wall -> normal is along X
        nx = -1.0 if tx < dx else 1.0
        nz = 0.0
    stand_x = dx + nx * 0.85
    stand_z = dz + nz * 0.85
    mid_x = 0.5 * (tx + stand_x)
    mid_z = 0.5 * (tz + stand_z)
    polyline = [
        [round(mid_x, 3), round(mid_z, 3)],
        [round(stand_x, 3), round(stand_z, 3)],
    ]
    look_dir = [round(-nx, 4), round(-nz, 4)]
    return polyline, look_dir


def poll_action_sync(
    client: httpx.Client,
    base_url: str,
    trooper_id: int,
    expected_types: set[str],
    timeout_sec: float = 0.5,
) -> tuple[bool, list[dict[str, Any]], dict[str, Any]]:
    """Short-poll GET /state (default <=500ms) until ActionWP_Client entries sync back from server."""
    deadline = time.monotonic() + timeout_sec
    last_state: dict[str, Any] = {}
    last_actions: list[dict[str, Any]] = []
    while time.monotonic() < deadline:
        last_state = get_state(client, base_url)
        for t in last_state.get("troopers", []):
            if int(t["id"]) == trooper_id:
                last_actions = t.get("action_waypoints", [])
                present_types = {str(a.get("type_name")) for a in last_actions}
                if expected_types.issubset(present_types):
                    return True, last_actions, last_state
                break
        time.sleep(0.05)
    return False, last_actions, last_state


def poll_roe_sync(
    client: httpx.Client,
    base_url: str,
    trooper_id: int,
    expected_silent: bool,
    timeout_sec: float = 0.6,
) -> tuple[bool, dict[str, Any]]:
    """Short-poll GET /state until trooper.roe.silent matches expected_silent."""
    deadline = time.monotonic() + timeout_sec
    last_roe: dict[str, Any] = {}
    while time.monotonic() < deadline:
        st = get_state(client, base_url)
        tr = find_trooper(st, trooper_id)
        last_roe = dict(tr.get("roe", {}))
        if bool(last_roe.get("silent")) == expected_silent:
            return True, last_roe
        time.sleep(0.05)
    return False, last_roe


def wait_pause_state(client: httpx.Client, base_url: str, expected_paused: bool, timeout_sec: float = 2.0) -> bool:
    deadline = time.monotonic() + timeout_sec
    while time.monotonic() < deadline:
        st = get_state(client, base_url)
        if bool(st.get("mission", {}).get("is_paused")) == expected_paused:
            return True
        time.sleep(0.08)
    return False


def main() -> int:
    parser = argparse.ArgumentParser(description="Smoke-test Phase 1B DK2 AI Bridge (path + action + Go-Code + auto-pause).")
    parser.add_argument("--host", default="127.0.0.1", help="Bridge host (default: 127.0.0.1)")
    parser.add_argument("--port", type=int, default=18765, help="Bridge port (default: 18765)")
    parser.add_argument("--trooper-id", type=int, default=None, help="Explicit trooper ID (default: closest playable to target door)")
    parser.add_argument("--door-id", type=int, default=None, help="Explicit door ID (default: preset door or nearest unlocked closed door)")
    parser.add_argument(
        "--door-action",
        choices=["DOOR_OPEN", "DOOR_KICK"],
        default="DOOR_OPEN",
        help="Door interaction action type (default: DOOR_OPEN)",
    )
    parser.add_argument("--wait-health-sec", type=float, default=15.0)
    parser.add_argument("--wait-mission-sec", type=float, default=90.0)
    parser.add_argument("--sync-timeout-ms", type=int, default=500, help="Max ms to poll /state for ActionWP sync")
    parser.add_argument("--watch-sec", type=float, default=20.0, help="Max real seconds to observe movement & auto-pause")
    parser.add_argument("--max-run-ms", type=int, default=18000, help="Fallback simulation max_run_ms cap")
    parser.add_argument("--test-roe", action="store_true", help="Also exercise POST /control/roe toggle + /state readback")
    parser.add_argument("--keep-other-paths", action="store_true", help="Do not clear pre-existing paths on other troopers")
    parser.add_argument("--out", default="reports/smoke_phase1b.json", help="Output report JSON path")
    args = parser.parse_args()

    base_url = f"http://{args.host}:{args.port}"
    print(f"=== Phase 1B Smoke Test ({base_url}) ===")

    report: dict[str, Any] = {
        "ok": False,
        "assertions": {},
        "timeline": [],
    }

    with httpx.Client() as client:
        # 1. Health + mission ready
        health = poll_health(client, base_url, args.wait_health_sec)
        print(
            f"[1/8] /health OK: ver={health.get('plugin_version')} ts_ok={health.get('timestamp_ok')} "
            f"state={health.get('m_state_name')}/{health.get('m_game_state_name')}"
        )
        if not health.get("timestamp_ok"):
            print("FAIL: PE timestamp mismatch!", file=sys.stderr)
            return 2

        health_mission = wait_for_mission(client, base_url, args.wait_mission_sec)
        report["health_mission"] = health_mission

        state0 = get_state(client, base_url)
        report["state_initial"] = state0
        mission0 = state0.get("mission", {})
        trooper, door = pick_trooper_and_door(state0, args.trooper_id, args.door_id)
        trooper_id = int(trooper["id"])
        door_id = int(door["id"])

        print(
            f"[2/8] Mission={mission0.get('map_xml')} t={mission0.get('game_time_ms')}ms "
            f"paused={mission0.get('is_paused')} tutorial_block={mission0.get('unpause_blocked_by_tutorial')}"
        )
        print(
            f"      Target Trooper #{trooper_id} {trooper.get('name')!r} pos={trooper['pos']} "
            f"-> Door #{door_id} ({door.get('template_name')}) pos={door['pos']} opened={door.get('opened')}"
        )

        # Ensure paused and configure upgraded auto-pause switches before injecting plan
        r_cfg = client.post(
            f"{base_url}/control/pause",
            json={
                "paused": True,
                "reset_seen_enemies": True,
                "auto_pause_events": {
                    "new_enemy": True,
                    "trooper_injured": True,
                    "trooper_path_done": True,
                    "mission_ended": True,
                },
                "max_run_ms": args.max_run_ms,
            },
            timeout=3.0,
        )
        r_cfg.raise_for_status()
        report["pause_config_resp"] = r_cfg.json()

        # Clear any pre-existing leftover paths on non-target troopers (also verifies empty-path clear API)
        if not args.keep_other_paths:
            cleared_others: list[dict[str, Any]] = []
            for other in state0.get("troopers", []):
                oid = int(other["id"])
                if oid == trooper_id or not other.get("playable"):
                    continue
                if int(other.get("waypoint_count", 0)) > 0:
                    r_clr = client.post(f"{base_url}/trooper/{oid}/path", json={"points": []}, timeout=3.0)
                    r_clr.raise_for_status()
                    clr_json = r_clr.json()
                    cleared_others.append(clr_json)
                    print(f"      Cleared leftover path on teammate #{oid}: cleared={clr_json.get('cleared')}")
            if cleared_others:
                report["cleared_other_paths"] = cleared_others
                report["assertions"]["other_paths_cleared"] = all(
                    bool(c.get("cleared")) and int(c.get("waypoint_count", -1)) == 0 for c in cleared_others
                )

        # Optional ROE round-trip test with real /state readback (set silent=True -> verify -> silent=False -> verify)
        if args.test_roe:
            r_roe1 = client.post(f"{base_url}/control/roe", json={"silent": True, "trooper_id": trooper_id}, timeout=3.0)
            r_roe1.raise_for_status()
            roe_on_ok, roe_on_state = poll_roe_sync(client, base_url, trooper_id, True, timeout_sec=0.6)

            r_roe2 = client.post(f"{base_url}/control/roe", json={"silent": False, "trooper_id": trooper_id}, timeout=3.0)
            r_roe2.raise_for_status()
            roe_off_ok, roe_off_state = poll_roe_sync(client, base_url, trooper_id, False, timeout_sec=0.6)

            report["roe_test"] = {
                "set_silent_resp": r_roe1.json(),
                "set_silent_state": roe_on_state,
                "unset_silent_resp": r_roe2.json(),
                "unset_silent_state": roe_off_state,
            }
            report["assertions"]["roe_set_silent_synced"] = roe_on_ok
            report["assertions"]["roe_unset_silent_synced"] = roe_off_ok
            print(f"      ROE round-trip: silent=True synced={roe_on_ok} ({roe_on_state}), silent=False synced={roe_off_ok} ({roe_off_state})")

        # 3. Inject polyline path toward front of target door
        polyline, look_dir = build_approach_polyline(state0, trooper, door)
        print(f"[3/8] POST /trooper/{trooper_id}/path points={polyline}")
        r_path = client.post(
            f"{base_url}/trooper/{trooper_id}/path",
            json={"points": polyline, "auto_actions": False},
            timeout=3.0,
        )
        r_path.raise_for_status()
        path_resp = r_path.json()
        report["path_write_resp"] = path_resp
        wp_count = int(path_resp.get("waypoint_count", 0))
        print(
            f"      Path written: waypoint_count={wp_count} end={path_resp.get('path_end')} "
            f"blocked_by={path_resp.get('blocked_by_entity')}"
        )
        if wp_count < 3:
            raise RuntimeError(f"Expected >= 3 generated waypoints, got {wp_count}: {path_resp}")

        # 4. Attach LOOK_AT_DIR, WAIT_FOR_GOCODE(A), and DOOR_OPEN (or DOOR_KICK) at well-spaced waypoints
        wp_door = wp_count - 1
        wp_look = max(1, int(wp_count * 0.35))
        wp_wait = max(wp_look + 1, int(wp_count * 0.65))
        if wp_wait >= wp_door:
            wp_wait = max(1, wp_door - 1)
        if wp_look >= wp_wait:
            wp_look = max(0, wp_wait - 1)

        actions_to_send = [
            {
                "type": "LOOK_AT_DIR",
                "wp_index": wp_look,
                "direction": look_dir,
            },
            {
                "type": "WAIT_FOR_GOCODE",
                "wp_index": wp_wait,
                "gocode": "A",
            },
            {
                "type": args.door_action,
                "wp_index": wp_door,
                "target_id": door_id,
            },
        ]
        action_resps: list[dict[str, Any]] = []
        for act in actions_to_send:
            print(f"[4/8] POST /trooper/{trooper_id}/action {act}")
            r_act = client.post(f"{base_url}/trooper/{trooper_id}/action", json=act, timeout=3.0)
            r_act.raise_for_status()
            resp_json = r_act.json()
            action_resps.append(resp_json)
        report["action_write_resps"] = action_resps

        # 5. Short-poll GET /state (<=500ms) to confirm ActionWP_Client synced back from server
        expected_types = {"LOOK_AT_DIR", "WAIT_FOR_GOCODE", args.door_action}
        synced_ok, synced_actions, state_after_write = poll_action_sync(
            client,
            base_url,
            trooper_id,
            expected_types,
            timeout_sec=max(0.2, args.sync_timeout_ms / 1000.0),
        )
        report["state_after_write"] = state_after_write
        trooper_after = find_trooper(state_after_write, trooper_id)

        path_pts_readback = trooper_after.get("path_points", [])
        path_persisted = len(path_pts_readback) == int(trooper_after.get("waypoint_count", 0)) and len(path_pts_readback) > 0
        gocode_a_synced = any(
            a.get("type_name") == "WAIT_FOR_GOCODE" and a.get("gocode_name") == "A" and not a.get("disabled")
            for a in synced_actions
        )
        door_act_synced = any(
            a.get("type_name") == args.door_action
            and int(a.get("target_id", 0)) == door_id
            and not a.get("disabled")
            and not a.get("invalid")
            for a in synced_actions
        )
        look_act_synced = any(a.get("type_name") == "LOOK_AT_DIR" and not a.get("disabled") for a in synced_actions)

        report["assertions"].update(
            {
                "path_persisted": path_persisted,
                "actions_synced_within_timeout": synced_ok,
                "look_at_synced": look_act_synced,
                "wait_gocode_a_synced": gocode_a_synced,
                "door_action_synced": door_act_synced,
            }
        )
        print(
            f"[5/8] Readback sync={synced_ok}: path_points={len(path_pts_readback)} "
            f"action_waypoints={[(a['id'], a['type_name'], a['wp_index'], a['gocode_name'], a['disabled']) for a in synced_actions]}"
        )
        if not (path_persisted and synced_ok and look_act_synced and gocode_a_synced and door_act_synced):
            raise RuntimeError(f"Readback assertion failed: {report['assertions']}")

        # 6. Unpause and let trooper move along path toward WAIT_FOR_GOCODE(A)
        #    Note: On tut_basics Step 0, writing a path unlocks Tutorial_IsUnpauseBlocked() once Tutorial_Update runs.
        unpause_deadline = time.monotonic() + 5.0
        resume_resp: dict[str, Any] = {}
        resumed = False
        while time.monotonic() < unpause_deadline:
            r_unp = client.post(f"{base_url}/control/pause", json={"paused": False}, timeout=3.0)
            r_unp.raise_for_status()
            resume_resp = r_unp.json()
            if resume_resp.get("pause_action") in ("called_resume", "noop_already_running"):
                resumed = wait_pause_state(client, base_url, False, 2.0)
                if resumed:
                    break
            time.sleep(0.2)
        report["resume_resp"] = resume_resp
        report["assertions"]["resumed_ok"] = resumed
        print(f"[6/8] Resume result: action={resume_resp.get('pause_action')} resumed={resumed}")

        # Watch trooper move along path until reaching WAIT_FOR_GOCODE(A) (or timeout/auto-pause)
        wait_gocode_origin = next(
            (a["origin"] for a in synced_actions if a.get("type_name") == "WAIT_FOR_GOCODE"),
            None,
        )
        reached_wait_stage = False
        early_autopause = False
        moved_distance = 0.0
        start_pos = trooper["pos"]
        wait_deadline = time.monotonic() + min(10.0, args.watch_sec * 0.5)
        while time.monotonic() < wait_deadline:
            st = get_state(client, base_url)
            tr = find_trooper(st, trooper_id)
            moved_distance = math.hypot(tr["pos"][0] - start_pos[0], tr["pos"][2] - start_pos[2])
            lap = st.get("last_auto_pause", {})
            if lap.get("triggered"):
                early_autopause = True
                report["timeline"].append({"event": "early_autopause_before_gocode", "last_auto_pause": lap})
                break
            dist_to_wait = (
                math.hypot(tr["pos"][0] - wait_gocode_origin[0], tr["pos"][2] - wait_gocode_origin[2])
                if wait_gocode_origin
                else 99.0
            )
            if tr.get("current_command_name") == "WAIT" or dist_to_wait < 0.35:
                # Hold briefly (0.35s) to confirm trooper_path_done does NOT falsely fire during Go-Code wait.
                time.sleep(0.35)
                st = get_state(client, base_url)
                tr = find_trooper(st, trooper_id)
                moved_distance = max(
                    moved_distance, math.hypot(tr["pos"][0] - start_pos[0], tr["pos"][2] - start_pos[2])
                )
                reached_wait_stage = True
                report["timeline"].append(
                    {
                        "event": "reached_wait_gocode",
                        "t_ms": st["mission"]["game_time_ms"],
                        "pos": tr["pos"],
                        "cmd": tr.get("current_command_name"),
                        "is_paused": st["mission"]["is_paused"],
                    }
                )
                lap_wait = st.get("last_auto_pause", {})
                false_path_done = bool(st["mission"]["is_paused"]) and lap_wait.get("reason") == "trooper_path_done"
                report["assertions"]["no_false_path_done_during_gocode_wait"] = not false_path_done
                report["assertions"]["remained_unpaused_during_gocode_wait"] = not bool(st["mission"]["is_paused"])
                print(
                    f"      Trooper #{trooper_id} holding at Go-Code A (t={st['mission']['game_time_ms']}ms, "
                    f"moved={moved_distance:.2f}m, cmd={tr.get('current_command_name')}, paused={st['mission']['is_paused']})"
                )
                break
            time.sleep(0.15)

        # 7. Trigger Go-Code A (automatically resumes if paused and clears WAIT_FOR_GOCODE A)
        pre_gocode_ap_tick = int(get_state(client, base_url).get("last_auto_pause", {}).get("tick", 0))
        print("[7/8] POST /gocode/A")
        r_go = client.post(f"{base_url}/gocode/A", timeout=3.0)
        r_go.raise_for_status()
        gocode_resp = r_go.json()
        report["gocode_resp"] = gocode_resp
        report["assertions"]["gocode_a_triggered"] = bool(gocode_resp.get("triggered"))
        print(
            f"      Go-Code A resp: matching={gocode_resp.get('matching_waypoints')} "
            f"triggered={gocode_resp.get('triggered')} tutorial_block={gocode_resp.get('unpause_blocked_by_tutorial')}"
        )

        # 8. Watch door open + enemy spotted + auto-pause triggered
        watch_deadline = time.monotonic() + args.watch_sec
        door_opened = False
        autopause_hit: dict[str, Any] | None = None
        last_st: dict[str, Any] = {}
        while time.monotonic() < watch_deadline:
            st = get_state(client, base_url)
            last_st = st
            tr = find_trooper(st, trooper_id)
            moved_distance = max(
                moved_distance, math.hypot(tr["pos"][0] - start_pos[0], tr["pos"][2] - start_pos[2])
            )
            cur_door = next((d for d in st.get("doors", []) if int(d["id"]) == door_id), None)
            if cur_door and (cur_door.get("opened") or float(cur_door.get("health", 1.0)) <= 0.0):
                if not door_opened:
                    door_opened = True
                    report["timeline"].append(
                        {
                            "event": "door_opened",
                            "t_ms": st["mission"]["game_time_ms"],
                            "door": cur_door,
                        }
                    )
                    print(f"[8/8] Door #{door_id} opened at t={st['mission']['game_time_ms']}ms!")

            lap = st.get("last_auto_pause", {})
            if lap.get("triggered") and int(lap.get("tick", 0)) > pre_gocode_ap_tick:
                if not st.get("mission", {}).get("is_paused"):
                    wait_pause_state(client, base_url, True, 1.5)
                    st = get_state(client, base_url)
                    lap = st.get("last_auto_pause", lap)
                autopause_hit = {
                    "last_auto_pause": lap,
                    "is_paused": bool(st.get("mission", {}).get("is_paused")),
                    "visible_enemies": st.get("visible_enemies", []),
                    "trooper_pos": tr["pos"],
                    "trooper_aim_dir": tr["aim_dir"],
                }
                print(
                    f"[8/8] AUTO-PAUSE HIT: reason={lap.get('reason')} entities={lap.get('trigger_entity_ids')} "
                    f"is_paused={autopause_hit['is_paused']} vis_enemies={len(autopause_hit['visible_enemies'])}"
                )
                break
            time.sleep(0.12)

        report["state_final"] = last_st
        report["autopause_observed"] = autopause_hit
        report["assertions"].update(
            {
                "trooper_moved": moved_distance >= 0.5,
                "moved_distance_meters": round(moved_distance, 3),
                "reached_wait_stage": reached_wait_stage,
                "door_opened": door_opened,
                "autopause_triggered": autopause_hit is not None and bool(autopause_hit.get("is_paused")),
                "autopause_reason": (
                    autopause_hit["last_auto_pause"].get("reason") if autopause_hit else None
                ),
            }
        )

        roe_ok = (
            (not args.test_roe)
            or (
                bool(report["assertions"].get("roe_set_silent_synced"))
                and bool(report["assertions"].get("roe_unset_silent_synced"))
            )
        )
        all_core_ok = (
            report["assertions"]["path_persisted"]
            and report["assertions"]["actions_synced_within_timeout"]
            and report["assertions"]["gocode_a_triggered"]
            and report["assertions"]["trooper_moved"]
            and report["assertions"]["door_opened"]
            and report["assertions"]["autopause_triggered"]
            and roe_ok
        )
        report["ok"] = all_core_ok

    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"\nAssertions: {json.dumps(report['assertions'], ensure_ascii=False)}")
    print(f"Report written to: {out_path.resolve()}")
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
