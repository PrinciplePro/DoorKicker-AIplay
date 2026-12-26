"""Collision-safe A* pathfinding, 2D DDA raycasting, CQB door stacking, and auto pie-slicing.

Key anti-footgun invariants:
  - Never hard-inflates walls to the point of sealing narrow 0.75m-1.0m doors/corridors:
    uses Chebyshev clearance distance transform as a soft cost penalty, downgraded inside
    doorway Portal zones so troopers naturally center through narrow openings.
  - Supports `passable_door_ids` in A* and DDA so `breach_and_enter` can plan smoothly
    through closed target doors without misclassifying the far room as unreachable.
  - Strictly enforces `<= 2.48m` interaction distance on `compute_door_stack` (engine
    server disables non-wall interactions beyond 2.49m).
"""

from __future__ import annotations

import heapq
import math
from collections import deque
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Literal

import numpy as np

from .map_graph import (
    COL_BLOCK_WALK,
    COL_COVER,
    COL_VISION_BLOCK,
    ExplorationTracker,
    MapGraph,
    Portal,
)

MAX_ENGINE_INTERACT_DIST = 2.48


@dataclass
class RayHit:
    """Result of a 2D grid DDA raycast."""

    hit: bool
    distance: float
    hit_pos: tuple[float, float]
    hit_cell: tuple[int, int] | None
    cells_traversed: list[tuple[int, int]] = field(default_factory=list)


@dataclass
class PathResult:
    """Result of collision-safe A* pathfinding."""

    reachable: bool
    points: list[tuple[float, float]]  # Clean resampled world XZ polyline (<= max_step_meters)
    simplified_points: list[tuple[float, float]]  # Corner vertices after string pulling
    raw_cells: list[tuple[int, int]]
    length_meters: float
    reason: str = "ok"
    used_passable_doors: list[int] = field(default_factory=list)


@dataclass
class DoorStackOption:
    """Safe CQB door-stacking position beside a doorway jamb."""

    door_id: int
    side: Literal["left", "right", "center"]
    pos: tuple[float, float]
    look_dir: tuple[float, float]
    door_dist: float
    avoids_fatal_funnel: bool
    from_room: str | None
    target_room: str | None
    score: float


@dataclass
class LookAtPoint:
    """Planned muzzle orientation waypoint along a path."""

    world_pos: tuple[float, float]
    path_progress: float  # Cumulative arc-length meters along path
    action_type: Literal["LOOK_AT_DIR", "LOOK_AT_POINT"]
    direction: tuple[float, float]  # Unit (dx, dz) for LOOK_AT_DIR, or world (x, z) for LOOK_AT_POINT
    reason: str
    friendly_warning: bool = False


def _normalize_2d(dx: float, dz: float) -> tuple[float, float]:
    length = math.hypot(dx, dz)
    if length < 1e-9:
        return (1.0, 0.0)
    return (dx / length, dz / length)


def _angle_diff_deg(d1: tuple[float, float], d2: tuple[float, float]) -> float:
    dot = max(-1.0, min(1.0, d1[0] * d2[0] + d1[1] * d2[1]))
    return math.degrees(math.acos(dot))


def _build_vision_block_grid(
    map_graph: MapGraph,
    block_mask: int = COL_VISION_BLOCK,
    ignore_door_ids: set[int] | None = None,
) -> np.ndarray:
    grid = (map_graph.cells & block_mask) != 0
    if ignore_door_ids:
        for did in ignore_door_ids:
            portal = map_graph.door_by_entity_id(did)
            if portal is not None:
                carve = map_graph.door_cells_mask(portal, normal_half_thickness=0.38, tangent_inset=0.06)
                grid[carve] = False
    return grid


# ----------------------------------------------------------------------
# 2D Grid DDA Raycasting & Line-of-Sight
# ----------------------------------------------------------------------


