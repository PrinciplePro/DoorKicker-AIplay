"""Synthetic multi-room maps and realistic /state fixtures for offline Phase 2 tests."""

from __future__ import annotations

from typing import Any

import numpy as np

from tactics.map_graph import COL_COVER, COL_MOVEMENT_BLOCK, COL_SOLID, COL_VISION_BLOCK, COL_WORLD


def _cell_center(cx: int, cz: int, ox: int, oz: int, cs: float = 0.25) -> tuple[float, float]:
    return ((cx + 0.5 - ox) * cs, (cz + 0.5 - oz) * cs)


def build_multiroom_house(
    *,
    door_main_opened: bool = False,
    door_locked_state: bool = True,
    breach_north_wall: bool = False,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Build a 16m x 12m (64x48 cells) synthetic CQB house with:
      - North-West Entry Room (cx 2..30, cz 2..20)
      - South-West Target Room (cx 2..30, cz 22..45), connected via Door D101 at cz=21 (width 1.0m = 4 cells)
      - South-East Armory (cx 32..61, cz 22..45), connected via LOCKED Door D102 at cx=31 (width 1.0m)
      - North-East Side Room (cx 32..61, cz 2..20):
          * Connected to North-West Entry Room via an OPEN 1.0m ARCHWAY (4 cells at cx=31, cz=9..12)
          * Connected to South-East Armory via a NARROW 0.75m (3-cell) Door D103 at cz=21 (cx=46..48)
      - Low cover table inside Target Room (COL_MOVEMENT_BLOCK | COL_COVER, NOT vision-blocking)
      - Exterior window W201 on the south wall
    """
    w, h = 64, 48
    ox, oz = w // 2, h // 2
    cs = 0.25
    wall_flag = COL_WORLD | COL_SOLID | COL_MOVEMENT_BLOCK | COL_VISION_BLOCK

    grid = np.zeros((h, w), dtype=np.uint32)

    # Outer perimeter walls (2-cell thick border on 0..1 and w-2..w-1)
    grid[0:2, :] = wall_flag
    grid[h - 2 : h, :] = wall_flag
    grid[:, 0:2] = wall_flag
    grid[:, w - 2 : w] = wall_flag

    # Horizontal dividing wall at cz = 21
    grid[21, :] = wall_flag
    # Vertical dividing wall at cx = 31
    grid[:, 31] = wall_flag

    # 1. Door D101 on horizontal wall cz=21, cx=14..17 (width = 1.0m, 4 cells)
    if door_main_opened:
        grid[21, 14:18] = 0
    else:
        grid[21, 14:18] = COL_MOVEMENT_BLOCK | COL_VISION_BLOCK

    # 2. Locked Door D102 on vertical wall cx=31, cz=32..35 (width = 1.0m, 4 cells)
    grid[32:36, 31] = COL_MOVEMENT_BLOCK | COL_VISION_BLOCK

    # 3. Narrow 0.75m Door D103 on horizontal wall cz=21, cx=46..48 (3 cells wide!)
    grid[21, 46:49] = COL_MOVEMENT_BLOCK | COL_VISION_BLOCK

    # 4. Open 1.0m archway between NW and NE rooms at cx=31, cz=9..12 (no door entity!)
    grid[9:13, 31] = 0

    # Optional wall breach in horizontal wall at cx=8..11
    if breach_north_wall:
        grid[21, 8:12] = 0

    # Cover table in SW Target Room (blocks movement, provides cover, does NOT block vision)
    grid[30:33, 10:15] = COL_MOVEMENT_BLOCK | COL_COVER

    # Window opening on south wall (vision passes, movement blocked)
    grid[h - 2 : h, 20:25] = COL_MOVEMENT_BLOCK

    def _door_dict(did: int, cx0: int, cx1_ex: int, cz0: int, cz1_ex: int, horiz: bool, opened: bool, locked: bool) -> dict[str, Any]:
        p0 = _cell_center(cx0, cz0, ox, oz, cs)
        p1 = _cell_center(cx1_ex - 1, cz1_ex - 1, ox, oz, cs)
        mx = 0.5 * (p0[0] + p1[0])
        mz = 0.5 * (p0[1] + p1[1])
        half_span = 0.5 * ((cx1_ex - cx0) if horiz else (cz1_ex - cz0)) * cs
        if horiz:
            if opened:
                # Simulate real DK2 door leaf swinging ~170 degrees around hinge (like smoke_phase1b Door #212!)
                aabb_min = [mx - half_span * 1.9, 0.0, mz + 0.12]
                aabb_max = [mx - half_span * 0.1, 10.0, mz + 0.34]
                pos = [0.5 * (aabb_min[0] + aabb_max[0]), 0.0, 0.5 * (aabb_min[2] + aabb_max[2])]
            else:
                aabb_min = [mx - half_span, 0.0, mz - 0.03]
                aabb_max = [mx + half_span, 10.0, mz + 0.03]
                pos = [mx, 0.0, mz]
            fwd = [0.0, 0.0, 1.0]
        else:
            aabb_min = [mx - 0.03, 0.0, mz - half_span]
            aabb_max = [mx + 0.03, 10.0, mz + half_span]
            pos = [mx, 0.0, mz]
            fwd = [1.0, 0.0, 0.0]
        return {
            "id": did,
            "template_name": "door_wood_01",
            "pos": pos,
            "forward": fwd,
            "aabb_min": aabb_min,
            "aabb_max": aabb_max,
            "opened": opened,
            "locked": locked,
        }

    d101 = _door_dict(101, 14, 18, 21, 22, horiz=True, opened=door_main_opened, locked=False)
    d102 = _door_dict(102, 31, 32, 32, 36, horiz=False, opened=False, locked=door_locked_state)
    d103 = _door_dict(103, 46, 49, 21, 22, horiz=True, opened=False, locked=False)

    w201_p0 = _cell_center(20, h - 2, ox, oz, cs)
    w201_p1 = _cell_center(24, h - 2, ox, oz, cs)
    w201_mx = 0.5 * (w201_p0[0] + w201_p1[0])
    w201 = {
        "id": 201,
        "template_name": "window_frame",
        "pos": [w201_mx, 0.0, w201_p0[1]],
        "forward": [0.0, 0.0, 1.0],
        "aabb_min": [w201_mx - 0.625, 0.0, w201_p0[1] - 0.125],
        "aabb_max": [w201_mx + 0.625, 1.0, w201_p0[1] + 0.125],
    }

    geometry = {
        "ok": True,
        "map": {
            "map_xml": "data/maps/synthetic_cqb_house.xml",
            "map_name": "@synthetic_cqb_house",
            "width_meters": int(w * cs),
            "height_meters": int(h * cs),
        },
        "pathfinder": {
            "valid": True,
            "width": w,
            "height": h,
            "cell_size_meters": cs,
            "origin_offset_cells": [ox, oz],
            "static_flags_mask": "0x0000081F",
            "cells": grid.flatten().tolist(),
        },
        "walls": [
            {
                "id": 3,
                "template_name": "Wall",
                "pos": [-7.5, 0.0, -5.5],
                "outlines": [
                    [[0.0, 0.0], [15.0, 0.0], [15.0, 11.0], [0.0, 11.0]],
                ],
            }
        ],
        "doors": [d101, d102, d103],
        "windows": [w201],
    }

    # Place Trooper #400 (FORD) and Trooper #401 (REYNOLDS) in NW Entry Room
    t1_pos = _cell_center(12, 14, ox, oz, cs)
    t2_pos = _cell_center(20, 14, ox, oz, cs)
    # Visible enemy inside SW room (only shown when explicitly added)
    enemy_pos = _cell_center(16, 36, ox, oz, cs)

    # NW Room FOV polygon terminating along the NW room's perimeter walls
    nw_fov = [
        [-7.5, -5.5],
        [-0.25, -5.5],
        [-0.25, -0.75],
        [-7.5, -0.75],
    ]

    state = {
        "ok": True,
        "mission": {
            "map_xml": "data/maps/synthetic_cqb_house.xml",
            "width_meters": 16,
            "height_meters": 12,
            "game_state": 1,
            "game_state_name": "GAMESTATE_RUNNING",
            "mission_ended": False,
            "game_time_ms": 0,
            "is_paused": True,
            "is_deploying": False,
            "is_replaying": False,
            "unpause_blocked_by_tutorial": False,
        },
        "troopers": [
            {
                "id": 400,
                "name": "FORD",
                "playable": True,
                "pos": [t1_pos[0], 0.0, t1_pos[1]],
                "forward": [0.0, 0.0, 1.0],
                "aim_dir": [0.0, 0.0, 1.0],
                "health": 100.0,
                "crouched": False,
                "roe": {"silent": False, "always_wait": False},
                "current_command": 42,
                "current_command_name": "NONE_OR_IDLE",
                "waypoint_count": 0,
                "path_points": [],
                "action_waypoints": [],
                "inventory": [
                    {"slot": 1, "slot_name": "PRIMARY_WEAPON", "item_name": "M16A4", "item_type_name": "FIREARM", "quantity": 31},
                    {"slot": 12, "slot_name": "UTILITY_POUCH1", "item_name": "Flashbang", "item_type_name": "GRENADE", "quantity": 2},
                    {"slot": 13, "slot_name": "UTILITY_POUCH2", "item_name": "Frag Grenade", "item_type_name": "GRENADE", "quantity": 1},
                    {"slot": 16, "slot_name": "SUPPORT_GEAR3", "item_name": "Crowbar", "item_type_name": "CROWBAR", "quantity": 0},
                ],
                "fov_polygon": nw_fov,
            },
            {
                "id": 401,
                "name": "REYNOLDS",
                "playable": True,
                "pos": [t2_pos[0], 0.0, t2_pos[1]],
                "forward": [0.0, 0.0, 1.0],
                "aim_dir": [0.0, 0.0, 1.0],
                "health": 100.0,
                "crouched": False,
                "roe": {"silent": False, "always_wait": False},
                "current_command": 42,
                "current_command_name": "NONE_OR_IDLE",
                "waypoint_count": 0,
                "path_points": [],
                "action_waypoints": [],
                "inventory": [
                    {"slot": 1, "slot_name": "PRIMARY_WEAPON", "item_name": "M16A4", "item_type_name": "FIREARM", "quantity": 31},
                    {"slot": 12, "slot_name": "UTILITY_POUCH1", "item_name": "Flashbang", "item_type_name": "GRENADE", "quantity": 0},
                    {"slot": 14, "slot_name": "SUPPORT_GEAR1", "item_name": "Wall Breach Charge", "item_type_name": "EXPLOSIVE_CHARGE", "quantity": 0},
                ],
                "fov_polygon": nw_fov,
            },
        ],
        "visible_enemies": [
            {
                "id": 500,
                "template_name": "insurgent_ak",
                "human_type_name": "BADGUY",
                "alive": True,
                "pos": [enemy_pos[0], 0.0, enemy_pos[1]],
                "aim_dir": [0.0, 0.0, -1.0],
                "hidden_in_fow": False,
            }
        ],
        "visible_others": [],
        "last_known_ghosts": [
            {"id": 501, "human_type_name": "BADGUY", "pos": [2.0, 0.0, 2.0], "ghost_fade_time_ms": 1500}
        ],
        "doors": [
            {**d101, "health": 100.0, "hidden_in_fow": False},
            {**d102, "health": 100.0, "hidden_in_fow": False},
            {**d103, "health": 100.0, "hidden_in_fow": False},
        ],
    }
    return geometry, state


def build_uniform_corridor_map() -> dict[str, Any]:
    """Long uniform 1.5m (6-cell) corridor + dead-end door to verify zero over-fragmentation."""
    w, h = 40, 20
    ox, oz = w // 2, h // 2
    cs = 0.25
    wall = COL_WORLD | COL_SOLID | COL_MOVEMENT_BLOCK | COL_VISION_BLOCK
    grid = np.full((h, w), wall, dtype=np.uint32)

    # Uniform 6-cell tall corridor (cz=7..12, cx=2..26) leading straight into a 4-cell door at cx=27
    grid[7:13, 2:27] = 0
    # Room on the right side (cx=28..37, cz=3..17)
    grid[3:17, 28:38] = 0
    # Closed door at cx=27, cz=8..11
    grid[8:12, 27] = COL_MOVEMENT_BLOCK | COL_VISION_BLOCK

    p0 = _cell_center(27, 8, ox, oz, cs)
    p1 = _cell_center(27, 11, ox, oz, cs)
    mz = 0.5 * (p0[1] + p1[1])
    door = {
        "id": 301,
        "template_name": "door_wood_01",
        "pos": [p0[0], 0.0, mz],
        "forward": [1.0, 0.0, 0.0],
        "aabb_min": [p0[0] - 0.03, 0.0, mz - 0.5],
        "aabb_max": [p0[0] + 0.03, 10.0, mz + 0.5],
        "opened": False,
        "locked": False,
    }
    return {
        "ok": True,
        "map": {"map_xml": "synthetic_corridor.xml", "width_meters": 10, "height_meters": 5},
        "pathfinder": {
            "valid": True,
            "width": w,
            "height": h,
            "cell_size_meters": cs,
            "origin_offset_cells": [ox, oz],
            "cells": grid.flatten().tolist(),
        },
        "walls": [],
        "doors": [door],
        "windows": [],
    }
