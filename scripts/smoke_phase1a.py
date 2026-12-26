"""Phase 1A end-to-end smoke verification script for dk2_ai_bridge.

Run with:
    py scripts/smoke_phase1a.py
"""

from __future__ import annotations

import argparse
import json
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
    printed_wait = False
    while time.monotonic() < deadline:
        r = client.get(f"{base_url}/health", timeout=2.0)
        if r.status_code == 200:
            data = r.json()
            if data.get("in_mission"):
                return data
            if not printed_wait:
                print(
                    f"[wait] Bridge alive (m_state={data.get('m_state_name')}, "
                    f"m_game_state={data.get('m_game_state_name')}). "
                    "Please enter a mission (e.g., tut_basics)..."
                )
                printed_wait = True
        time.sleep(0.5)
    raise RuntimeError(f"Timed out after {timeout_sec:.0f}s waiting for an active mission.")


def wait_pause_state(client: httpx.Client, base_url: str, expected_paused: bool, timeout_sec: float = 3.0) -> bool:
    deadline = time.monotonic() + timeout_sec
    while time.monotonic() < deadline:
        r = client.get(f"{base_url}/state", timeout=2.0)
        if r.status_code == 200:
            st = r.json()
            if bool(st.get("mission", {}).get("is_paused")) == expected_paused:
                return True
        time.sleep(0.1)
    return False


def wait_until_unblocked(client: httpx.Client, base_url: str, timeout_sec: float) -> dict[str, Any]:
    deadline = time.monotonic() + timeout_sec
    last_state: dict[str, Any] = {}
    printed = False
    while time.monotonic() < deadline:
        r = client.get(f"{base_url}/state", timeout=2.0)
        if r.status_code == 200:
            last_state = r.json()
            m = last_state.get("mission", {})
            if not m.get("is_deploying") and not m.get("unpause_blocked_by_tutorial"):
                return last_state
            if not printed:
                reasons = []
                if m.get("is_deploying"):
                    reasons.append("is_deploying=True (click Start / finish deployment)")
                if m.get("unpause_blocked_by_tutorial"):
                    reasons.append(
                        "unpause_blocked_by_tutorial=True (tut_basics Step 0 blocks Resume until you draw a short path)"
                    )
                print(
                    f"[5/5] Waiting up to {timeout_sec:.0f}s for unpause lock to clear: {'; '.join(reasons)}..."
                )
                printed = True
        time.sleep(0.25)
    return last_state