def cast_ray_dda(
    map_graph: MapGraph,
    origin_xz: tuple[float, float],
    dir_xz: tuple[float, float],
    max_dist: float = 18.0,
    *,
    block_mask: int = COL_VISION_BLOCK,
    ignore_door_ids: set[int] | None = None,
    block_grid: np.ndarray | None = None,
    record_cells: bool = False,
) -> RayHit:
    """Exact Amanatides-Woo 2D grid DDA raycast in world meters."""
    ux, uz = _normalize_2d(dir_xz[0], dir_xz[1])
    cs = map_graph.cell_size
    ox, oz = map_graph.origin_offset
    w, h = map_graph.width, map_graph.height

    gx = origin_xz[0] / cs + ox
    gz = origin_xz[1] / cs + oz
    cx = int(math.floor(gx))
    cz = int(math.floor(gz))

    grid = block_grid if block_grid is not None else _build_vision_block_grid(map_graph, block_mask, ignore_door_ids)
    max_t_cells = max_dist / cs

    step_x = 1 if ux > 1e-9 else (-1 if ux < -1e-9 else 0)
    step_z = 1 if uz > 1e-9 else (-1 if uz < -1e-9 else 0)

    if step_x > 0:
        t_max_x = (cx + 1.0 - gx) / ux
        t_delta_x = 1.0 / ux
    elif step_x < 0:
        t_max_x = (gx - cx) / (-ux)
        t_delta_x = 1.0 / (-ux)
    else:
        t_max_x = float("inf")
        t_delta_x = float("inf")

    if step_z > 0:
        t_max_z = (cz + 1.0 - gz) / uz
        t_delta_z = 1.0 / uz
    elif step_z < 0:
        t_max_z = (gz - cz) / (-uz)
        t_delta_z = 1.0 / (-uz)
    else:
        t_max_z = float("inf")
        t_delta_z = float("inf")

    traversed: list[tuple[int, int]] = []
    if record_cells and 0 <= cx < w and 0 <= cz < h:
        traversed.append((cx, cz))

    t_cells = 0.0
    max_steps = w + h + 4
    for _ in range(max_steps):
        if t_max_x < t_max_z:
            t_cells = t_max_x
            t_max_x += t_delta_x
            cx += step_x
        else:
            t_cells = t_max_z
            t_max_z += t_delta_z
            cz += step_z

        if t_cells > max_t_cells:
            end_x = origin_xz[0] + ux * max_dist
            end_z = origin_xz[1] + uz * max_dist
            return RayHit(False, max_dist, (end_x, end_z), None, traversed)

        if not (0 <= cx < w and 0 <= cz < h):
            dist_m = t_cells * cs
            return RayHit(True, dist_m, (origin_xz[0] + ux * dist_m, origin_xz[1] + uz * dist_m), None, traversed)

        if bool(grid[cz, cx]):
            dist_m = t_cells * cs
            return RayHit(
                True,
                dist_m,
                (origin_xz[0] + ux * dist_m, origin_xz[1] + uz * dist_m),
                (cx, cz),
                traversed,
            )

        if record_cells:
            traversed.append((cx, cz))

    end_x = origin_xz[0] + ux * max_dist
    end_z = origin_xz[1] + uz * max_dist
    return RayHit(False, max_dist, (end_x, end_z), None, traversed)


def has_line_of_sight(
    map_graph: MapGraph,
    p0: tuple[float, float],
    p1: tuple[float, float],
    *,
    block_mask: int = COL_VISION_BLOCK,
    ignore_door_ids: set[int] | None = None,
    block_grid: np.ndarray | None = None,
) -> bool:
    """Return True if segment p0 -> p1 does not strike any cell in block_mask."""
    dx = p1[0] - p0[0]
    dz = p1[1] - p0[1]
    dist = math.hypot(dx, dz)
    if dist < 1e-4:
        return True
    # Stop epsilon shy of target endpoint so aiming directly at a wall-mounted door/corner succeeds cleanly.
    check_dist = max(0.0, dist - 0.05)
    hit = cast_ray_dda(
        map_graph,
        p0,
        (dx, dz),
        max_dist=check_dist,
        block_mask=block_mask,
        ignore_door_ids=ignore_door_ids,
        block_grid=block_grid,
    )
    return not hit.hit


# ----------------------------------------------------------------------
# Collision-Safe A* Pathfinding (soft clearance + narrow-door protection)
# ----------------------------------------------------------------------


def compute_clearance_grid(blocked: np.ndarray) -> np.ndarray:
    """Compute Chebyshev (8-neighbor) cell distance from all blocked cells and map border."""
    h, w = blocked.shape
    dist = np.full((h, w), -1, dtype=np.int32)
    q: deque[tuple[int, int]] = deque()

    b_list = blocked.tolist()
    d_list = dist.tolist()
    for z in range(h):
        for x in range(w):
            if b_list[z][x]:
                d_list[z][x] = 0
                q.append((x, z))

    # Also treat outside of map bounds as clearance=0 source (cells on outer edge get >= 1).
    if not q:
        dist.fill(8)
        return dist

    while q:
        cx, cz = q.popleft()
        nd = d_list[cz][cx] + 1
        if nd > 6:
            # Beyond 6 cells (1.5m), extra clearance offers no additional path cost distinction.
            continue
        z0 = cz - 1 if cz > 0 else 0
        z1 = cz + 1 if cz + 1 < h else h - 1
        x0 = cx - 1 if cx > 0 else 0
        x1 = cx + 1 if cx + 1 < w else w - 1
        for nz in range(z0, z1 + 1):
            row_d = d_list[nz]
            for nx in range(x0, x1 + 1):
                if row_d[nx] == -1:
                    row_d[nx] = nd
                    q.append((nx, nz))

    dist = np.asarray(d_list, dtype=np.int32)
    dist[dist == -1] = 7
    return dist


def _build_walk_grids(
    map_graph: MapGraph,
    passable_door_ids: set[int] | None,
) -> tuple[np.ndarray, np.ndarray, list[int]]:
    """Return (blocked_mask, portal_zone_mask, applied_door_ids)."""
    blocked = (map_graph.cells & COL_BLOCK_WALK) != 0
    portal_zone = np.zeros((map_graph.height, map_graph.width), dtype=bool)
    applied_doors: list[int] = []

    pass_set = set(passable_door_ids) if passable_door_ids else set()

    for portal in map_graph.portals.values():
        if portal.kind == "door" and portal.entity_id is not None:
            is_virtual_pass = portal.entity_id in pass_set
            if is_virtual_pass:
                carve = map_graph.door_cells_mask(portal, normal_half_thickness=0.38, tangent_inset=0.10)
                blocked[carve] = False
                applied_doors.append(portal.entity_id)
            if is_virtual_pass or portal.opened or portal.destroyed:
                zone = map_graph.door_cells_mask(portal, normal_half_thickness=0.75, tangent_inset=-0.20)
                portal_zone |= zone
        elif portal.kind == "archway":
            zone = map_graph.door_cells_mask(portal, normal_half_thickness=0.75, tangent_inset=-0.20)
            portal_zone |= zone

    return blocked, portal_zone, applied_doors


