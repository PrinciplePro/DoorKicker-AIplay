"""High-level CQB semantic compiler, legality pre-checker, and engine wp_index remapper.

Compiles human-level tactical primitives into deterministic /path + /action calls:
  - move_and_scan
  - stack_on_door
  - breach_and_enter
  - hold_angle
  - throw_utility

Key safety guarantees:
  1. All legality pre-checks run BEFORE mutating game state (invalid trooper, unreachable
     target, locked door without breaching tool, depleted consumable, LOS/range violations,
     or >2.48m interaction distance return readable errors without touching the bridge).
  2. Real engine wp_index remapping: writes /path first, reads back actual engine
     `path_points` (after MoveAndSlide + spline subdivision), and monotonically projects
     each planned action's world (x, z) onto `path_points` before issuing /action.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any, Literal

from .bridge import BridgeClient, BridgeError
from .geometry import (
    MAX_ENGINE_INTERACT_DIST,
    compute_door_stack,
    compute_entry_destination,
    find_path,
    generate_pie_lookats,
    has_line_of_sight,
    polyline_length,
)
from .map_graph import COL_VISION_BLOCK, ExplorationTracker, MapGraph, Portal

# Matches native/src/game_state.cpp RequiredEquipmentTypeForAction()
_ACTION_EQUIPMENT_RULES: dict[str, tuple[str, bool, bool]] = {
    # action_type: (expected item_type_name, requires_qty_gt_0, slot_mandatory)
    "THROW_GRENADE": ("GRENADE", True, True),
    "PLANT_EXPLOSIVES": ("EXPLOSIVE_CHARGE", True, True),
    "SPY_CAMERA": ("SPY_CAMERA", False, True),
    "CROWBAR": ("CROWBAR", False, True),
    "DYNAMIC_HAMMER": ("DYNAMIC_HAMMER", False, True),
    "BOLT_CUTTER": ("BOLT_CUTTER", False, True),
    "TEC_TORCH": ("TEC_TORCH", False, True),
    "BREACHER_SHOTGUN": ("FIREARM", False, True),
    "PICK_LOCK": ("LOCKPICK", False, False),
}

_DOOR_BREACH_ACTIONS_FOR_LOCKED = (
    "CROWBAR",
    "BREACHER_SHOTGUN",
    "DYNAMIC_HAMMER",
    "PLANT_EXPLOSIVES",
    "TEC_TORCH",
    "PICK_LOCK",
)

_DOOR_ACTIONS = {
    "DOOR_OPEN",
    "DOOR_KICK",
    "DOOR_CLOSE",
    "CROWBAR",
    "PLANT_EXPLOSIVES",
    "DYNAMIC_HAMMER",
    "BREACHER_SHOTGUN",
    "BOLT_CUTTER",
    "TEC_TORCH",
    "PICK_LOCK",
    "SPY_CAMERA",
}


@dataclass
class PlannedAction:
    """World-anchored action intent before projection onto real engine path_points."""

    action_type: str
    desired_pos: tuple[float, float]
    direction: tuple[float, float] | None = None
    v1: tuple[float, float] | None = None
    v2_x: float | None = None
    target_id: int | None = None
    inventory_slot: str | int | None = None
    gocode: str | None = None
    wp_index_hint: int | None = None  # -1 forces last waypoint; None projects desired_pos
    place_before_next: bool = False  # Hints WAIT_FOR_GOCODE to sit 1 wp ahead of door action when possible
    reason: str = ""


@dataclass
class ProjectedAction:
    """Action bound to a verified real engine wp_index after /path readback."""

    planned: PlannedAction
    wp_index: int
    engine_pos: tuple[float, float]
    projection_error_m: float
    target_distance_m: float | None = None


@dataclass
class CompiledOrder:
    """Pre-checked tactical plan ready for dry-run inspection or live bridge execution."""

    ok: bool
    order_name: str
    trooper_id: int
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    polyline: list[tuple[float, float]] = field(default_factory=list)
    clear_existing_path: bool = False
    planned_actions: list[PlannedAction] = field(default_factory=list)
    roe_change: dict[str, Any] | None = None
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass
class ExecutionResult:
    """Outcome of executing a CompiledOrder against dk2_ai_bridge."""

    ok: bool
    compiled: CompiledOrder
    path_response: dict[str, Any] | None = None
    engine_path_points: list[tuple[float, float]] = field(default_factory=list)
    projected_actions: list[ProjectedAction] = field(default_factory=list)
    action_results: list[dict[str, Any]] = field(default_factory=list)
    roe_response: dict[str, Any] | None = None
    errors: list[str] = field(default_factory=list)


# ----------------------------------------------------------------------
# Helper functions (trooper/inventory lookup & real wp_index projection)
# ----------------------------------------------------------------------


def _find_playable_trooper(state: dict[str, Any], trooper_id: int) -> tuple[dict[str, Any] | None, str | None]:
    for tr in state.get("troopers", []):
        if int(tr.get("id", -1)) == int(trooper_id):
            if float(tr.get("health", 0.0)) <= 0.0:
                return None, f"Trooper #{trooper_id} is incapacitated/dead."
            if not bool(tr.get("playable", False)):
                return None, f"Trooper #{trooper_id} is not playable."
            return tr, None
    return None, f"Trooper #{trooper_id} not found in current /state."


def _trooper_pos_xz(trooper: dict[str, Any]) -> tuple[float, float]:
    pos = trooper["pos"]
    return (float(pos[0]), float(pos[2]))


def _teammate_positions(state: dict[str, Any], exclude_trooper_id: int) -> list[tuple[float, float]]:
    out: list[tuple[float, float]] = []
    for tr in state.get("troopers", []):
        if int(tr.get("id", -1)) == exclude_trooper_id:
            continue
        if float(tr.get("health", 0.0)) > 0.0:
            out.append(_trooper_pos_xz(tr))
    return out


def sample_polyline_waypoints(
    polyline: Sequence[tuple[float, float]],
    *,
    simplified: Sequence[tuple[float, float]] | None = None,
    step_meters: float = 1.25,
    max_points: int = 10,
) -> list[list[float]]:
    """Extract compact rounded [x, z] waypoints preserving start, corners, ~step_meters spacing, and end."""
    if not polyline:
        return []
    pts = [(float(p[0]), float(p[1])) for p in polyline]
    if len(pts) == 1:
        return [[round(pts[0][0], 2), round(pts[0][1], 2)]]

    chosen: list[tuple[float, float]] = []
    if simplified and len(simplified) >= 2:
        # Walk simplified segments, preserving corners and subdividing long legs.
        chosen.append((float(simplified[0][0]), float(simplified[0][1])))
        for i in range(1, len(simplified)):
            prev = chosen[-1]
            cur = (float(simplified[i][0]), float(simplified[i][1]))
            dist = math.hypot(cur[0] - prev[0], cur[1] - prev[1])
            if dist > step_meters * 1.15:
                n_sub = max(2, int(math.ceil(dist / step_meters)))
                for s in range(1, n_sub):
                    t = s / float(n_sub)
                    chosen.append((prev[0] + (cur[0] - prev[0]) * t, prev[1] + (cur[1] - prev[1]) * t))
            if math.hypot(cur[0] - chosen[-1][0], cur[1] - chosen[-1][1]) >= 0.08 or i == len(simplified) - 1:
                chosen.append(cur)
    else:
        chosen.append(pts[0])
        acc = 0.0
        for i in range(1, len(pts)):
            acc += math.hypot(pts[i][0] - pts[i - 1][0], pts[i][1] - pts[i - 1][1])
            if acc >= step_meters and i < len(pts) - 1:
                chosen.append(pts[i])
                acc = 0.0
        if math.hypot(pts[-1][0] - chosen[-1][0], pts[-1][1] - chosen[-1][1]) >= 0.05:
            chosen.append(pts[-1])

    if len(chosen) > max_points and max_points >= 2:
        keep = [0]
        stride = (len(chosen) - 1) / float(max_points - 1)
        for k in range(1, max_points - 1):
            idx = int(round(k * stride))
            if idx != keep[-1] and idx < len(chosen) - 1:
                keep.append(idx)
        keep.append(len(chosen) - 1)
        chosen = [chosen[i] for i in keep]

    return [[round(p[0], 2), round(p[1], 2)] for p in chosen]


def _compute_path_detour_metrics(
    start_xz: tuple[float, float],
    goal_xz: tuple[float, float],
    path_length_m: float,
) -> tuple[float, float]:
    """Return (straight_dist_m, detour_ratio)."""
    straight_dist = math.hypot(goal_xz[0] - start_xz[0], goal_xz[1] - start_xz[1])
    if straight_dist >= 0.30:
        detour_ratio = round(path_length_m / straight_dist, 2)
    else:
        detour_ratio = 1.0
    return round(straight_dist, 2), detour_ratio


def _build_sustained_look_stations(
    points: Sequence[tuple[float, float]],
    *,
    spacing_meters: float = 1.5,
    max_stations: int = 6,
) -> list[tuple[float, float]]:
    """Select start, intermediate (~1.5m apart), and end stations for sustained mid-path aiming."""
    if not points:
        return []
    if len(points) == 1:
        return [(float(points[0][0]), float(points[0][1]))]

    stations: list[tuple[float, float]] = [(float(points[0][0]), float(points[0][1]))]
    acc = 0.0
    for i in range(1, len(points)):
        d = math.hypot(points[i][0] - points[i - 1][0], points[i][1] - points[i - 1][1])
        acc += d
        if acc >= spacing_meters and i < len(points) - 1:
            stations.append((float(points[i][0]), float(points[i][1])))
            acc = 0.0
    end_pt = (float(points[-1][0]), float(points[-1][1]))
    if math.hypot(end_pt[0] - stations[-1][0], end_pt[1] - stations[-1][1]) >= 0.25:
        stations.append(end_pt)
    elif len(stations) >= 2:
        stations[-1] = end_pt

    if len(stations) > max_stations and max_stations >= 2:
        keep = [0]
        stride = (len(stations) - 1) / float(max_stations - 1)
        for k in range(1, max_stations - 1):
            idx = int(round(k * stride))
            if idx != keep[-1] and idx < len(stations) - 1:
                keep.append(idx)
        keep.append(len(stations) - 1)
        stations = [stations[i] for i in keep]
    return stations


def _find_matching_inventory_slot(
    trooper: dict[str, Any],
    action_type: str,
    *,
    preferred_name_substr: str | None = None,
    explicit_slot: str | int | None = None,
) -> tuple[str | None, str | None]:
    """Validate/select inventory slot for an equipment-gated action. Returns (slot_name, error_msg)."""
    rule = _ACTION_EQUIPMENT_RULES.get(action_type)
    if rule is None:
        return (str(explicit_slot) if explicit_slot is not None else None), None

    req_item_type, req_qty, slot_mandatory = rule
    inv = trooper.get("inventory", [])

    if explicit_slot is not None:
        matched_item = None
        for item in inv:
            if (isinstance(explicit_slot, int) and int(item.get("slot", -1)) == explicit_slot) or (
                str(item.get("slot_name", "")).upper() == str(explicit_slot).upper()
            ):
                matched_item = item
                break
        if matched_item is None:
            return None, f"Requested inventory slot '{explicit_slot}' is empty or invalid on trooper #{trooper['id']}."
        if str(matched_item.get("item_type_name", "")).upper() != req_item_type:
            return None, (
                f"Slot '{matched_item.get('slot_name')}' holds {matched_item.get('item_type_name')}, "
                f"but {action_type} requires {req_item_type}."
            )
        if req_qty and int(matched_item.get("quantity", 0)) <= 0:
            return None, f"Slot '{matched_item.get('slot_name')}' ({matched_item.get('item_name')}) is depleted (qty=0)."
        return str(matched_item["slot_name"]), None

    start_slot = 12 if action_type == "BREACHER_SHOTGUN" else 1
    candidates: list[dict[str, Any]] = []
    for item in inv:
        if int(item.get("slot", 0)) < start_slot:
            continue
        if str(item.get("item_type_name", "")).upper() != req_item_type:
            continue
        if req_qty and int(item.get("quantity", 0)) <= 0:
            continue
        candidates.append(item)

    if preferred_name_substr and preferred_name_substr.lower() != "any":
        needle = preferred_name_substr.lower()
        filtered = [c for c in candidates if needle in str(c.get("item_name", "")).lower()]
        if filtered:
            return str(filtered[0]["slot_name"]), None
        return None, (
            f"Trooper #{trooper['id']} has no remaining '{preferred_name_substr}' ({req_item_type}) "
            f"(available: {[c.get('item_name') for c in candidates]})."
        )

    if candidates:
        return str(candidates[0]["slot_name"]), None

    if slot_mandatory:
        return None, f"Trooper #{trooper['id']} lacks required {req_item_type} for {action_type}."
    return None, None


def _select_auto_door_action(trooper: dict[str, Any], portal: Portal) -> tuple[str | None, str | None, str | None]:
    """Pick an appropriate door action automatically. Returns (action_type, slot_name, error_msg)."""
    if portal.destroyed or portal.opened:
        return None, None, None
    if not portal.locked:
        return "DOOR_OPEN", None, None
    for act in _DOOR_BREACH_ACTIONS_FOR_LOCKED:
        slot, err = _find_matching_inventory_slot(trooper, act)
        if err is None:
            return act, slot, None
    return None, None, f"Door {portal.portal_id} is locked and trooper #{trooper['id']} has no compatible breach tool."


def _validate_door_action(
    trooper: dict[str, Any],
    portal: Portal,
    action_type: str,
    *,
    explicit_slot: str | int | None = None,
) -> tuple[str | None, str | None, str | None]:
    """Validate requested door action. Returns (resolved_action, resolved_slot, error_msg)."""
    act = action_type.strip().upper()
    if act == "AUTO":
        return _select_auto_door_action(trooper, portal)
    if act not in _DOOR_ACTIONS:
        return None, None, f"Unsupported door action '{action_type}'."
    if portal.destroyed:
        return None, None, f"Door {portal.portal_id} is already destroyed."
    if portal.opened and act in ("DOOR_OPEN", "DOOR_KICK", "CROWBAR", "PICK_LOCK", "BREACHER_SHOTGUN", "DYNAMIC_HAMMER"):
        return None, None, f"Door {portal.portal_id} is already open."
    if portal.locked and act in ("DOOR_OPEN", "DOOR_KICK"):
        return None, None, (
            f"Door {portal.portal_id} is locked; {act} cannot open it "
            f"(use CROWBAR, PLANT_EXPLOSIVES, BREACHER_SHOTGUN, DYNAMIC_HAMMER, TEC_TORCH, or PICK_LOCK)."
        )
    slot, err = _find_matching_inventory_slot(trooper, act, explicit_slot=explicit_slot)
    if err is not None:
        return None, None, err
    return act, slot, None


def project_actions_to_engine_waypoints(
    planned_actions: Sequence[PlannedAction],
    engine_path_points: Sequence[tuple[float, float]],
    *,
    trooper_origin_xz: tuple[float, float] | None = None,
    map_graph: MapGraph | None = None,
    max_interact_dist: float = MAX_ENGINE_INTERACT_DIST,
) -> tuple[list[ProjectedAction], list[str]]:
    """Monotonically map PlannedActions onto real engine path_points after /path readback.

    Returns (projected_actions, errors). Enforces the <= 2.48m proximity gate against
    actual post-MoveAndSlide engine waypoint coordinates for non-LookAt/non-Grenade targets.
    """
    projected: list[ProjectedAction] = []
    errors: list[str] = []

    n_pts = len(engine_path_points)
    if n_pts == 0:
        origin = trooper_origin_xz if trooper_origin_xz is not None else (0.0, 0.0)
        for act in planned_actions:
            tdist = _check_target_dist(act, origin, map_graph)
            if tdist is not None and tdist > max_interact_dist:
                errors.append(
                    f"Action {act.action_type} on target #{act.target_id} is {tdist:.2f}m away (> {max_interact_dist:.2f}m)."
                )
                continue
            projected.append(
                ProjectedAction(
                    planned=act,
                    wp_index=0,
                    engine_pos=origin,
                    projection_error_m=round(math.hypot(origin[0] - act.desired_pos[0], origin[1] - act.desired_pos[1]), 4),
                    target_distance_m=tdist,
                )
            )
        return projected, errors

    cursor = 0
    for idx_in_list, act in enumerate(planned_actions):
        if act.wp_index_hint == -1:
            best_idx = n_pts - 1
        else:
            # Allow tiny step-back only when two consecutive actions intentionally share desired_pos.
            search_start = cursor
            if idx_in_list > 0:
                prev_pos = planned_actions[idx_in_list - 1].desired_pos
                if math.hypot(act.desired_pos[0] - prev_pos[0], act.desired_pos[1] - prev_pos[1]) < 0.15:
                    search_start = max(0, cursor)

            best_idx = search_start
            best_score = float("inf")
            for k in range(search_start, n_pts):
                px, pz = engine_path_points[k]
                d = math.hypot(px - act.desired_pos[0], pz - act.desired_pos[1])
                # Tiny tie-break favors earlier monotonic match so overlapping loops don't jump ahead.
                score = d + 0.002 * (k - search_start)
                if score < best_score:
                    best_score = score
                    best_idx = k

        # Avoid co-locating two actions on the exact same wp_index when engine waypoints allow spacing,
        # because DK2's server may coalesce/replace multiple ActionWPs sharing one wp_index.
        if act.place_before_next and best_idx >= 1 and idx_in_list + 1 < len(planned_actions):
            nxt = planned_actions[idx_in_list + 1]
            if math.hypot(nxt.desired_pos[0] - act.desired_pos[0], nxt.desired_pos[1] - act.desired_pos[1]) < 0.25:
                cand_prev = best_idx - 1
                if cand_prev >= cursor and (not projected or projected[-1].wp_index < cand_prev):
                    best_idx = cand_prev
                elif projected and projected[-1].wp_index == best_idx:
                    # Pull co-located preceding passive LookAt back to make room: LookAt < Wait < DoorAction.
                    if (
                        projected[-1].planned.action_type in ("LOOK_AT_DIR", "LOOK_AT_DIR_LOCKED", "LOOK_AT_POINT")
                        and cand_prev >= 1
                        and (len(projected) < 2 or projected[-2].wp_index < cand_prev - 1)
                    ):
                        look_idx = cand_prev - 1
                        look_pos = engine_path_points[look_idx]
                        projected[-1].wp_index = look_idx
                        projected[-1].engine_pos = look_pos
                        projected[-1].projection_error_m = round(
                            math.hypot(
                                look_pos[0] - projected[-1].planned.desired_pos[0],
                                look_pos[1] - projected[-1].planned.desired_pos[1],
                            ),
                            4,
                        )
                        best_idx = cand_prev
                        cursor = cand_prev
                    elif (
                        projected[-1].planned.action_type in ("LOOK_AT_DIR", "LOOK_AT_DIR_LOCKED", "LOOK_AT_POINT")
                        and cand_prev >= 0
                        and (len(projected) < 2 or projected[-2].wp_index <= cand_prev)
                    ):
                        best_idx = cand_prev
                        cursor = cand_prev
        elif projected and best_idx == projected[-1].wp_index:
            # If current action landed on the previous action's wp_index (e.g. LookAt + Wait without door),
            # pull passive LookAt back 1 waypoint when safe, or step current forward 1 if non-target/within range.
            prev_p = projected[-1]
            if (
                prev_p.planned.action_type in ("LOOK_AT_DIR", "LOOK_AT_DIR_LOCKED", "LOOK_AT_POINT")
                and best_idx >= 1
                and (len(projected) < 2 or projected[-2].wp_index < best_idx - 1)
            ):
                new_prev_idx = best_idx - 1
                new_prev_pos = engine_path_points[new_prev_idx]
                prev_p.wp_index = new_prev_idx
                prev_p.engine_pos = new_prev_pos
                prev_p.projection_error_m = round(
                    math.hypot(
                        new_prev_pos[0] - prev_p.planned.desired_pos[0],
                        new_prev_pos[1] - prev_p.planned.desired_pos[1],
                    ),
                    4,
                )
            elif best_idx + 1 < n_pts:
                cand_next_pos = engine_path_points[best_idx + 1]
                cand_tdist = _check_target_dist(act, cand_next_pos, map_graph)
                if cand_tdist is None or cand_tdist <= max_interact_dist:
                    best_idx = best_idx + 1

        epos = engine_path_points[best_idx]
        tdist = _check_target_dist(act, epos, map_graph)

        # If MoveAndSlide pushed the chosen waypoint slightly past 2.48m from a target door,
        # rescue by selecting the nearest valid waypoint within <= 2.48m along the path.
        if tdist is not None and tdist > max_interact_dist and map_graph is not None:
            rescued_idx = None
            rescued_err = float("inf")
            for k in range(cursor, n_pts):
                cand_pos = engine_path_points[k]
                cd = _check_target_dist(act, cand_pos, map_graph)
                if cd is not None and cd <= max_interact_dist:
                    err_to_des = math.hypot(cand_pos[0] - act.desired_pos[0], cand_pos[1] - act.desired_pos[1])
                    if err_to_des < rescued_err:
                        rescued_err = err_to_des
                        rescued_idx = k
            if rescued_idx is not None:
                best_idx = rescued_idx
                epos = engine_path_points[best_idx]
                tdist = _check_target_dist(act, epos, map_graph)
            else:
                errors.append(
                    f"Post-readback {act.action_type} on target #{act.target_id}: no engine waypoint within "
                    f"{max_interact_dist:.2f}m (nearest mapped wp={best_idx} at {tdist:.2f}m)."
                )
                continue

        cursor = max(cursor, best_idx)
        proj_err = math.hypot(epos[0] - act.desired_pos[0], epos[1] - act.desired_pos[1])
        projected.append(
            ProjectedAction(
                planned=act,
                wp_index=best_idx,
                engine_pos=epos,
                projection_error_m=round(proj_err, 4),
                target_distance_m=round(tdist, 4) if tdist is not None else None,
            )
        )

    return projected, errors


def _check_target_dist(
    act: PlannedAction,
    wp_pos: tuple[float, float],
    map_graph: MapGraph | None,
) -> float | None:
    if not act.target_id:
        return None
    if act.action_type in ("LOOK_AT_DIR", "LOOK_AT_DIR_LOCKED", "LOOK_AT_POINT", "THROW_GRENADE"):
        return None
    if map_graph is None:
        return None
    portal = map_graph.portal_by_id(act.target_id)
    if portal is None:
        return None
    return math.hypot(wp_pos[0] - portal.center[0], wp_pos[1] - portal.center[1])


# ----------------------------------------------------------------------
# TacticalCompiler
# ----------------------------------------------------------------------


class TacticalCompiler:
    """High-level CQB order compiler & executor backed by MapGraph and BridgeClient."""

    def __init__(
        self,
        map_graph: MapGraph,
        *,
        bridge: BridgeClient | None = None,
        exploration: ExplorationTracker | None = None,
    ) -> None:
        self.map_graph = map_graph
        self.bridge = bridge
        self.exploration = exploration

    # ------------------------------------------------------------------
    # Execution engine (writes /path -> reads real path_points -> projects -> /action)
    # ------------------------------------------------------------------

    def execute(
        self,
        compiled: CompiledOrder,
        *,
        bridge: BridgeClient | None = None,
        trooper_origin_xz: tuple[float, float] | None = None,
        verify_sync: bool = True,
    ) -> ExecutionResult:
        br = bridge if bridge is not None else self.bridge
        if not compiled.ok:
            return ExecutionResult(ok=False, compiled=compiled, errors=list(compiled.errors))
        if br is None:
            return ExecutionResult(ok=False, compiled=compiled, errors=["No BridgeClient provided for live execution."])

        exec_errors: list[str] = []
        roe_resp: dict[str, Any] | None = None
        path_resp: dict[str, Any] | None = None
        engine_pts: list[tuple[float, float]] = []

        try:
            if compiled.roe_change:
                roe_resp = br.set_roe(
                    trooper_id=compiled.trooper_id,
                    silent=compiled.roe_change.get("silent"),
                    always_wait=compiled.roe_change.get("always_wait"),
                    verify_sync=verify_sync,
                )

            if compiled.polyline:
                path_resp = br.set_path(
                    compiled.trooper_id,
                    compiled.polyline,
                    auto_actions=False,
                    readback=True,
                )
                engine_pts = list(path_resp.get("path_points", []))
                if not engine_pts and int(path_resp.get("waypoint_count", 0)) > 0:
                    st = br.get_state(include_fov=False)
                    tr, _ = _find_playable_trooper(st, compiled.trooper_id)
                    if tr:
                        engine_pts = [(float(p[0]), float(p[1])) for p in tr.get("path_points", [])]
            elif compiled.clear_existing_path:
                path_resp = br.clear_path(compiled.trooper_id, readback=True)
                engine_pts = []

            if trooper_origin_xz is None and not engine_pts:
                st = br.get_state(include_fov=False)
                tr, _ = _find_playable_trooper(st, compiled.trooper_id)
                if tr:
                    trooper_origin_xz = _trooper_pos_xz(tr)

            projected, proj_errors = project_actions_to_engine_waypoints(
                compiled.planned_actions,
                engine_pts,
                trooper_origin_xz=trooper_origin_xz,
                map_graph=self.map_graph,
            )
            if proj_errors:
                return ExecutionResult(
                    ok=False,
                    compiled=compiled,
                    path_response=path_resp,
                    engine_path_points=engine_pts,
                    projected_actions=projected,
                    roe_response=roe_resp,
                    errors=proj_errors,
                )

            # Track known ActionWP IDs locally across batch to avoid redundant pre-GET per action.
            known_ids: set[int] | None = None
            if verify_sync and projected:
                st_cur = br.get_state(include_fov=False)
                tr_cur, _ = _find_playable_trooper(st_cur, compiled.trooper_id)
                known_ids = {int(a["id"]) for a in (tr_cur.get("action_waypoints", []) if tr_cur else [])}

            action_results: list[dict[str, Any]] = []
            for proj in projected:
                act = proj.planned
                resp = br.add_action(
                    compiled.trooper_id,
                    act.action_type,
                    wp_index=proj.wp_index,
                    direction=act.direction,
                    v1=act.v1,
                    v2_x=act.v2_x,
                    target_id=act.target_id,
                    inventory_slot=act.inventory_slot,
                    gocode=act.gocode,
                    verify_sync=verify_sync,
                    known_action_ids=known_ids,
                )
                action_results.append(resp)
                if verify_sync:
                    synced_act = resp.get("synced_action")
                    if synced_act is not None and known_ids is not None:
                        known_ids.add(int(synced_act["id"]))
                    if not resp.get("synced", False):
                        exec_errors.append(
                            f"Action {act.action_type} at wp={proj.wp_index} did not sync back within timeout."
                        )
                    elif synced_act and (synced_act.get("disabled") or synced_act.get("invalid")):
                        exec_errors.append(
                            f"Action {act.action_type} at wp={proj.wp_index} was rejected by server "
                            f"(disabled={synced_act.get('disabled')}, invalid={synced_act.get('invalid')})."
                        )

            return ExecutionResult(
                ok=(len(exec_errors) == 0),
                compiled=compiled,
                path_response=path_resp,
                engine_path_points=engine_pts,
                projected_actions=projected,
                action_results=action_results,
                roe_response=roe_resp,
                errors=exec_errors,
            )
        except BridgeError as exc:
            exec_errors.append(str(exc))
            return ExecutionResult(
                ok=False,
                compiled=compiled,
                path_response=path_resp,
                engine_path_points=engine_pts,
                roe_response=roe_resp,
                errors=exec_errors,
            )

    # ------------------------------------------------------------------
    # 1. move_and_scan
    # ------------------------------------------------------------------

    def compile_move_and_scan(
        self,
        state: dict[str, Any],
        trooper_id: int,
        target: tuple[float, float] | str,
        *,
        look_dir: tuple[float, float] | None = None,
        look_at_pos: tuple[float, float] | None = None,
        look_at_door_id: int | None = None,
        auto_pie: bool = True,
        crouch: bool | None = None,
        silent: bool | None = None,
        gocode: str | None = None,
        gocode_at: Literal["start", "end"] = "end",
        passable_door_ids: set[int] | None = None,
    ) -> CompiledOrder:
        tr, err = _find_playable_trooper(state, trooper_id)
        if err is not None or tr is None:
            return CompiledOrder(False, "move_and_scan", trooper_id, errors=[err or "invalid trooper"])

        start_xz = _trooper_pos_xz(tr)
        warnings: list[str] = []

        # Resolve target room ID or explicit world XZ coordinate
        if isinstance(target, str):
            rid = target.strip().upper()
            room = self.map_graph.rooms.get(rid)
            if room is None:
                return CompiledOrder(False, "move_and_scan", trooper_id, errors=[f"Unknown target room '{target}'."])
            goal_xz = room.centroid
            if self.exploration is not None:
                blinds = self.exploration.blind_spots_in_room(rid, max_points=1)
                if blinds:
                    goal_xz = blinds[0]
        else:
            goal_xz = (float(target[0]), float(target[1]))

        path = find_path(self.map_graph, start_xz, goal_xz, passable_door_ids=passable_door_ids)
        if not path.reachable:
            return CompiledOrder(
                False,
                "move_and_scan",
                trooper_id,
                errors=[f"Target {target} at {goal_xz} is unreachable ({path.reason})."],
            )

        if not self.map_graph.is_walkable_world(*goal_xz):
            actual_end = path.points[-1]
            warnings.append(
                f"Target {[round(goal_xz[0], 2), round(goal_xz[1], 2)]} is inside an obstacle/cover cell; "
                f"snapped to nearest walkable point {[round(actual_end[0], 2), round(actual_end[1], 2)]}."
            )

        straight_dist_m, detour_ratio = _compute_path_detour_metrics(start_xz, path.points[-1], path.length_meters)
        sampled_waypoints = sample_polyline_waypoints(path.points, simplified=path.simplified_points)
        if detour_ratio > 1.8 and path.length_meters >= 1.5:
            warnings.append(
                f"High detour_ratio={detour_ratio:.2f} (path={path.length_meters:.2f}m vs straight={straight_dist_m:.2f}m); "
                f"inspect sampled_waypoints={sampled_waypoints} before executing to avoid unintended exposure."
            )

        planned: list[PlannedAction] = []
        if crouch is not None and bool(tr.get("crouched", False)) != bool(crouch):
            planned.append(
                PlannedAction(
                    action_type="CROUCH_TOGGLE",
                    desired_pos=path.points[0],
                    reason="set_crouch_stance",
                )
            )

        if gocode and gocode_at == "start":
            planned.append(
                PlannedAction(
                    action_type="WAIT_FOR_GOCODE",
                    desired_pos=path.points[0],
                    gocode=gocode,
                    reason=f"wait_gocode_{gocode}_start",
                )
            )

        # Resolve muzzle orientation along movement (sustained start -> ~1.5m midpoints -> end)
        if look_at_door_id is not None:
            door = self.map_graph.door_by_entity_id(look_at_door_id)
            if door is None:
                return CompiledOrder(
                    False,
                    "move_and_scan",
                    trooper_id,
                    errors=[f"look_at_door_id={look_at_door_id} not found in map graph."],
                )
            stations = _build_sustained_look_stations(path.points, spacing_meters=1.5)
            for s_idx, s_pt in enumerate(stations):
                is_last = s_idx == len(stations) - 1
                planned.append(
                    PlannedAction(
                        action_type="LOOK_AT_POINT",
                        desired_pos=s_pt,
                        direction=door.center,
                        wp_index_hint=-1 if is_last else None,
                        reason=f"{'hold' if is_last else 'watch'}_door_{door.portal_id}",
                    )
                )
        elif look_at_pos is not None:
            look_pt = (float(look_at_pos[0]), float(look_at_pos[1]))
            stations = _build_sustained_look_stations(path.points, spacing_meters=1.5)
            for s_idx, s_pt in enumerate(stations):
                is_last = s_idx == len(stations) - 1
                planned.append(
                    PlannedAction(
                        action_type="LOOK_AT_POINT",
                        desired_pos=s_pt,
                        direction=look_pt,
                        wp_index_hint=-1 if is_last else None,
                        reason="look_at_explicit_point" if is_last else "sustain_look_at_point",
                    )
                )
        elif look_dir is not None:
            dlen = math.hypot(look_dir[0], look_dir[1])
            if dlen < 1e-5:
                return CompiledOrder(False, "move_and_scan", trooper_id, errors=["look_dir must be a non-zero vector."])
            ndir = (look_dir[0] / dlen, look_dir[1] / dlen)
            stations = _build_sustained_look_stations(path.points, spacing_meters=1.5)
            for s_idx, s_pt in enumerate(stations):
                is_last = s_idx == len(stations) - 1
                planned.append(
                    PlannedAction(
                        action_type="LOOK_AT_DIR_LOCKED",
                        desired_pos=s_pt,
                        direction=ndir,
                        wp_index_hint=-1 if is_last else None,
                        reason="look_at_explicit_dir" if is_last else "sustain_look_dir_locked",
                    )
                )
        elif auto_pie:
            mates = _teammate_positions(state, trooper_id)
            lookats = generate_pie_lookats(
                self.map_graph,
                path.points,
                exploration=self.exploration,
                teammate_positions=mates,
                ignore_door_ids=passable_door_ids,
            )
            for lp in lookats:
                if lp.friendly_warning:
                    warnings.append(f"Muzzle near teammate along pie scan at {lp.world_pos}.")
                planned.append(
                    PlannedAction(
                        action_type=lp.action_type,
                        desired_pos=lp.world_pos,
                        direction=lp.direction,
                        reason=lp.reason,
                    )
                )

        if gocode and gocode_at == "end":
            planned.append(
                PlannedAction(
                    action_type="WAIT_FOR_GOCODE",
                    desired_pos=path.points[-1],
                    gocode=gocode,
                    wp_index_hint=-1,
                    reason=f"wait_gocode_{gocode}_end",
                )
            )

        roe_change = {"silent": bool(silent)} if silent is not None else None
        return CompiledOrder(
            ok=True,
            order_name="move_and_scan",
            trooper_id=trooper_id,
            warnings=warnings,
            polyline=path.points,
            planned_actions=planned,
            roe_change=roe_change,
            metadata={
                "goal": [round(goal_xz[0], 3), round(goal_xz[1], 3)],
                "path_length_m": path.length_meters,
                "straight_dist_m": straight_dist_m,
                "detour_ratio": detour_ratio,
                "sampled_waypoints": sampled_waypoints,
            },
        )

    def move_and_scan(
        self,
        state: dict[str, Any],
        trooper_id: int,
        target: tuple[float, float] | str,
        *,
        execute: bool = True,
        **kwargs: Any,
    ) -> ExecutionResult | CompiledOrder:
        compiled = self.compile_move_and_scan(state, trooper_id, target, **kwargs)
        if not execute:
            return compiled
        return self.execute(compiled)

    # ------------------------------------------------------------------
    # 2. stack_on_door
    # ------------------------------------------------------------------

    def compile_stack_on_door(
        self,
        state: dict[str, Any],
        trooper_id: int,
        door_id: int,
        *,
        side: Literal["auto", "left", "right"] = "auto",
        action: str | None = "DOOR_OPEN",
        inventory_slot: str | int | None = None,
        gocode: str | None = None,
        crouch: bool | None = None,
        auto_pie: bool = True,
        standoff_normal: float = 0.65,
    ) -> CompiledOrder:
        tr, err = _find_playable_trooper(state, trooper_id)
        if err is not None or tr is None:
            return CompiledOrder(False, "stack_on_door", trooper_id, errors=[err or "invalid trooper"])

        portal = self.map_graph.door_by_entity_id(door_id)
        if portal is None:
            return CompiledOrder(False, "stack_on_door", trooper_id, errors=[f"Door D{door_id} not found in map graph."])

        resolved_action: str | None = None
        resolved_slot: str | None = None
        if action is not None:
            resolved_action, resolved_slot, act_err = _validate_door_action(
                tr, portal, action, explicit_slot=inventory_slot
            )
            if act_err is not None:
                return CompiledOrder(False, "stack_on_door", trooper_id, errors=[act_err])

        start_xz = _trooper_pos_xz(tr)
        stack_opts = compute_door_stack(
            self.map_graph,
            door_id,
            start_xz,
            side=side,
            standoff_normal=standoff_normal,
        )
        if not stack_opts:
            return CompiledOrder(
                False,
                "stack_on_door",
                trooper_id,
                errors=[f"No reachable safe stacking position within {MAX_ENGINE_INTERACT_DIST:.2f}m of {portal.portal_id}."],
            )
        chosen = stack_opts[0]
        if chosen.door_dist > MAX_ENGINE_INTERACT_DIST:
            return CompiledOrder(
                False,
                "stack_on_door",
                trooper_id,
                errors=[f"Stack point distance {chosen.door_dist:.2f}m exceeds {MAX_ENGINE_INTERACT_DIST:.2f}m limit."],
            )

        path = find_path(self.map_graph, start_xz, chosen.pos, passable_door_ids=None)
        if not path.reachable:
            return CompiledOrder(
                False,
                "stack_on_door",
                trooper_id,
                errors=[f"Stack position {chosen.pos} for {portal.portal_id} is unreachable ({path.reason})."],
            )

        warnings: list[str] = []
        if not chosen.avoids_fatal_funnel:
            warnings.append(f"Narrow doorway geometry forced centered stack at {portal.portal_id}.")

        planned: list[PlannedAction] = []
        if crouch is not None and bool(tr.get("crouched", False)) != bool(crouch):
            planned.append(PlannedAction("CROUCH_TOGGLE", path.points[0], reason="set_crouch_stance"))

        if auto_pie and path.length_meters >= 1.2:
            mates = _teammate_positions(state, trooper_id)
            pie = generate_pie_lookats(
                self.map_graph,
                path.points[:-1],
                exploration=self.exploration,
                focus_portals={portal.portal_id},
                teammate_positions=mates,
                max_lookats=3,
            )
            for lp in pie:
                planned.append(PlannedAction(lp.action_type, lp.world_pos, direction=lp.direction, reason=lp.reason))

        # Final muzzle orientation toward doorway center at stack position.
        planned.append(
            PlannedAction(
                action_type="LOOK_AT_DIR",
                desired_pos=chosen.pos,
                direction=chosen.look_dir,
                reason=f"cover_{portal.portal_id}",
            )
        )

        if gocode:
            planned.append(
                PlannedAction(
                    action_type="WAIT_FOR_GOCODE",
                    desired_pos=chosen.pos,
                    gocode=gocode,
                    place_before_next=(resolved_action is not None),
                    reason=f"stack_wait_gocode_{gocode}",
                )
            )

        if resolved_action is not None:
            planned.append(
                PlannedAction(
                    action_type=resolved_action,
                    desired_pos=chosen.pos,
                    target_id=door_id,
                    inventory_slot=resolved_slot,
                    wp_index_hint=-1,
                    reason=f"{resolved_action.lower()}_{portal.portal_id}",
                )
            )

        stack_straight_m, stack_detour_ratio = _compute_path_detour_metrics(start_xz, chosen.pos, path.length_meters)
        stack_sampled = sample_polyline_waypoints(path.points, simplified=path.simplified_points)
        if stack_detour_ratio > 1.8 and path.length_meters >= 1.5:
            warnings.append(
                f"High detour_ratio={stack_detour_ratio:.2f} (path={path.length_meters:.2f}m vs straight={stack_straight_m:.2f}m) "
                f"to stack on {portal.portal_id}."
            )

        return CompiledOrder(
            ok=True,
            order_name="stack_on_door",
            trooper_id=trooper_id,
            warnings=warnings,
            polyline=path.points,
            planned_actions=planned,
            metadata={
                "door_id": door_id,
                "portal_id": portal.portal_id,
                "stack_side": chosen.side,
                "stack_pos": list(chosen.pos),
                "door_dist_m": chosen.door_dist,
                "avoids_fatal_funnel": chosen.avoids_fatal_funnel,
                "resolved_action": resolved_action,
                "target_room": chosen.target_room,
                "path_length_m": path.length_meters,
                "straight_dist_m": stack_straight_m,
                "detour_ratio": stack_detour_ratio,
                "sampled_waypoints": stack_sampled,
            },
        )

    def stack_on_door(
        self,
        state: dict[str, Any],
        trooper_id: int,
        door_id: int,
        *,
        execute: bool = True,
        **kwargs: Any,
    ) -> ExecutionResult | CompiledOrder:
        compiled = self.compile_stack_on_door(state, trooper_id, door_id, **kwargs)
        if not execute:
            return compiled
        return self.execute(compiled)

    # ------------------------------------------------------------------
    # 3. breach_and_enter
    # ------------------------------------------------------------------

    def compile_breach_and_enter(
        self,
        state: dict[str, Any],
        trooper_id: int,
        door_id: int,
        *,
        entry_direction: Literal["auto", "left", "right", "center"] = "auto",
        breach_action: str | None = "DOOR_OPEN",
        inventory_slot: str | int | None = None,
        stack_side: Literal["auto", "left", "right"] = "auto",
        stack_standoff_normal: float = 0.65,
        gocode: str | None = None,
        depth_meters: float = 2.0,
        target_pos: tuple[float, float] | None = None,
        crouch: bool | None = None,
    ) -> CompiledOrder:
        tr, err = _find_playable_trooper(state, trooper_id)
        if err is not None or tr is None:
            return CompiledOrder(False, "breach_and_enter", trooper_id, errors=[err or "invalid trooper"])

        portal = self.map_graph.door_by_entity_id(door_id)
        if portal is None:
            return CompiledOrder(False, "breach_and_enter", trooper_id, errors=[f"Door D{door_id} not found in map graph."])

        warnings: list[str] = []
        resolved_action: str | None = None
        resolved_slot: str | None = None

        if breach_action is not None:
            if portal.opened or portal.destroyed:
                warnings.append(f"Door {portal.portal_id} is already open; skipping {breach_action} and proceeding with entry.")
            else:
                resolved_action, resolved_slot, act_err = _validate_door_action(
                    tr, portal, breach_action, explicit_slot=inventory_slot
                )
                if act_err is not None:
                    return CompiledOrder(False, "breach_and_enter", trooper_id, errors=[act_err])

        start_xz = _trooper_pos_xz(tr)
        needs_door_reach = resolved_action is not None
        stack_opts = compute_door_stack(
            self.map_graph,
            door_id,
            start_xz,
            side=stack_side,
            standoff_normal=stack_standoff_normal,
            enforce_interact_dist=needs_door_reach,
        )
        if not stack_opts:
            return CompiledOrder(
                False,
                "breach_and_enter",
                trooper_id,
                errors=[f"No reachable stack position within {MAX_ENGINE_INTERACT_DIST:.2f}m of {portal.portal_id}."],
            )
        chosen_stack = stack_opts[0]
        if resolved_action is not None and chosen_stack.door_dist > MAX_ENGINE_INTERACT_DIST:
            return CompiledOrder(
                False,
                "breach_and_enter",
                trooper_id,
                errors=[f"Stack position exceeds {MAX_ENGINE_INTERACT_DIST:.2f}m reach ({chosen_stack.door_dist:.2f}m)."],
            )

        # Stage 1 path: current pos -> stack_pos (do NOT cross closed door yet).
        leg1 = find_path(self.map_graph, start_xz, chosen_stack.pos, passable_door_ids=None)
        if not leg1.reachable:
            return CompiledOrder(
                False,
                "breach_and_enter",
                trooper_id,
                errors=[f"Cannot reach stack point {chosen_stack.pos} for {portal.portal_id} ({leg1.reason})."],
            )

        # Determine post-breach destination inside target room using virtual door passability.
        chosen_dir = entry_direction
        if target_pos is not None:
            entry_dest = (float(target_pos[0]), float(target_pos[1]))
        else:
            dest_res = compute_entry_destination(
                self.map_graph,
                door_id,
                chosen_stack.pos,
                entry_direction=entry_direction,
                depth_meters=depth_meters,
                exploration=self.exploration,
            )
            if dest_res is None:
                return CompiledOrder(
                    False,
                    "breach_and_enter",
                    trooper_id,
                    errors=[f"No reachable entry destination inside room beyond {portal.portal_id}."],
                )
            entry_dest, chosen_dir = dest_res

        # Stage 2 path: stack_pos -> entry_dest WITH target door virtually passable!
        leg2 = find_path(self.map_graph, chosen_stack.pos, entry_dest, passable_door_ids={door_id})
        if not leg2.reachable:
            return CompiledOrder(
                False,
                "breach_and_enter",
                trooper_id,
                errors=[f"Entry point {entry_dest} beyond {portal.portal_id} is unreachable ({leg2.reason})."],
            )

        # Concatenate leg1 + leg2 cleanly without duplicating the stack vertex.
        combined_poly = list(leg1.points)
        for pt in leg2.points[1:]:
            if math.hypot(pt[0] - combined_poly[-1][0], pt[1] - combined_poly[-1][1]) >= 0.05:
                combined_poly.append(pt)

        planned: list[PlannedAction] = []
        if crouch is not None and bool(tr.get("crouched", False)) != bool(crouch):
            planned.append(PlannedAction("CROUCH_TOGGLE", combined_poly[0], reason="set_crouch_stance"))

        # Cover doorway while approaching stack point
        planned.append(
            PlannedAction(
                action_type="LOOK_AT_DIR",
                desired_pos=chosen_stack.pos,
                direction=chosen_stack.look_dir,
                reason=f"approach_cover_{portal.portal_id}",
            )
        )

        # Synchronize at Go-Code right at stack point (1 wp ahead of door action if co-located)
        if gocode:
            planned.append(
                PlannedAction(
                    action_type="WAIT_FOR_GOCODE",
                    desired_pos=chosen_stack.pos,
                    gocode=gocode,
                    place_before_next=(resolved_action is not None),
                    reason=f"breach_wait_gocode_{gocode}",
                )
            )

        # Breach / open door from verified <=2.48m stack spot
        if resolved_action is not None:
            planned.append(
                PlannedAction(
                    action_type=resolved_action,
                    desired_pos=chosen_stack.pos,
                    target_id=door_id,
                    inventory_slot=resolved_slot,
                    reason=f"breach_{resolved_action.lower()}_{portal.portal_id}",
                )
            )

        # Dynamic pie-slicing look-ats during room entry:
        # Exclude the doorway we just crossed so troopers sweep forward/flank blind spots and
        # interior portals of the target room instead of staring backward at the entry door!
        mates = _teammate_positions(state, trooper_id)
        target_room_portals: set[str] = set()
        if chosen_stack.target_room and chosen_stack.target_room in self.map_graph.rooms:
            for pid in self.map_graph.rooms[chosen_stack.target_room].portal_ids:
                po = self.map_graph.portals.get(pid)
                if po is not None and pid != portal.portal_id and po.kind in ("door", "archway"):
                    target_room_portals.add(pid)

        # Compute inward unit vector so entry pie stations start at/past the doorway threshold.
        inward_sign = -portal.side_sign_for_point(chosen_stack.pos)
        inward_n = (portal.normal[0] * inward_sign, portal.normal[1] * inward_sign)
        entry_segment = [
            pt
            for pt in leg2.points
            if ((pt[0] - portal.center[0]) * inward_n[0] + (pt[1] - portal.center[1]) * inward_n[1]) >= -0.15
        ]
        if len(entry_segment) < 2:
            entry_segment = list(leg2.points)

        entry_lookats = generate_pie_lookats(
            self.map_graph,
            entry_segment,
            exploration=self.exploration,
            focus_portals=target_room_portals if target_room_portals else None,
            exclude_portals={portal.portal_id},
            teammate_positions=mates,
            ignore_door_ids={door_id},
            min_spacing_meters=0.75,
            max_lookats=4,
        )
        for lp in entry_lookats:
            if math.hypot(lp.world_pos[0] - chosen_stack.pos[0], lp.world_pos[1] - chosen_stack.pos[1]) < 0.35:
                continue
            if lp.friendly_warning:
                warnings.append(f"Entry muzzle check near teammate at {lp.world_pos}.")
            planned.append(
                PlannedAction(
                    action_type=lp.action_type,
                    desired_pos=lp.world_pos,
                    direction=lp.direction,
                    reason=f"entry_{lp.reason}",
                )
            )

        total_len_m = round(polyline_length(combined_poly), 3)
        breach_straight_m, breach_detour_ratio = _compute_path_detour_metrics(start_xz, entry_dest, total_len_m)
        breach_sampled = sample_polyline_waypoints(combined_poly)
        if breach_detour_ratio > 1.8 and total_len_m >= 1.5:
            warnings.append(
                f"High detour_ratio={breach_detour_ratio:.2f} (path={total_len_m:.2f}m vs straight={breach_straight_m:.2f}m) "
                f"for breach_and_enter via {portal.portal_id}."
            )

        return CompiledOrder(
            ok=True,
            order_name="breach_and_enter",
            trooper_id=trooper_id,
            warnings=warnings,
            polyline=combined_poly,
            planned_actions=planned,
            metadata={
                "door_id": door_id,
                "portal_id": portal.portal_id,
                "stack_side": chosen_stack.side,
                "stack_pos": list(chosen_stack.pos),
                "door_dist_m": chosen_stack.door_dist,
                "avoids_fatal_funnel": chosen_stack.avoids_fatal_funnel,
                "entry_direction": chosen_dir,
                "entry_dest": list(entry_dest),
                "breach_action": resolved_action,
                "target_room": chosen_stack.target_room,
                "total_length_m": total_len_m,
                "straight_dist_m": breach_straight_m,
                "detour_ratio": breach_detour_ratio,
                "sampled_waypoints": breach_sampled,
            },
        )

    def breach_and_enter(
        self,
        state: dict[str, Any],
        trooper_id: int,
        door_id: int,
        *,
        execute: bool = True,
        **kwargs: Any,
    ) -> ExecutionResult | CompiledOrder:
        compiled = self.compile_breach_and_enter(state, trooper_id, door_id, **kwargs)
        if not execute:
            return compiled
        return self.execute(compiled)

    # ------------------------------------------------------------------
    # 4. hold_angle
    # ------------------------------------------------------------------

    def compile_hold_angle(
        self,
        state: dict[str, Any],
        trooper_id: int,
        *,
        target_pos: tuple[float, float] | None = None,
        door_id: int | None = None,
        room_id: str | None = None,
        stand_pos: tuple[float, float] | None = None,
        crouch: bool | None = None,
        silent: bool | None = None,
        gocode: str | None = None,
        lock_direction: bool = True,
    ) -> CompiledOrder:
        tr, err = _find_playable_trooper(state, trooper_id)
        if err is not None or tr is None:
            return CompiledOrder(False, "hold_angle", trooper_id, errors=[err or "invalid trooper"])

        start_xz = _trooper_pos_xz(tr)
        warnings: list[str] = []

        # Resolve watch target coordinate
        watch_pt: tuple[float, float] | None = None
        watch_label = "point"
        ignore_doors: set[int] = set()

        if door_id is not None:
            portal = self.map_graph.door_by_entity_id(door_id)
            if portal is None:
                return CompiledOrder(False, "hold_angle", trooper_id, errors=[f"Door D{door_id} not found."])
            watch_pt = portal.center
            watch_label = portal.portal_id
            ignore_doors.add(door_id)
        elif room_id is not None:
            rid = room_id.strip().upper()
            room = self.map_graph.rooms.get(rid)
            if room is None:
                return CompiledOrder(False, "hold_angle", trooper_id, errors=[f"Room '{room_id}' not found."])
            # Prefer a portal connecting trooper's room to the target room if adjacent.
            my_room = self.map_graph.room_at(*start_xz)
            watch_pt = room.centroid
            watch_label = rid
            if my_room is not None:
                for nxt, po in self.map_graph.neighbors(my_room, include_windows=True, include_locked=True):
                    if nxt == rid:
                        watch_pt = po.center
                        watch_label = po.portal_id
                        if po.entity_id is not None:
                            ignore_doors.add(po.entity_id)
                        break
        elif target_pos is not None:
            watch_pt = (float(target_pos[0]), float(target_pos[1]))
        else:
            return CompiledOrder(
                False,
                "hold_angle",
                trooper_id,
                errors=["hold_angle requires one of target_pos, door_id, or room_id."],
            )

        polyline: list[tuple[float, float]] = []
        clear_existing = False
        anchor_pos = start_xz

        if stand_pos is not None:
            dest = (float(stand_pos[0]), float(stand_pos[1]))
            if math.hypot(dest[0] - start_xz[0], dest[1] - start_xz[1]) > 0.25:
                path = find_path(self.map_graph, start_xz, dest)
                if not path.reachable:
                    return CompiledOrder(
                        False,
                        "hold_angle",
                        trooper_id,
                        errors=[f"Overwatch stand_pos {dest} is unreachable ({path.reason})."],
                    )
                polyline = path.points
                anchor_pos = polyline[-1]
            else:
                clear_existing = True
        else:
            clear_existing = True

        dx = watch_pt[0] - anchor_pos[0]
        dz = watch_pt[1] - anchor_pos[1]
        dist = math.hypot(dx, dz)
        if dist < 0.15:
            return CompiledOrder(
                False,
                "hold_angle",
                trooper_id,
                errors=["Hold anchor position is identical to watch target; cannot determine angle."],
            )
        aim_dir = (round(dx / dist, 4), round(dz / dist, 4))

        if not has_line_of_sight(self.map_graph, anchor_pos, watch_pt, block_mask=COL_VISION_BLOCK, ignore_door_ids=ignore_doors):
            warnings.append(f"Vision to {watch_label} from {anchor_pos} is obstructed by wall/cover.")

        planned: list[PlannedAction] = []
        if crouch is not None and bool(tr.get("crouched", False)) != bool(crouch):
            planned.append(PlannedAction("CROUCH_TOGGLE", anchor_pos, wp_index_hint=-1 if polyline else 0, reason="crouch_overwatch"))

        planned.append(
            PlannedAction(
                action_type="LOOK_AT_DIR_LOCKED" if lock_direction else "LOOK_AT_DIR",
                desired_pos=anchor_pos,
                direction=aim_dir,
                wp_index_hint=-1 if polyline else 0,
                reason=f"hold_angle_{watch_label}",
            )
        )
        if gocode:
            planned.append(
                PlannedAction(
                    action_type="WAIT_FOR_GOCODE",
                    desired_pos=anchor_pos,
                    gocode=gocode,
                    wp_index_hint=-1 if polyline else 0,
                    reason=f"hold_wait_gocode_{gocode}",
                )
            )

        roe_change = {"silent": bool(silent)} if silent is not None else None
        return CompiledOrder(
            ok=True,
            order_name="hold_angle",
            trooper_id=trooper_id,
            warnings=warnings,
            polyline=polyline,
            clear_existing_path=clear_existing,
            planned_actions=planned,
            roe_change=roe_change,
            metadata={"anchor_pos": list(anchor_pos), "watch_target": list(watch_pt), "aim_dir": list(aim_dir)},
        )

    def hold_angle(
        self,
        state: dict[str, Any],
        trooper_id: int,
        *,
        execute: bool = True,
        **kwargs: Any,
    ) -> ExecutionResult | CompiledOrder:
        compiled = self.compile_hold_angle(state, trooper_id, **kwargs)
        if not execute:
            return compiled
        return self.execute(compiled)

    # ------------------------------------------------------------------
    # 5. throw_utility
    # ------------------------------------------------------------------

    def compile_throw_utility(
        self,
        state: dict[str, Any],
        trooper_id: int,
        target_pos: tuple[float, float],
        *,
        utility_kind: str = "flashbang",
        inventory_slot: str | int | None = None,
        throw_from_pos: tuple[float, float] | None = None,
        gocode: str | None = None,
        ignore_door_ids: set[int] | None = None,
        max_throw_range_m: float = 14.0,
    ) -> CompiledOrder:
        tr, err = _find_playable_trooper(state, trooper_id)
        if err is not None or tr is None:
            return CompiledOrder(False, "throw_utility", trooper_id, errors=[err or "invalid trooper"])

        slot_name, slot_err = _find_matching_inventory_slot(
            tr,
            "THROW_GRENADE",
            preferred_name_substr=utility_kind if inventory_slot is None else None,
            explicit_slot=inventory_slot,
        )
        if slot_err is not None or slot_name is None:
            return CompiledOrder(False, "throw_utility", trooper_id, errors=[slot_err or "No grenade slot available."])

        start_xz = _trooper_pos_xz(tr)
        target_xz = (float(target_pos[0]), float(target_pos[1]))

        polyline: list[tuple[float, float]] = []
        throw_origin = start_xz
        if throw_from_pos is not None:
            dest = (float(throw_from_pos[0]), float(throw_from_pos[1]))
            if math.hypot(dest[0] - start_xz[0], dest[1] - start_xz[1]) > 0.25:
                path = find_path(self.map_graph, start_xz, dest)
                if not path.reachable:
                    return CompiledOrder(
                        False,
                        "throw_utility",
                        trooper_id,
                        errors=[f"throw_from_pos {dest} is unreachable ({path.reason})."],
                    )
                polyline = path.points
                throw_origin = polyline[-1]

        throw_dist = math.hypot(target_xz[0] - throw_origin[0], target_xz[1] - throw_origin[1])
        if throw_dist < 0.6:
            return CompiledOrder(
                False,
                "throw_utility",
                trooper_id,
                errors=[f"Grenade target is dangerously close to thrower ({throw_dist:.2f}m < 0.6m)."],
            )
        if throw_dist > max_throw_range_m:
            return CompiledOrder(
                False,
                "throw_utility",
                trooper_id,
                errors=[f"Grenade target is out of throw range ({throw_dist:.2f}m > {max_throw_range_m:.2f}m)."],
            )

        # Verify throw corridor is not blocked by a solid vision-blocking wall.
        if not has_line_of_sight(
            self.map_graph,
            throw_origin,
            target_xz,
            block_mask=COL_VISION_BLOCK,
            ignore_door_ids=ignore_door_ids,
        ):
            return CompiledOrder(
                False,
                "throw_utility",
                trooper_id,
                errors=[f"No unobstructed throw trajectory from {throw_origin} to {target_xz} (wall/closed door in path)."],
            )

        planned: list[PlannedAction] = []
        if gocode:
            planned.append(
                PlannedAction(
                    action_type="WAIT_FOR_GOCODE",
                    desired_pos=throw_origin,
                    gocode=gocode,
                    place_before_next=True,
                    reason=f"throw_wait_gocode_{gocode}",
                )
            )
        planned.append(
            PlannedAction(
                action_type="THROW_GRENADE",
                desired_pos=throw_origin,
                v1=target_xz,
                direction=target_xz,
                v2_x=round(throw_dist, 3),
                inventory_slot=slot_name,
                wp_index_hint=-1 if polyline else 0,
                reason=f"throw_{utility_kind}",
            )
        )

        return CompiledOrder(
            ok=True,
            order_name="throw_utility",
            trooper_id=trooper_id,
            polyline=polyline,
            planned_actions=planned,
            metadata={
                "utility_kind": utility_kind,
                "inventory_slot": slot_name,
                "throw_origin": list(throw_origin),
                "target_pos": list(target_xz),
                "throw_dist_m": round(throw_dist, 3),
            },
        )

    def throw_utility(
        self,
        state: dict[str, Any],
        trooper_id: int,
        target_pos: tuple[float, float],
        *,
        execute: bool = True,
        **kwargs: Any,
    ) -> ExecutionResult | CompiledOrder:
        compiled = self.compile_throw_utility(state, trooper_id, target_pos, **kwargs)
        if not execute:
            return compiled
        return self.execute(compiled)