def summarize_geometry(geom: dict[str, Any]) -> dict[str, Any]:
    pf = geom.get("pathfinder", {})
    cells: list[int] = pf.get("cells", [])
    bits = pf.get("flag_bits", {})
    move_bit = int(bits.get("movement_block", 4))
    vis_bit = int(bits.get("vision_block", 8))
    cov_bit = int(bits.get("cover", 16))

    upper_entity_bits_leaked = sum(1 for c in cells if (c & 0xFFFC0000) != 0)
    move_blocked = sum(1 for c in cells if (c & move_bit) != 0)
    vis_blocked = sum(1 for c in cells if (c & vis_bit) != 0)
    cover_cells = sum(1 for c in cells if (c & cov_bit) != 0)

    wall_polys = sum(len(w.get("outlines", [])) for w in geom.get("walls", []))
    return {
        "map_xml": geom.get("map", {}).get("map_xml"),
        "width_meters": geom.get("map", {}).get("width_meters"),
        "height_meters": geom.get("map", {}).get("height_meters"),
        "grid_valid": pf.get("valid"),
        "grid_size": [pf.get("width", 0), pf.get("height", 0)],
        "total_cells": len(cells),
        "movement_blocked_cells": move_blocked,
        "vision_blocked_cells": vis_blocked,
        "cover_cells": cover_cells,
        "upper_entity_bits_leaked": upper_entity_bits_leaked,
        "wall_entity_count": len(geom.get("walls", [])),
        "wall_outline_polygon_count": wall_polys,
        "door_count": len(geom.get("doors", [])),
        "window_count": len(geom.get("windows", [])),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Smoke-test Phase 1A DK2 AI Bridge (read-only + pause).")
    parser.add_argument("--host", default="127.0.0.1", help="Bridge host (default: 127.0.0.1)")
    parser.add_argument("--port", type=int, default=18765, help="Bridge port (default: 18765)")
    parser.add_argument("--wait-health-sec", type=float, default=15.0, help="Seconds to wait for /health")
    parser.add_argument("--wait-mission-sec", type=float, default=90.0, help="Seconds to wait for active mission")
    parser.add_argument(
        "--wait-unblock-sec",
        type=float,
        default=30.0,
        help="Seconds to wait if tutorial/deploy lock blocks unpausing before running pause/resume test",
    )
    parser.add_argument("--out", default="reports/smoke_phase1a.json", help="Output report JSON path")
    parser.add_argument("--skip-pause-test", action="store_true", help="Skip programmatic pause/resume toggle test")
    parser.add_argument(
        "--watch-autopause-sec",
        type=float,
        default=0.0,
        help="Optional seconds to poll /state watching for auto-pause on new visible enemy",
    )
    args = parser.parse_args()

    base_url = f"http://{args.host}:{args.port}"
    print(f"=== Phase 1A Smoke Test ({base_url}) ===")

    with httpx.Client() as client:
        # 1. Poll /health
        health_initial = poll_health(client, base_url, args.wait_health_sec)
        print(
            f"[1/5] /health OK: plugin={health_initial.get('plugin_name')} "
            f"ver={health_initial.get('plugin_version')} "
            f"timestamp={health_initial.get('actual_timestamp')} "
            f"(ok={health_initial.get('timestamp_ok')}) "
            f"state={health_initial.get('m_state_name')}/{health_initial.get('m_game_state_name')}"
        )
        if not health_initial.get("timestamp_ok"):
            print("FAIL: PE timestamp mismatch reported by /health!", file=sys.stderr)
            return 2

        # 2. Wait until active mission
        health_mission = wait_for_mission(client, base_url, args.wait_mission_sec)
        print(
            f"[2/5] Active mission detected! ticks={health_mission.get('update_ticks')} "
            f"paused={health_mission.get('is_paused')} resume_locked={health_mission.get('resume_locked')} "
            f"deploying={health_mission.get('is_deploying')} "
            f"tutorial_unpause_blocked={health_mission.get('unpause_blocked_by_tutorial')}"
        )
        print(f"      List<T> diag: {json.dumps(health_mission.get('list_diag', {}), ensure_ascii=False)}")

        # 3. Fetch /state?include_fov=1
        r_state = client.get(f"{base_url}/state", params={"include_fov": "1"}, timeout=3.0)
        r_state.raise_for_status()
        state = r_state.json()

        mission = state.get("mission", {})
        troopers = state.get("troopers", [])
        vis_enemies = state.get("visible_enemies", [])
        vis_others = state.get("visible_others", [])
        ghosts = state.get("last_known_ghosts", [])
        doors = state.get("doors", [])

        print(
            f"[3/5] /state OK: map={mission.get('map_xml')} ({mission.get('width_meters')}x{mission.get('height_meters')}m) "
            f"scenario={mission.get('scenario_type_name')} t={mission.get('game_time_ms')}ms "
            f"paused={mission.get('is_paused')} resume_locked={mission.get('resume_locked')} "
            f"deploying={mission.get('is_deploying')} tutorial_unpause_blocked={mission.get('unpause_blocked_by_tutorial')}"
        )
        print(
            f"      troopers={len(troopers)}, visible_enemies={len(vis_enemies)}, "
            f"visible_others={len(vis_others)}, ghosts={len(ghosts)}, doors={len(doors)}"
        )
        for tr in troopers:
            inv_summary = [
                f"{it['slot_name']}={it['item_name']}({it['quantity']})"
                for it in tr.get("inventory", [])
                if it.get("slot") in (1, 5, 12, 13, 14, 15, 16)
            ]
            print(
                f"      - Trooper #{tr['id']} {tr['name']!r} pos={tr['pos']} hp={tr['health']} "
                f"cmd={tr['current_command_name']} idle={tr['path_idle']} "
                f"fov_pts={len(tr.get('fov_polygon', []))} eqp=[{', '.join(inv_summary)}]"
            )

        # Fairness checks on /state
        leaked_hidden = [e for e in vis_enemies + vis_others if e.get("hidden_in_fow") is not False]
        fairness_checks = {
            "all_visible_have_hidden_in_fow_false": len(leaked_hidden) == 0,
            "initial_visible_enemies_count": len(vis_enemies),
            "tut_basics_unexplored_zero_enemies_ok": (
                len(vis_enemies) == 0 if "tut_basics" in str(mission.get("map_xml", "")).lower() else None
            ),
        }
        print(f"      Fairness checks (/state): {json.dumps(fairness_checks, ensure_ascii=False)}")

        # 4. Fetch /geometry
        r_geom = client.get(f"{base_url}/geometry", timeout=5.0)
        r_geom.raise_for_status()
        geom = r_geom.json()
        geom_summary = summarize_geometry(geom)
        print(f"[4/5] /geometry OK: {json.dumps(geom_summary, ensure_ascii=False)}")
        if geom_summary["upper_entity_bits_leaked"] != 0:
            print("FAIL: Pathfinder upper 14-bit entity IDs were NOT stripped!", file=sys.stderr)
            return 3

        # 5. Programmatic pause / resume + auto_pause_on_new_enemy test
        pause_test: dict[str, Any] = {"skipped": args.skip_pause_test}
        if not args.skip_pause_test:
            # Ensure auto_pause_on_new_enemy is enabled
            r_cfg = client.post(
                f"{base_url}/control/pause",
                json={"auto_pause_on_new_enemy": True},
                timeout=3.0,
            )
            r_cfg.raise_for_status()
            pause_test["config_response"] = r_cfg.json()

            cur_state = state
            cur_mission = cur_state.get("mission", {})
            if cur_mission.get("is_deploying") or cur_mission.get("unpause_blocked_by_tutorial"):
                cur_state = wait_until_unblocked(client, base_url, args.wait_unblock_sec)
                cur_mission = cur_state.get("mission", {})

            if cur_mission.get("is_deploying"):
                pause_test["note"] = "Still in deploy phase after wait; finish deploy to verify pause/resume."
                print("[5/5] Skipping Pause/Resume toggle (still in deploy phase).")
            elif cur_mission.get("unpause_blocked_by_tutorial"):
                # Verify bridge explicitly reports blocked_by_tutorial instead of falsely succeeding
                r_blk = client.post(f"{base_url}/control/pause", json={"paused": False}, timeout=3.0)
                r_blk.raise_for_status()
                pause_test["blocked_probe_resp"] = r_blk.json()
                pause_test["note"] = (
                    "Tutorial_IsUnpauseBlocked() is active (e.g. tut_basics Step 0 before drawing first path). "
                    "Draw a short path or test on a non-tutorial map to verify Resume."
                )
                print(
                    f"[5/5] Unpause currently locked by tutorial: pause_action={r_blk.json().get('pause_action')} "
                    "(draw a short path or test on a non-tutorial map)."
                )
            else:
                was_paused = bool(cur_mission.get("is_paused"))
                if not was_paused:
                    r_p = client.post(f"{base_url}/control/pause", json={"paused": True}, timeout=3.0)
                    r_p.raise_for_status()
                    paused_ok = wait_pause_state(client, base_url, True, 3.0)

                    r_r = client.post(f"{base_url}/control/pause", json={"paused": False}, timeout=3.0)
                    r_r.raise_for_status()
                    resumed_ok = wait_pause_state(client, base_url, False, 3.0)

                    pause_test.update(
                        {
                            "initial_paused": False,
                            "pause_resp": r_p.json(),
                            "verified_paused": paused_ok,
                            "resume_resp": r_r.json(),
                            "verified_resumed": resumed_ok,
                        }
                    )
                else:
                    r_r = client.post(f"{base_url}/control/pause", json={"paused": False}, timeout=3.0)
                    r_r.raise_for_status()
                    resumed_ok = wait_pause_state(client, base_url, False, 3.0)

                    r_p = client.post(f"{base_url}/control/pause", json={"paused": True}, timeout=3.0)
                    r_p.raise_for_status()
                    paused_ok = wait_pause_state(client, base_url, True, 3.0)

                    pause_test.update(
                        {
                            "initial_paused": True,
                            "resume_resp": r_r.json(),
                            "verified_resumed": resumed_ok,
                            "pause_resp": r_p.json(),
                            "verified_paused": paused_ok,
                        }
                    )
                print(
                    f"[5/5] /control/pause test: verified_paused={pause_test.get('verified_paused')} "
                    f"verified_resumed={pause_test.get('verified_resumed')}"
                )
        else:
            print("[5/5] /control/pause toggle skipped (--skip-pause-test).")

        # Optional watch window for live auto-pause verification
        autopause_observed: dict[str, Any] | None = None
        if args.watch_autopause_sec > 0:
            print(f"[watch] Watching for auto_pause_on_new_enemy for {args.watch_autopause_sec:.1f}s...")
            watch_end = time.monotonic() + args.watch_autopause_sec
            last_heartbeat = time.monotonic()
            last_snap: dict[str, Any] = {}
            while time.monotonic() < watch_end:
                rs = client.get(f"{base_url}/state", timeout=2.0)
                if rs.status_code == 200:
                    cur = rs.json()
                    last_snap = cur
                    lap = cur.get("last_auto_pause", {})
                    if lap.get("triggered"):
                        # Allow 1-2 loopback frames for GameServer's GAMEFLAG_PAUSED snapshot to arrive
                        if not cur.get("mission", {}).get("is_paused"):
                            wait_pause_state(client, base_url, True, 2.0)
                            rs2 = client.get(f"{base_url}/state", timeout=2.0)
                            if rs2.status_code == 200:
                                cur = rs2.json()
                                lap = cur.get("last_auto_pause", lap)
                        paused_now = bool(cur.get("mission", {}).get("is_paused"))
                        autopause_observed = {
                            "last_auto_pause": lap,
                            "is_paused": paused_now,
                            "visible_enemies": cur.get("visible_enemies", []),
                        }
                        print(
                            f"[watch] AUTO-PAUSE OBSERVED: is_paused={paused_now} "
                            f"detail={json.dumps(lap, ensure_ascii=False)}"
                        )
                        break
                    now = time.monotonic()
                    if now - last_heartbeat >= 5.0:
                        m = cur.get("mission", {})
                        print(
                            f"[watch] t={m.get('game_time_ms')}ms paused={m.get('is_paused')} "
                            f"visible_enemies={len(cur.get('visible_enemies', []))} "
                            f"(remaining {max(0.0, watch_end - now):.0f}s)"
                        )
                        last_heartbeat = now
                time.sleep(0.2)
            if autopause_observed is None:
                m = last_snap.get("mission", {})
                print(
                    f"[watch] Timed out after {args.watch_autopause_sec:.1f}s without auto-pause "
                    f"(last t={m.get('game_time_ms')}ms, paused={m.get('is_paused')}, "
                    f"visible_enemies={len(last_snap.get('visible_enemies', []))})."
                )

    # Save report JSON (keep full /state + geometry summary + compact geometry metadata)
    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    report = {
        "health_initial": health_initial,
        "health_mission": health_mission,
        "state": state,
        "geometry_summary": geom_summary,
        "geometry_sample": {
            "map": geom.get("map"),
            "doors": geom.get("doors"),
            "windows": geom.get("windows"),
            "walls_count": len(geom.get("walls", [])),
            "pathfinder_meta": {k: v for k, v in geom.get("pathfinder", {}).items() if k != "cells"},
        },
        "fairness_checks": fairness_checks,
        "pause_test": pause_test,
        "autopause_observed": autopause_observed,
    }
    out_path.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"\nReport written to: {out_path.resolve()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