def _snap_to_walkable(
    map_graph: MapGraph,
    blocked: np.ndarray,
    clearance: np.ndarray,
    world_xz: tuple[float, float],
    max_radius_cells: int = 2,
) -> tuple[int, int] | None:
    cx, cz = map_graph.world_to_cell(world_xz[0], world_xz[1])
    if map_graph.in_bounds(cx, cz) and not blocked[cz, cx]:
        return (cx, cz)
    best: tuple[int, int] | None = None
    best_key = (1e9, 1e9)
    for r in range(1, max_radius_cells + 1):
        for dz in range(-r, r + 1):
            for dx in range(-r, r + 1):
                nx, nz = cx + dx, cz + dz
                if not map_graph.in_bounds(nx, nz) or blocked[nz, nx]:
                    continue
                wx, wz = map_graph.cell_to_world(nx, nz)
                d2 = (wx - world_xz[0]) ** 2 + (wz - world_xz[1]) ** 2
                key = (d2, -int(clearance[nz, nx]))
                if key < best_key:
                    best_key = key
                    best = (nx, nz)
        if best is not None:
            return best
    return None


def _segment_is_safe(
    map_graph: MapGraph,
    blocked: np.ndarray,
    clearance: np.ndarray,
    portal_zone: np.ndarray,
    p0: tuple[float, float],
    p1: tuple[float, float],
    endpoint_allow_clr1_radius: float = 0.45,
) -> bool:
    """Verify straight segment p0->p1 stays walkable and does not scrape corners outside portals."""
    dx = p1[0] - p0[0]
    dz = p1[1] - p0[1]
    dist = math.hypot(dx, dz)
    if dist < 1e-5:
        return True
    steps = max(2, int(math.ceil(dist / (map_graph.cell_size * 0.45))))
    for i in range(steps + 1):
        t = i / steps
        x = p0[0] + dx * t
        z = p0[1] + dz * t
        cx, cz = map_graph.world_to_cell(x, z)
        if not map_graph.in_bounds(cx, cz) or blocked[cz, cx]:
            return False
        clr = int(clearance[cz, cx])
        if clr < 2 and not bool(portal_zone[cz, cx]):
            d_end = min(t * dist, (1.0 - t) * dist)
            if d_end > endpoint_allow_clr1_radius:
                return False
    return True


def _string_pull(
    map_graph: MapGraph,
    blocked: np.ndarray,
    clearance: np.ndarray,
    portal_zone: np.ndarray,
    points: list[tuple[float, float]],
) -> list[tuple[float, float]]:
    if len(points) <= 2:
        return list(points)
    out = [points[0]]
    anchor = 0
    n = len(points)
    while anchor < n - 1:
        furthest = anchor + 1
        # Greedy farthest-visible point
        for probe in range(n - 1, anchor + 1, -1):
            if _segment_is_safe(map_graph, blocked, clearance, portal_zone, points[anchor], points[probe]):
                furthest = probe
                break
        out.append(points[furthest])
        anchor = furthest
    return out


def resample_polyline(
    points: Sequence[tuple[float, float]],
    max_step_meters: float = 0.50,
) -> list[tuple[float, float]]:
    """Subdivide polyline segments so consecutive points are spaced <= max_step_meters."""
    if not points:
        return []
    out: list[tuple[float, float]] = [(float(points[0][0]), float(points[0][1]))]
    step_lim = max(0.15, float(max_step_meters))
    for i in range(1, len(points)):
        x0, z0 = out[-1]
        x1, z1 = float(points[i][0]), float(points[i][1])
        dist = math.hypot(x1 - x0, z1 - z0)
        if dist < 1e-4:
            continue
        n_seg = max(1, int(math.ceil(dist / step_lim)))
        for s in range(1, n_seg + 1):
            t = s / n_seg
            out.append((round(x0 + (x1 - x0) * t, 4), round(z0 + (z1 - z0) * t, 4)))
    return out


def polyline_length(points: Sequence[tuple[float, float]]) -> float:
    total = 0.0
    for i in range(1, len(points)):
        total += math.hypot(points[i][0] - points[i - 1][0], points[i][1] - points[i - 1][1])
    return total


def find_path(
    map_graph: MapGraph,
    start_xz: tuple[float, float],
    goal_xz: tuple[float, float],
    *,
    passable_door_ids: set[int] | None = None,
    avoid_cover: bool = True,
    wall_hug_weight: float = 0.0,
    max_step_meters: float = 0.50,
    smooth: bool = True,
) -> PathResult:
    """Collision-safe 8-neighbor A* with soft wall clearance, narrow-door protection & string pulling."""
    blocked, portal_zone, applied_doors = _build_walk_grids(map_graph, passable_door_ids)
    clearance = compute_clearance_grid(blocked)

    start_cell = _snap_to_walkable(map_graph, blocked, clearance, start_xz, max_radius_cells=2)
    if start_cell is None:
        return PathResult(False, [], [], [], 0.0, reason="start_blocked", used_passable_doors=applied_doors)

    goal_cell = _snap_to_walkable(map_graph, blocked, clearance, goal_xz, max_radius_cells=2)
    if goal_cell is None:
        return PathResult(False, [], [], [], 0.0, reason="goal_blocked", used_passable_doors=applied_doors)

    if start_cell == goal_cell:
        pts = [(round(start_xz[0], 4), round(start_xz[1], 4)), (round(goal_xz[0], 4), round(goal_xz[1], 4))]
        return PathResult(
            True,
            resample_polyline(pts, max_step_meters),
            pts,
            [start_cell],
            polyline_length(pts),
            reason="ok",
            used_passable_doors=applied_doors,
        )

    h, w = map_graph.height, map_graph.width
    cover = (map_graph.cells & COL_COVER) != 0

    # Precompute cell entry penalty (soft clearance buffer, downgraded near portals so narrow doors stay open).
    penalty = np.zeros((h, w), dtype=np.float64)
    clr1 = clearance == 1
    clr2 = clearance == 2
    penalty[clr1 & ~portal_zone] += 3.2
    penalty[clr1 & portal_zone] += 0.55
    penalty[clr2 & ~portal_zone] += 0.45
    if avoid_cover:
        penalty[cover & ~blocked] += 0.25
    if wall_hug_weight > 0.0:
        # Mild preference for staying ~0.50m-0.75m from walls instead of exposing center of room.
        penalty[(clearance >= 4) & ~portal_zone] += float(wall_hug_weight)

    b_list = blocked.tolist()
    pen_list = penalty.tolist()

    sx, sz = start_cell
    gx, gz = goal_cell

    def heuristic(cx: int, cz: int) -> float:
        dx = abs(cx - gx)
        dz = abs(cz - gz)
        return (dx + dz) + (1.4142135623730951 - 2.0) * min(dx, dz)

    g_score: dict[tuple[int, int], float] = {start_cell: 0.0}
    came_from: dict[tuple[int, int], tuple[int, int]] = {}
    open_heap: list[tuple[float, float, int, int]] = [(heuristic(sx, sz), 0.0, sx, sz)]
    closed: set[tuple[int, int]] = set()

    neighbors_8 = (
        (1, 0, 1.0),
        (-1, 0, 1.0),
        (0, 1, 1.0),
        (0, -1, 1.0),
        (1, 1, 1.4142135623730951),
        (1, -1, 1.4142135623730951),
        (-1, 1, 1.4142135623730951),
        (-1, -1, 1.4142135623730951),
    )

    found = False
    while open_heap:
        _f, cur_g, cx, cz = heapq.heappop(open_heap)
        cur = (cx, cz)
        if cur in closed:
            continue
        if cur == goal_cell:
            found = True
            break
        closed.add(cur)

        for dx, dz, step_cost in neighbors_8:
            nx, nz = cx + dx, cz + dz
            if not (0 <= nx < w and 0 <= nz < h):
                continue
            if b_list[nz][nx]:
                continue
            # Strictly prohibit diagonal corner cutting across solid cells.
            if dx != 0 and dz != 0:
                if b_list[cz][nx] or b_list[nz][cx]:
                    continue
            nxt = (nx, nz)
            if nxt in closed:
                continue
            tentative_g = cur_g + step_cost + pen_list[nz][nx]
            prev_g = g_score.get(nxt)
            if prev_g is None or tentative_g < prev_g:
                g_score[nxt] = tentative_g
                came_from[nxt] = cur
                heapq.heappush(open_heap, (tentative_g + heuristic(nx, nz), tentative_g, nx, nz))

    if not found:
        return PathResult(False, [], [], [], 0.0, reason="unreachable", used_passable_doors=applied_doors)

    # Reconstruct cell path
    raw_cells: list[tuple[int, int]] = []
    cur = goal_cell
    while True:
        raw_cells.append(cur)
        if cur == start_cell:
            break
        cur = came_from[cur]
    raw_cells.reverse()

    world_pts = [map_graph.cell_to_world(cx, cz) for cx, cz in raw_cells]
    # Anchor exact start & goal coordinates if they lie in the same walkable cell.
    if not blocked[start_cell[1], start_cell[0]]:
        world_pts[0] = (float(start_xz[0]), float(start_xz[1]))
    if not blocked[goal_cell[1], goal_cell[0]] and map_graph.world_to_cell(*goal_xz) == goal_cell:
        world_pts[-1] = (float(goal_xz[0]), float(goal_xz[1]))

    simplified = (
        _string_pull(map_graph, blocked, clearance, portal_zone, world_pts) if smooth else list(world_pts)
    )
    simplified = [(round(p[0], 4), round(p[1], 4)) for p in simplified]
    resampled = resample_polyline(simplified, max_step_meters=max_step_meters)
    return PathResult(
        reachable=True,
        points=resampled,
        simplified_points=simplified,
        raw_cells=raw_cells,
        length_meters=round(polyline_length(resampled), 4),
        reason="ok",
        used_passable_doors=applied_doors,
    )


# ----------------------------------------------------------------------
# CQB Door Stacking & Post-Breach Room Entry Geometry
# ----------------------------------------------------------------------


def _facing_basis(face_dir: tuple[float, float]) -> tuple[tuple[float, float], tuple[float, float]]:
    """Return (left_vec, right_vec) in DK2 XZ ground plane (X east, Z south) when looking along face_dir."""
    fx, fz = _normalize_2d(face_dir[0], face_dir[1])
    right = (-fz, fx)
    left = (fz, -fx)
    return left, right


def compute_door_stack(
    map_graph: MapGraph,
    door_id: int,
    from_pos: tuple[float, float],
    *,
    side: Literal["auto", "left", "right"] = "auto",
    standoff_normal: float = 0.65,
    max_interact_dist: float = MAX_ENGINE_INTERACT_DIST,
    enforce_interact_dist: bool = True,
) -> list[DoorStackOption]:
    """Compute safe wall-cover stacking positions beside a door on the trooper's side.

    When `enforce_interact_dist=True` (default, required for any door interaction):
      - Guarantees `distance(pos, door.center) <= min(max_interact_dist, 2.44)` (engine hard cap 2.48m).
    When `enforce_interact_dist=False` (e.g. non-breaching overwatch/follow-up staging):
      - Respects larger `standoff_normal` values cleanly without biasing back toward the door jamb.
    """
    portal = map_graph.door_by_entity_id(door_id)
    if portal is None:
        return []

    if enforce_interact_dist:
        hard_cap = min(float(max_interact_dist), MAX_ENGINE_INTERACT_DIST - 0.04)
    else:
        hard_cap = max(float(max_interact_dist), float(standoff_normal) + 1.5)

    # Determine which side of the door `from_pos` is on.
    from_room = map_graph.room_at(*from_pos)
    if from_room is not None and from_room == portal.room_a and from_room != portal.room_b:
        side_sign = 1.0
    elif from_room is not None and from_room == portal.room_b and from_room != portal.room_a:
        side_sign = -1.0
    else:
        side_sign = portal.side_sign_for_point(from_pos)

    approach_n = (portal.normal[0] * side_sign, portal.normal[1] * side_sign)
    face_dir = (-approach_n[0], -approach_n[1])
    left_vec, right_vec = _facing_basis(face_dir)

    target_room = portal.room_b if side_sign > 0 else portal.room_a
    from_room_resolved = portal.room_a if side_sign > 0 else portal.room_b

    blocked = (map_graph.cells & COL_BLOCK_WALK) != 0
    # Seal target door when computing stack reachability so we never wrap around through the door itself.
    door_seal = map_graph.door_cells_mask(portal, normal_half_thickness=0.36, tangent_inset=-0.04)
    blocked_for_stack = blocked | door_seal
    clearance = compute_clearance_grid(blocked_for_stack)

    # Vision grid ignoring only the target door to test fatal-funnel exposure into the far room.
    vis_open_door = _build_vision_block_grid(map_graph, COL_VISION_BLOCK, ignore_door_ids={door_id})
    deep_far_pt = (
        portal.center[0] + face_dir[0] * 1.75,
        portal.center[1] + face_dir[1] * 1.75,
    )

    half_w = portal.width * 0.5
    sides_to_eval: list[tuple[Literal["left", "right"], tuple[float, float]]] = []
    if side in ("auto", "left"):
        sides_to_eval.append(("left", left_vec))
    if side in ("auto", "right"):
        sides_to_eval.append(("right", right_vec))

    options: list[DoorStackOption] = []

    for side_name, lat_vec in sides_to_eval:
        best_for_side: DoorStackOption | None = None
        lat_candidates = [half_w + 0.45, half_w + 0.35, half_w + 0.25, half_w + 0.12, half_w - 0.05]
        if standoff_normal <= 1.0:
            dn_candidates = [
                standoff_normal,
                max(0.45, standoff_normal - 0.10),
                standoff_normal + 0.15,
                0.55,
                0.80,
                0.95,
            ]
        else:
            dn_candidates = [
                standoff_normal,
                standoff_normal + 0.20,
                standoff_normal - 0.20,
                max(0.75, standoff_normal - 0.45),
                0.95,
            ]

        for lat in lat_candidates:
            for dn in dn_candidates:
                px = portal.center[0] + approach_n[0] * dn + lat_vec[0] * lat
                pz = portal.center[1] + approach_n[1] * dn + lat_vec[1] * lat
                door_dist = math.hypot(px - portal.center[0], pz - portal.center[1])
                if door_dist > hard_cap:
                    continue
                cx, cz = map_graph.world_to_cell(px, pz)
                if not map_graph.in_bounds(cx, cz) or blocked_for_stack[cz, cx]:
                    continue

                # Candidate must be on the same tactical side as trooper (avoid leaking behind adjacent walls).
                cand_room = map_graph.room_at(px, pz)
                if from_room_resolved is not None and cand_room is not None and cand_room != from_room_resolved:
                    continue

                # Must have unobstructed reach on trooper's side to a point just in front of the door.
                threshold_front = (
                    portal.center[0] + approach_n[0] * 0.45,
                    portal.center[1] + approach_n[1] * 0.45,
                )
                if not has_line_of_sight(map_graph, (px, pz), threshold_front, block_mask=COL_BLOCK_WALK):
                    continue

                # Check if candidate avoids the fatal funnel (no direct LOS deep through the doorway).
                exposed_to_funnel = has_line_of_sight(
                    map_graph,
                    (px, pz),
                    deep_far_pt,
                    block_grid=vis_open_door,
                )
                avoids_funnel = (not exposed_to_funnel) and (lat >= half_w + 0.05)

                clr = int(clearance[cz, cx])
                travel_est = math.hypot(px - from_pos[0], pz - from_pos[1])
                score = 0.0
                if avoids_funnel:
                    score += 50.0
                if lat >= half_w + 0.20:
                    score += 12.0
                score += min(clr, 2) * 3.0
                score -= abs(dn - standoff_normal) * 18.0
                score -= travel_est * 1.2
                if enforce_interact_dist:
                    score -= max(0.0, door_dist - 1.35) * 6.0

                if best_for_side is None or score > best_for_side.score:
                    look_dir = _normalize_2d(portal.center[0] - px, portal.center[1] - pz)
                    best_for_side = DoorStackOption(
                        door_id=door_id,
                        side=side_name,
                        pos=(round(px, 4), round(pz, 4)),
                        look_dir=(round(look_dir[0], 4), round(look_dir[1], 4)),
                        door_dist=round(door_dist, 4),
                        avoids_fatal_funnel=avoids_funnel,
                        from_room=from_room_resolved,
                        target_room=target_room,
                        score=round(score, 3),
                    )

        if best_for_side is not None:
            # Confirm real A* reachability from trooper's current position without crossing this door.
            reach = find_path(map_graph, from_pos, best_for_side.pos, passable_door_ids=None, smooth=False)
            if reach.reachable:
                options.append(best_for_side)

    # Graceful fallback for narrow 1m dead-end corridors: centered standoff in front of door.
    if not options:
        for dn in (0.75, 0.60, 0.90, 0.50, 1.10):
            px = portal.center[0] + approach_n[0] * dn
            pz = portal.center[1] + approach_n[1] * dn
            door_dist = math.hypot(px - portal.center[0], pz - portal.center[1])
            if door_dist > hard_cap:
                continue
            cx, cz = map_graph.world_to_cell(px, pz)
            if not map_graph.in_bounds(cx, cz) or blocked_for_stack[cz, cx]:
                continue
            reach = find_path(map_graph, from_pos, (px, pz), passable_door_ids=None, smooth=False)
            if reach.reachable:
                options.append(
                    DoorStackOption(
                        door_id=door_id,
                        side="center",
                        pos=(round(px, 4), round(pz, 4)),
                        look_dir=(round(face_dir[0], 4), round(face_dir[1], 4)),
                        door_dist=round(door_dist, 4),
                        avoids_fatal_funnel=False,
                        from_room=from_room_resolved,
                        target_room=target_room,
                        score=-10.0,
                    )
                )
                break

    options.sort(key=lambda o: -o.score)
    return options


def compute_entry_destination(
    map_graph: MapGraph,
    door_id: int,
    from_pos: tuple[float, float],
    *,
    entry_direction: Literal["auto", "left", "right", "center"] = "auto",
    depth_meters: float = 2.0,
    exploration: ExplorationTracker | None = None,
) -> tuple[tuple[float, float], str] | None:
    """Choose a walkable tactical entry point inside the room beyond `door_id`."""
    portal = map_graph.door_by_entity_id(door_id)
    if portal is None:
        return None

    from_room = map_graph.room_at(*from_pos)
    if from_room is not None and from_room == portal.room_a and from_room != portal.room_b:
        side_sign = 1.0
    elif from_room is not None and from_room == portal.room_b and from_room != portal.room_a:
        side_sign = -1.0
    else:
        side_sign = portal.side_sign_for_point(from_pos)

    inward = (-portal.normal[0] * side_sign, -portal.normal[1] * side_sign)
    left_vec, right_vec = _facing_basis(inward)
    target_room_id = portal.room_b if side_sign > 0 else portal.room_a

    blocked, _pz, _ = _build_walk_grids(map_graph, passable_door_ids={door_id})
    clearance = compute_clearance_grid(blocked)

    # Determine directional sweep preference
    chosen_dir = entry_direction
    if chosen_dir == "auto":
        # Prefer direction with more open room / unseen blind spots on the far side.
        left_score = 0.0
        right_score = 0.0
        for probe_d in (1.0, 1.8):
            for lat_d in (0.8, 1.5):
                lx = portal.center[0] + inward[0] * probe_d + left_vec[0] * lat_d
                lz = portal.center[1] + inward[1] * probe_d + left_vec[1] * lat_d
                rx = portal.center[0] + inward[0] * probe_d + right_vec[0] * lat_d
                rz = portal.center[1] + inward[1] * probe_d + right_vec[1] * lat_d
                lcx, lcz = map_graph.world_to_cell(lx, lz)
                rcx, rcz = map_graph.world_to_cell(rx, rz)
                if map_graph.in_bounds(lcx, lcz) and not blocked[lcz, lcx]:
                    left_score += 1.0 + (
                        1.0 if (exploration is not None and not exploration.explored_mask[lcz, lcx]) else 0.0
                    )
                if map_graph.in_bounds(rcx, rcz) and not blocked[rcz, rcx]:
                    right_score += 1.0 + (
                        1.0 if (exploration is not None and not exploration.explored_mask[rcz, rcx]) else 0.0
                    )
        chosen_dir = "left" if left_score >= right_score else "right"

    if chosen_dir == "left":
        lat_vec = left_vec
        lat_offsets = [1.2, 0.85, 1.6, 0.5, 0.0]
    elif chosen_dir == "right":
        lat_vec = right_vec
        lat_offsets = [1.2, 0.85, 1.6, 0.5, 0.0]
    else:
        lat_vec = (0.0, 0.0)
        lat_offsets = [0.0, 0.4, -0.4]

    depth_candidates = [depth_meters, max(1.1, depth_meters * 0.7), max(0.8, depth_meters * 0.5), depth_meters + 0.6]
    best_pt: tuple[float, float] | None = None
    best_score = -1e9

    for depth in depth_candidates:
        for lat in lat_offsets:
            px = portal.center[0] + inward[0] * depth + lat_vec[0] * lat
            pz = portal.center[1] + inward[1] * depth + lat_vec[1] * lat
            cx, cz = map_graph.world_to_cell(px, pz)
            if not map_graph.in_bounds(cx, cz) or blocked[cz, cx]:
                continue
            cand_room = map_graph.room_at(px, pz)
            if target_room_id is not None and cand_room is not None and cand_room != target_room_id:
                continue
            clr = int(clearance[cz, cx])
            sc = min(clr, 3) * 4.0 - abs(depth - depth_meters) * 2.5
            if lat > 0.5:
                sc += 6.0
            if sc > best_score:
                # Confirm reachable through the breached door
                probe_path = find_path(map_graph, from_pos, (px, pz), passable_door_ids={door_id}, smooth=False)
                if probe_path.reachable:
                    best_score = sc
                    best_pt = (round(px, 4), round(pz, 4))

    if best_pt is not None:
        return best_pt, chosen_dir

    # Fallback: target room centroid
    if target_room_id is not None and target_room_id in map_graph.rooms:
        centroid = map_graph.rooms[target_room_id].centroid
        probe_path = find_path(map_graph, from_pos, centroid, passable_door_ids={door_id}, smooth=False)
        if probe_path.reachable:
            return (round(centroid[0], 4), round(centroid[1], 4)), chosen_dir
    return None


# ----------------------------------------------------------------------
# Automatic Corner Pie-Slicing & Muzzle Orientation
# ----------------------------------------------------------------------


def _point_to_segment_dist(
    pt: tuple[float, float],
    a: tuple[float, float],
    b: tuple[float, float],
) -> tuple[float, float]:
    """Return (distance, projection_t_in_0_1) from pt to segment a->b."""
    abx = b[0] - a[0]
    abz = b[1] - a[1]
    ab2 = abx * abx + abz * abz
    if ab2 < 1e-9:
        return math.hypot(pt[0] - a[0], pt[1] - a[1]), 0.0
    t = max(0.0, min(1.0, ((pt[0] - a[0]) * abx + (pt[1] - a[1]) * abz) / ab2))
    proj_x = a[0] + abx * t
    proj_z = a[1] + abz * t
    return math.hypot(pt[0] - proj_x, pt[1] - proj_z), t


def _ray_flagged_by_teammate(
    origin: tuple[float, float],
    hit_pos: tuple[float, float],
    teammate_positions: Sequence[tuple[float, float]],
    safe_radius: float = 0.45,
) -> bool:
    for mate in teammate_positions:
        if math.hypot(mate[0] - origin[0], mate[1] - origin[1]) < 0.20:
            continue
        dist, t = _point_to_segment_dist(mate, origin, hit_pos)
        if 0.05 < t < 0.98 and dist < safe_radius:
            return True
    return False


def generate_pie_lookats(
    map_graph: MapGraph,
    path_points: Sequence[tuple[float, float]],
    *,
    exploration: ExplorationTracker | None = None,
    focus_portals: set[str] | None = None,
    exclude_portals: set[str] | None = None,
    teammate_positions: Sequence[tuple[float, float]] = (),
    ignore_door_ids: set[int] | None = None,
    min_spacing_meters: float = 0.90,
    min_angle_change_deg: float = 22.0,
    max_lookats: int = 8,
    num_rays: int = 24,
    ray_max_dist: float = 12.0,
) -> list[LookAtPoint]:
    """Generate concise, smooth CQB muzzle LookAt waypoints along a path via 2D DDA scanning.

    Prioritizes:
      1. Visibility-polygon depth discontinuities (corners / doorway edges being sliced).
      2. Forward-hemisphere portals (never stares backward at an already-crossed doorway).
      3. Unexplored floor cells / blind spots visible down each ray.
      4. Friendly-fire muzzle avoidance against `teammate_positions`.
    """
    if len(path_points) < 2:
        return []

    pts = [(float(p[0]), float(p[1])) for p in path_points]
    cum_dist = [0.0]
    for i in range(1, len(pts)):
        cum_dist.append(cum_dist[-1] + math.hypot(pts[i][0] - pts[i - 1][0], pts[i][1] - pts[i - 1][1]))
    total_len = cum_dist[-1]
    if total_len < 0.15:
        return []

    excluded = set(exclude_portals) if exclude_portals else set()

    # Identify key stations along the path: corners, portal proximity, regular ~0.9m intervals, and endpoint.
    focus_portal_objs = [
        p
        for pid, p in map_graph.portals.items()
        if pid not in excluded
        and (
            (focus_portals is None and p.kind in ("door", "archway"))
            or (focus_portals is not None and pid in focus_portals)
        )
    ]

    station_indices: list[tuple[int, bool]] = []  # (index, is_priority)
    last_sampled_s = -999.0
    for i, pt in enumerate(pts):
        s = cum_dist[i]
        is_end = i == len(pts) - 1
        is_corner = False
        if 0 < i < len(pts) - 1:
            v1 = _normalize_2d(pts[i][0] - pts[i - 1][0], pts[i][1] - pts[i - 1][1])
            v2 = _normalize_2d(pts[i + 1][0] - pts[i][0], pts[i + 1][1] - pts[i][1])
            if _angle_diff_deg(v1, v2) >= 25.0:
                is_corner = True
        near_portal = any(math.hypot(pt[0] - po.center[0], pt[1] - po.center[1]) <= 1.35 for po in focus_portal_objs)

        if is_end or is_corner or near_portal or (s - last_sampled_s >= 0.85 and i > 0):
            station_indices.append((i, is_end or is_corner or near_portal))
            last_sampled_s = s

    vis_grid = _build_vision_block_grid(map_graph, COL_VISION_BLOCK, ignore_door_ids=ignore_door_ids)
    ray_angles = [2.0 * math.pi * k / num_rays for k in range(num_rays)]
    ray_dirs = [(math.cos(a), math.sin(a)) for a in ray_angles]

    raw_lookats: list[tuple[LookAtPoint, bool]] = []

    for idx, is_priority in station_indices:
        pt = pts[idx]
        s = cum_dist[idx]
        # Compute local travel tangent
        if idx < len(pts) - 1:
            move_dir = _normalize_2d(pts[idx + 1][0] - pt[0], pts[idx + 1][1] - pt[1])
        else:
            move_dir = _normalize_2d(pt[0] - pts[idx - 1][0], pt[1] - pts[idx - 1][1])

        hits: list[RayHit] = [
            cast_ray_dda(
                map_graph,
                pt,
                d,
                max_dist=ray_max_dist,
                block_grid=vis_grid,
                record_cells=(exploration is not None),
            )
            for d in ray_dirs
        ]

        # Score each ray as a potential threat / pie sector.
        best_score = -1e9
        best_dir = move_dir
        best_reason = "forward_scan"
        best_friendly_warn = False

        for k in range(num_rays):
            hit = hits[k]
            d = ray_dirs[k]
            if hit.distance < 0.65:
                # Immediately facing a close wall -> low tactical value.
                continue

            forward_dot = d[0] * move_dir[0] + d[1] * move_dir[1]
            # Depth-discontinuity check (classic pie-slicing occlusion corner)
            prev_dist = hits[(k - 1) % num_rays].distance
            next_dist = hits[(k + 1) % num_rays].distance
            jump = max(hit.distance - prev_dist, hit.distance - next_dist)

            score = min(hit.distance, 8.0) * 0.6 + forward_dot * 3.0
            if forward_dot < -0.35:
                # Discourage turning completely backward along already-cleared approach path.
                score -= 4.5
            reason = "forward_scan"

            if jump >= 1.5 and hit.distance >= 2.2 and forward_dot > -0.25:
                score += min(jump, 6.0) * 1.4
                reason = "pie_corner"

            # Unexplored blind-spot reward along the ray
            if exploration is not None and hit.cells_traversed:
                unseen_cnt = 0
                for cx, cz in hit.cells_traversed:
                    if not exploration.explored_mask[cz, cx]:
                        unseen_cnt += 1
                if unseen_cnt > 0:
                    score += min(unseen_cnt, 14) * 1.05
                    if reason == "forward_scan" and unseen_cnt >= 3:
                        reason = "unexplored_sector"

            # Portal attention bonus: strictly forward/flank hemisphere so troopers NEVER stare back at passed doors!
            for po in focus_portal_objs:
                pdx = po.center[0] - pt[0]
                pdz = po.center[1] - pt[1]
                pdist = math.hypot(pdx, pdz)
                if 0.35 <= pdist <= 7.5:
                    pdir = (pdx / pdist, pdz / pdist)
                    portal_ahead = pdir[0] * move_dir[0] + pdir[1] * move_dir[1]
                    if portal_ahead <= 0.12:
                        continue
                    align = d[0] * pdir[0] + d[1] * pdir[1]
                    if align > 0.92 and hit.distance + 0.4 >= pdist:
                        bonus = 8.5 if (focus_portals is not None and po.portal_id in focus_portals) else 4.5
                        score += bonus * max(0.25, 1.0 - pdist / 8.5)
                        reason = f"cover_{po.portal_id}"

            # Friendly-fire muzzle check
            flagged = _ray_flagged_by_teammate(pt, hit.hit_pos, teammate_positions)
            if flagged:
                score -= 18.0

            if score > best_score:
                best_score = score
                best_dir = d
                best_reason = reason
                best_friendly_warn = flagged

        raw_lookats.append(
            (
                LookAtPoint(
                    world_pos=(round(pt[0], 4), round(pt[1], 4)),
                    path_progress=round(s, 3),
                    action_type="LOOK_AT_DIR",
                    direction=(round(best_dir[0], 4), round(best_dir[1], 4)),
                    reason=best_reason,
                    friendly_warning=best_friendly_warn,
                ),
                is_priority,
            )
        )

    # Prune redundant adjacent look-ats while preserving priority turns and endpoint.
    filtered: list[LookAtPoint] = []
    for lp, is_prio in raw_lookats:
        if not filtered:
            filtered.append(lp)
            continue
        prev = filtered[-1]
        ds = lp.path_progress - prev.path_progress
        ang = _angle_diff_deg(prev.direction, lp.direction)
        if ang < min_angle_change_deg and ds < min_spacing_meters * 1.8:
            # Keep endpoint look-at if it's the final station and noticeably further along.
            if is_prio and lp.path_progress >= total_len - 0.15 and ds >= 0.45:
                filtered.append(lp)
            continue
        if ds < min_spacing_meters and ang < min_angle_change_deg * 1.5 and not is_prio:
            continue
        filtered.append(lp)

    # Enforce hard max_lookats budget (always keeping first and last).
    if len(filtered) > max_lookats:
        keep_indices = {0, len(filtered) - 1}
        stride = (len(filtered) - 1) / max(1, max_lookats - 1)
        for k in range(1, max_lookats - 1):
            keep_indices.add(int(round(k * stride)))
        filtered = [filtered[i] for i in sorted(keep_indices)]

    return filtered
