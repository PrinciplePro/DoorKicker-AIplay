"""World grid parser, Room-Portal topology graph, and fair FOW exploration tracker.

Coordinate system (verified from Door Kickers 2 v1.16.00 Pathfinder):
  - World XZ ground plane in meters, origin (0, 0) at map center.
  - 0.25m cell size (4.0 cells/meter), row-major cells[cz * width + cx].
  - cx = floor(x / 0.25 + width // 2), cz = floor(z / 0.25 + height // 2).
  - cell_center(cx, cz) = ((cx + 0.5 - ox) * 0.25, (cz + 0.5 - oz) * 0.25).

Fairness redline:
  - Only consumes fair Client-side /geometry and /state payloads.
  - ExplorationTracker strictly accumulates friendly alive troopers' m_fov polygons.
"""

from __future__ import annotations

import math
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Literal

import numpy as np

# Static Pathfinder eCollisionFlags (verified against CONTEXT_MAP.md)
COL_WORLD = 0x1
COL_SOLID = 0x2
COL_MOVEMENT_BLOCK = 0x4
COL_VISION_BLOCK = 0x8
COL_COVER = 0x10
COL_INACCESSIBLE = 0x800
COL_BLOCK_WALK = COL_MOVEMENT_BLOCK | COL_INACCESSIBLE

_NON_PORTAL_DOOR_KEYWORDS = (
    "imobile",
    "immobile",
    "sedan",
    "pickup",
    "hatchback",
    "van",
    "truck",
    "car_",
    "vehicle",
)


@dataclass
class Portal:
    """A door, window, or open archway connecting up to two rooms."""

    portal_id: str
    kind: Literal["door", "window", "archway"]
    center: tuple[float, float]
    normal: tuple[float, float]
    tangent: tuple[float, float]
    width: float
    aabb_min: tuple[float, float]
    aabb_max: tuple[float, float]
    entity_id: int | None = None
    template_name: str = ""
    room_a: str | None = None  # Side along +normal
    room_b: str | None = None  # Side along -normal
    opened: bool = False
    locked: bool = False
    destroyed: bool = False
    health: float = 100.0
    hidden_in_fow: bool = False

    def other_room(self, room_id: str | None) -> str | None:
        if room_id is None:
            return None
        if room_id == self.room_a:
            return self.room_b
        if room_id == self.room_b:
            return self.room_a
        return None

    def side_sign_for_point(self, point_xz: tuple[float, float]) -> float:
        """Return +1.0 if point lies on +normal (room_a) side, -1.0 for -normal (room_b) side."""
        dx = point_xz[0] - self.center[0]
        dz = point_xz[1] - self.center[1]
        dot = dx * self.normal[0] + dz * self.normal[1]
        return 1.0 if dot >= 0.0 else -1.0

    def to_summary(self) -> dict[str, Any]:
        return {
            "portal_id": self.portal_id,
            "entity_id": self.entity_id,
            "kind": self.kind,
            "template_name": self.template_name,
            "center": [round(self.center[0], 3), round(self.center[1], 3)],
            "normal": [round(self.normal[0], 3), round(self.normal[1], 3)],
            "width": round(self.width, 3),
            "room_a": self.room_a,
            "room_b": self.room_b,
            "opened": self.opened,
            "locked": self.locked,
            "destroyed": self.destroyed,
        }


@dataclass
class Room:
    """A segmented tactical room or corridor region."""

    room_id: str
    index: int
    cell_count: int
    area_m2: float
    centroid: tuple[float, float]
    bbox_world: tuple[float, float, float, float]  # (min_x, min_z, max_x, max_z)
    portal_ids: list[str] = field(default_factory=list)
    touches_map_border: bool = False

    def to_summary(self) -> dict[str, Any]:
        return {
            "room_id": self.room_id,
            "area_m2": round(self.area_m2, 2),
            "cell_count": self.cell_count,
            "centroid": [round(self.centroid[0], 3), round(self.centroid[1], 3)],
            "portals": list(self.portal_ids),
            "touches_map_border": self.touches_map_border,
        }


@dataclass
class _DoorFrameAnchor:
    """Preserves closed doorway frame coordinates after the physical door leaf swings open."""

    center: tuple[float, float]
    normal: tuple[float, float]
    tangent: tuple[float, float]
    width: float
    aabb_min: tuple[float, float]
    aabb_max: tuple[float, float]


def _is_building_door(door: dict[str, Any]) -> bool:
    tpl = str(door.get("template_name", "")).lower()
    return not any(kw in tpl for kw in _NON_PORTAL_DOOR_KEYWORDS)


def _extract_portal_frame(entity: dict[str, Any]) -> _DoorFrameAnchor:
    pos = entity.get("pos", [0.0, 0.0, 0.0])
    aabb_min = entity.get("aabb_min", pos)
    aabb_max = entity.get("aabb_max", pos)
    min_x, min_z = float(aabb_min[0]), float(aabb_min[2])
    max_x, max_z = float(aabb_max[0]), float(aabb_max[2])
    span_x = max(0.0, max_x - min_x)
    span_z = max(0.0, max_z - min_z)

    center_x = 0.5 * (min_x + max_x) if (span_x > 1e-4 or span_z > 1e-4) else float(pos[0])
    center_z = 0.5 * (min_z + max_z) if (span_x > 1e-4 or span_z > 1e-4) else float(pos[2])

    fwd = entity.get("forward")
    fx, fz = (float(fwd[0]), float(fwd[2])) if (fwd and len(fwd) >= 3) else (0.0, 0.0)
    flen = math.hypot(fx, fz)

    # Prefer the thin axis of the AABB when aspect ratio is clearly elongated (closed door/window).
    if abs(span_x - span_z) > 0.15:
        if span_x >= span_z:
            nx, nz = 0.0, 1.0
            width = span_x
        else:
            nx, nz = 1.0, 0.0
            width = span_z
        if flen > 1e-4 and (nx * fx + nz * fz) < 0.0:
            nx, nz = -nx, -nz
    elif flen > 1e-4:
        nx, nz = fx / flen, fz / flen
        width = max(span_x, span_z, 1.0)
    else:
        nx, nz = 0.0, 1.0
        width = max(span_x, span_z, 1.0)

    tx, tz = -nz, nx
    return _DoorFrameAnchor(
        center=(center_x, center_z),
        normal=(nx, nz),
        tangent=(tx, tz),
        width=max(width, 0.5),
        aabb_min=(min_x, min_z),
        aabb_max=(max_x, max_z),
    )


def _connected_components_4(mask: np.ndarray) -> tuple[np.ndarray, list[int]]:
    """Fast 4-connected component labeling on a 2D boolean mask.

    Returns (labels, sizes) where labels is int32 (-1 for False cells, 0..K-1 for components)
    and sizes[k] is the cell count of component k.
    """
    h, w = mask.shape
    labels = np.full((h, w), -1, dtype=np.int32)
    sizes: list[int] = []
    label_id = 0
    # Use Python deque over numpy bool array; 64x36..256x256 grids take <5ms.
    m = mask.tolist()
    lbl = labels.tolist()
    for z in range(h):
        row_m = m[z]
        row_l = lbl[z]
        for x in range(w):
            if row_m[x] and row_l[x] == -1:
                q: deque[tuple[int, int]] = deque([(x, z)])
                lbl[z][x] = label_id
                cnt = 0
                while q:
                    cx, cz = q.popleft()
                    cnt += 1
                    if cx > 0 and m[cz][cx - 1] and lbl[cz][cx - 1] == -1:
                        lbl[cz][cx - 1] = label_id
                        q.append((cx - 1, cz))
                    if cx + 1 < w and m[cz][cx + 1] and lbl[cz][cx + 1] == -1:
                        lbl[cz][cx + 1] = label_id
                        q.append((cx + 1, cz))
                    if cz > 0 and m[cz - 1][cx] and lbl[cz - 1][cx] == -1:
                        lbl[cz - 1][cx] = label_id
                        q.append((cx, cz - 1))
                    if cz + 1 < h and m[cz + 1][cx] and lbl[cz + 1][cx] == -1:
                        lbl[cz + 1][cx] = label_id
                        q.append((cx, cz + 1))
                sizes.append(cnt)
                label_id += 1
    labels = np.asarray(lbl, dtype=np.int32)
    return labels, sizes


class MapGraph:
    """Room-Portal tactical topology built from /geometry (and optional /state)."""

    def __init__(
        self,
        geometry: dict[str, Any],
        state: dict[str, Any] | None = None,
        *,
        min_room_cells: int = 6,
        chokepoint_max_cells: int = 6,
        min_split_area_cells: int = 24,
    ) -> None:
        self.min_room_cells = min_room_cells
        self.chokepoint_max_cells = chokepoint_max_cells
        self.min_split_area_cells = min_split_area_cells

        self.map_xml: str = ""
        self.map_name: str = ""
        self.width_meters: float = 0.0
        self.height_meters: float = 0.0

        self.width: int = 0
        self.height: int = 0
        self.cell_size: float = 0.25
        self.origin_offset: tuple[int, int] = (0, 0)

        self.cells: np.ndarray = np.zeros((0, 0), dtype=np.uint32)
        self.wall_outlines: list[list[tuple[float, float]]] = []
        self.room_grid: np.ndarray = np.full((0, 0), -1, dtype=np.int32)

        self.rooms: dict[str, Room] = {}
        self.room_id_by_index: dict[int, str] = {}
        self.portals: dict[str, Portal] = {}
        self._door_frames: dict[int, _DoorFrameAnchor] = {}
        self._raw_doors: list[dict[str, Any]] = []
        self._raw_windows: list[dict[str, Any]] = []

        self.refresh(geometry, state)

    # ------------------------------------------------------------------
    # Coordinate conversions
    # ------------------------------------------------------------------

    def world_to_cell(self, x: float, z: float) -> tuple[int, int]:
        ox, oz = self.origin_offset
        cx = int(math.floor(x / self.cell_size + ox))
        cz = int(math.floor(z / self.cell_size + oz))
        return cx, cz

    def cell_to_world(self, cx: int, cz: int) -> tuple[float, float]:
        ox, oz = self.origin_offset
        x = (cx + 0.5 - ox) * self.cell_size
        z = (cz + 0.5 - oz) * self.cell_size
        return x, z

    def in_bounds(self, cx: int, cz: int) -> bool:
        return 0 <= cx < self.width and 0 <= cz < self.height

    def flags_at_cell(self, cx: int, cz: int) -> int:
        if not self.in_bounds(cx, cz):
            return COL_MOVEMENT_BLOCK | COL_VISION_BLOCK | COL_INACCESSIBLE
        return int(self.cells[cz, cx])

    def flags_at_world(self, x: float, z: float) -> int:
        return self.flags_at_cell(*self.world_to_cell(x, z))

    def is_walkable_cell(self, cx: int, cz: int) -> bool:
        return self.in_bounds(cx, cz) and (int(self.cells[cz, cx]) & COL_BLOCK_WALK) == 0

    def is_walkable_world(self, x: float, z: float) -> bool:
        return self.is_walkable_cell(*self.world_to_cell(x, z))

    def walkable_mask(self) -> np.ndarray:
        return (self.cells & COL_BLOCK_WALK) == 0

    def vision_block_mask(self) -> np.ndarray:
        return (self.cells & COL_VISION_BLOCK) != 0

    def cover_mask(self) -> np.ndarray:
        return (self.cells & COL_COVER) != 0

    # ------------------------------------------------------------------
    # Build / Refresh (supports dynamic door breach / wall destruction)
    # ------------------------------------------------------------------

    def refresh(self, geometry: dict[str, Any], state: dict[str, Any] | None = None) -> None:
        map_meta = geometry.get("map", {})
        self.map_xml = str(map_meta.get("map_xml", ""))
        self.map_name = str(map_meta.get("map_name", ""))
        self.width_meters = float(map_meta.get("width_meters", 0.0))
        self.height_meters = float(map_meta.get("height_meters", 0.0))

        pf = geometry.get("pathfinder", {})
        if not pf.get("valid", False):
            raise ValueError("Geometry payload does not contain a valid pathfinder grid.")

        self.width = int(pf["width"])
        self.height = int(pf["height"])
        self.cell_size = float(pf.get("cell_size_meters", 0.25))
        offs = pf.get("origin_offset_cells", [self.width // 2, self.height // 2])
        self.origin_offset = (int(offs[0]), int(offs[1]))

        raw_cells = pf.get("cells", [])
        if len(raw_cells) != self.width * self.height:
            raise ValueError(
                f"Pathfinder cell count mismatch: got {len(raw_cells)}, expected {self.width * self.height}"
            )
        self.cells = np.asarray(raw_cells, dtype=np.uint32).reshape((self.height, self.width))

        # Parse Wall_Client::m_outlines (stored in local XZ coordinates relative to wall entity pos)
        self.wall_outlines = []
        for w_ent in geometry.get("walls", []):
            wpos = w_ent.get("pos") or [0.0, 0.0, 0.0]
            wx = float(wpos[0]) if len(wpos) >= 1 else 0.0
            wz = float(wpos[2]) if len(wpos) >= 3 else (float(wpos[1]) if len(wpos) == 2 else 0.0)
            for poly in w_ent.get("outlines", []):
                if len(poly) >= 2:
                    self.wall_outlines.append([(float(p[0]) + wx, float(p[1]) + wz) for p in poly])

        self._raw_doors = list(geometry.get("doors", []))
        self._raw_windows = list(geometry.get("windows", []))

        # Merge live /state door telemetry when available (health, opened, locked, hidden_in_fow).
        state_doors_by_id: dict[int, dict[str, Any]] = {}
        if state:
            for sd in state.get("doors", []):
                state_doors_by_id[int(sd["id"])] = sd

        # Update persistent closed doorway frame anchors so opening a door never shifts its portal.
        door_portals: list[Portal] = []
        seen_door_ids: set[int] = set()
        for d in self._raw_doors:
            if not _is_building_door(d):
                continue
            did = int(d["id"])
            seen_door_ids.add(did)
            sd = state_doors_by_id.get(did)
            opened = bool(sd["opened"]) if sd is not None else bool(d.get("opened", False))
            locked = bool(sd["locked"]) if sd is not None else bool(d.get("locked", False))
            health = float(sd.get("health", 100.0)) if sd is not None else 100.0
            hidden_fow = bool(sd.get("hidden_in_fow", False)) if sd is not None else False
            destroyed = health <= 0.0

            if did not in self._door_frames or not opened:
                self._door_frames[did] = _extract_portal_frame(d)
            frame = self._door_frames[did]

            door_portals.append(
                Portal(
                    portal_id=f"D{did}",
                    kind="door",
                    center=frame.center,
                    normal=frame.normal,
                    tangent=frame.tangent,
                    width=frame.width,
                    aabb_min=frame.aabb_min,
                    aabb_max=frame.aabb_max,
                    entity_id=did,
                    template_name=str(d.get("template_name", "")),
                    opened=opened or destroyed,
                    locked=locked and not (opened or destroyed),
                    destroyed=destroyed,
                    health=health,
                    hidden_in_fow=hidden_fow,
                )
            )

        # Preserve any previously known door that was completely blown up and removed from typeList.
        for prev_did, frame in self._door_frames.items():
            if prev_did in seen_door_ids:
                continue
            door_portals.append(
                Portal(
                    portal_id=f"D{prev_did}",
                    kind="door",
                    center=frame.center,
                    normal=frame.normal,
                    tangent=frame.tangent,
                    width=frame.width,
                    aabb_min=frame.aabb_min,
                    aabb_max=frame.aabb_max,
                    entity_id=prev_did,
                    template_name="destroyed_door",
                    opened=True,
                    locked=False,
                    destroyed=True,
                    health=0.0,
                )
            )

        window_portals: list[Portal] = []
        for w in self._raw_windows:
            wid = int(w["id"])
            frame = _extract_portal_frame(w)
            window_portals.append(
                Portal(
                    portal_id=f"W{wid}",
                    kind="window",
                    center=frame.center,
                    normal=frame.normal,
                    tangent=frame.tangent,
                    width=frame.width,
                    aabb_min=frame.aabb_min,
                    aabb_max=frame.aabb_max,
                    entity_id=wid,
                    template_name=str(w.get("template_name", "")),
                )
            )

        self._segment_rooms_and_build_graph(door_portals, window_portals)

    def door_cells_mask(
        self,
        portal: Portal,
        *,
        normal_half_thickness: float = 0.36,
        tangent_inset: float = 0.0,
    ) -> np.ndarray:
        """Return boolean mask of grid cells overlapping a portal's doorway frame."""
        mask = np.zeros((self.height, self.width), dtype=bool)
        half_w = max(0.12, portal.width * 0.5 - tangent_inset)
        cx0, cz0 = self.world_to_cell(portal.center[0], portal.center[1])
        rad = int(math.ceil((half_w + normal_half_thickness + self.cell_size) / self.cell_size))
        z_lo = max(0, cz0 - rad)
        z_hi = min(self.height - 1, cz0 + rad)
        x_lo = max(0, cx0 - rad)
        x_hi = min(self.width - 1, cx0 + rad)
        if z_lo > z_hi or x_lo > x_hi:
            return mask

        xs = (np.arange(x_lo, x_hi + 1, dtype=np.float32) + 0.5 - self.origin_offset[0]) * self.cell_size
        zs = (np.arange(z_lo, z_hi + 1, dtype=np.float32) + 0.5 - self.origin_offset[1]) * self.cell_size
        gx, gz = np.meshgrid(xs, zs)
        dx = gx - portal.center[0]
        dz = gz - portal.center[1]
        proj_n = np.abs(dx * portal.normal[0] + dz * portal.normal[1])
        proj_t = np.abs(dx * portal.tangent[0] + dz * portal.tangent[1])
        mask[z_lo : z_hi + 1, x_lo : x_hi + 1] = (proj_n <= normal_half_thickness) & (proj_t <= half_w)
        return mask

    def _segment_rooms_and_build_graph(
        self,
        door_portals: list[Portal],
        window_portals: list[Portal],
    ) -> None:
        walkable = self.walkable_mask()
        seg_mask = walkable.copy()

        # 1. Seal all building doors across their frame so rooms stay split even when doors open.
        for dp in door_portals:
            seal = self.door_cells_mask(dp, normal_half_thickness=0.34, tangent_inset=-0.06)
            seg_mask &= ~seal

        # 2. Initial 4-connected component labeling.
        labels, sizes = _connected_components_4(seg_mask)

        # 3. Conservative chokepoint splitting (open doorways / archways / blown walls only).
        vision_block = self.vision_block_mask()
        archway_portals: list[Portal] = []
        labels, sizes = self._split_chokepoints(labels, sizes, vision_block, archway_portals)

        # 4. Drop tiny unreachable noise fragments (< min_room_cells) or merge into touching room.
        valid_ids = [idx for idx, sz in enumerate(sizes) if sz >= self.min_room_cells]
        if not valid_ids:
            valid_ids = [idx for idx, sz in enumerate(sizes) if sz > 0]

        # Compute centroids and sort deterministically (top-to-bottom, left-to-right).
        room_meta: list[tuple[int, int, float, float, tuple[float, float, float, float], bool]] = []
        for idx in valid_ids:
            zs, xs = np.where(labels == idx)
            cnt = int(len(xs))
            if cnt == 0:
                continue
            wx = (xs.astype(np.float64) + 0.5 - self.origin_offset[0]) * self.cell_size
            wz = (zs.astype(np.float64) + 0.5 - self.origin_offset[1]) * self.cell_size
            cx_mean = float(wx.mean())
            cz_mean = float(wz.mean())
            bbox = (float(wx.min()), float(wz.min()), float(wx.max()), float(wz.max()))
            touches_border = bool(
                (xs.min() == 0)
                or (xs.max() == self.width - 1)
                or (zs.min() == 0)
                or (zs.max() == self.height - 1)
            )
            room_meta.append((idx, cnt, cx_mean, cz_mean, bbox, touches_border))

        room_meta.sort(key=lambda item: (int(math.floor(item[3] / 1.5)), int(math.floor(item[2] / 1.5)), -item[1]))

        new_room_grid = np.full((self.height, self.width), -1, dtype=np.int32)
        self.rooms = {}
        self.room_id_by_index = {}

        for new_idx, (old_idx, cnt, cx_mean, cz_mean, bbox, touches_border) in enumerate(room_meta):
            rid = f"R{new_idx}"
            new_room_grid[labels == old_idx] = new_idx
            # Pick a guaranteed interior walkable centroid if geometric mean lands on a wall/island.
            if self._room_idx_at_world_raw(new_room_grid, cx_mean, cz_mean) != new_idx:
                zs, xs = np.where(new_room_grid == new_idx)
                wx = (xs.astype(np.float64) + 0.5 - self.origin_offset[0]) * self.cell_size
                wz = (zs.astype(np.float64) + 0.5 - self.origin_offset[1]) * self.cell_size
                best_k = int(np.argmin((wx - cx_mean) ** 2 + (wz - cz_mean) ** 2))
                cx_mean, cz_mean = float(wx[best_k]), float(wz[best_k])

            self.rooms[rid] = Room(
                room_id=rid,
                index=new_idx,
                cell_count=cnt,
                area_m2=cnt * (self.cell_size * self.cell_size),
                centroid=(cx_mean, cz_mean),
                bbox_world=bbox,
                touches_map_border=touches_border,
            )
            self.room_id_by_index[new_idx] = rid

        self.room_grid = new_room_grid

        # 5. Bind all portals (doors, windows, archways) to their two sides.
        self.portals = {}
        for portal in (*door_portals, *window_portals, *archway_portals):
            ra, rb = self._resolve_portal_rooms(portal)
            portal.room_a = ra
            portal.room_b = rb
            self.portals[portal.portal_id] = portal
            if ra is not None and ra in self.rooms and portal.portal_id not in self.rooms[ra].portal_ids:
                self.rooms[ra].portal_ids.append(portal.portal_id)
            if rb is not None and rb in self.rooms and rb != ra and portal.portal_id not in self.rooms[rb].portal_ids:
                self.rooms[rb].portal_ids.append(portal.portal_id)

    def _split_chokepoints(
        self,
        labels: np.ndarray,
        sizes: list[int],
        vision_block: np.ndarray,
        out_archways: list[Portal],
    ) -> tuple[np.ndarray, list[int]]:
        """Conservatively split open doorless archways between rooms bounded by vision-blocking walls."""
        h, w = labels.shape
        max_len = self.chokepoint_max_cells
        min_area = self.min_split_area_cells
        arch_counter = 0

        # Cap iterations to guarantee bounded runtime even on huge maps.
        for _ in range(24):
            candidates: list[tuple[int, int, str, int, int, int]] = []
            # Tuple: (run_len, -widening, orientation 'H'|'V', fixed_coord, start, end_exclusive)

            for rid, sz in enumerate(sizes):
                if sz < min_area * 2:
                    continue
                comp = labels == rid

                # Horizontal runs (East-West gap between left/right wall jambs -> splits North vs South)
                for z in range(2, h - 2):
                    row = comp[z]
                    x = 1
                    while x < w - 1:
                        if not row[x]:
                            x += 1
                            continue
                        x0 = x
                        while x < w - 1 and row[x]:
                            x += 1
                        x1 = x
                        run_len = x1 - x0
                        if 2 <= run_len <= max_len and vision_block[z, x0 - 1] and vision_block[z, x1]:
                            # Verify widening on at least one normal side (prevents cutting uniform corridors).
                            north_w = self._contiguous_width_h(comp, z - 2, (x0 + x1) // 2)
                            south_w = self._contiguous_width_h(comp, z + 2, (x0 + x1) // 2)
                            widening = max(north_w, south_w) - run_len
                            if widening >= 3 and north_w >= 2 and south_w >= 2:
                                candidates.append((run_len, -widening, "H", z, x0, x1))

                # Vertical runs (North-South gap between top/bottom wall jambs -> splits West vs East)
                for x in range(2, w - 2):
                    col = comp[:, x]
                    z = 1
                    while z < h - 1:
                        if not col[z]:
                            z += 1
                            continue
                        z0 = z
                        while z < h - 1 and col[z]:
                            z += 1
                        z1 = z
                        run_len = z1 - z0
                        if 2 <= run_len <= max_len and vision_block[z0 - 1, x] and vision_block[z1, x]:
                            west_w = self._contiguous_width_v(comp, x - 2, (z0 + z1) // 2)
                            east_w = self._contiguous_width_v(comp, x + 2, (z0 + z1) // 2)
                            widening = max(west_w, east_w) - run_len
                            if widening >= 3 and west_w >= 2 and east_w >= 2:
                                candidates.append((run_len, -widening, "V", x, z0, z1))

            if not candidates:
                break

            # Prefer narrowest chokepoint with largest room widening.
            candidates.sort()
            split_done = False
            for run_len, _neg_wide, orient, fixed, s0, s1 in candidates:
                rid = int(labels[fixed, s0]) if orient == "H" else int(labels[s0, fixed])
                if rid < 0:
                    continue
                comp = (labels == rid).copy()
                if orient == "H":
                    comp[fixed, s0:s1] = False
                else:
                    comp[s0:s1, fixed] = False

                sub_labels, sub_sizes = _connected_components_4(comp)
                big_subs = [i for i, s in enumerate(sub_sizes) if s >= min_area]
                if len(big_subs) < 2:
                    continue

                # Also verify each major side has meaningful 2D extent (not a 1-cell sliver).
                valid_extent = True
                for si in big_subs[:2]:
                    szs, sxs = np.where(sub_labels == si)
                    if (int(sxs.max() - sxs.min()) + 1) < 3 or (int(szs.max() - szs.min()) + 1) < 3:
                        valid_extent = False
                        break
                if not valid_extent:
                    continue

                # Commit the split: keep largest sub-component on rid, assign others new IDs.
                ordered_subs = sorted(range(len(sub_sizes)), key=lambda i: -sub_sizes[i])
                labels[labels == rid] = -1
                main_sub = ordered_subs[0]
                labels[sub_labels == main_sub] = rid
                sizes[rid] = sub_sizes[main_sub]
                for sub_i in ordered_subs[1:]:
                    if sub_sizes[sub_i] < self.min_room_cells:
                        continue
                    new_id = len(sizes)
                    labels[sub_labels == sub_i] = new_id
                    sizes.append(sub_sizes[sub_i])

                # Record open archway portal.
                if orient == "H":
                    w0 = self.cell_to_world(s0, fixed)
                    w1 = self.cell_to_world(s1 - 1, fixed)
                    center = (0.5 * (w0[0] + w1[0]), w0[1])
                    width_m = run_len * self.cell_size
                    aabb_min = (w0[0] - 0.5 * self.cell_size, w0[1] - 0.5 * self.cell_size)
                    aabb_max = (w1[0] + 0.5 * self.cell_size, w1[1] + 0.5 * self.cell_size)
                    normal, tangent = (0.0, 1.0), (1.0, 0.0)
                else:
                    w0 = self.cell_to_world(fixed, s0)
                    w1 = self.cell_to_world(fixed, s1 - 1)
                    center = (w0[0], 0.5 * (w0[1] + w1[1]))
                    width_m = run_len * self.cell_size
                    aabb_min = (w0[0] - 0.5 * self.cell_size, w0[1] - 0.5 * self.cell_size)
                    aabb_max = (w1[0] + 0.5 * self.cell_size, w1[1] + 0.5 * self.cell_size)
                    normal, tangent = (1.0, 0.0), (0.0, 1.0)

                out_archways.append(
                    Portal(
                        portal_id=f"A{arch_counter}",
                        kind="archway",
                        center=center,
                        normal=normal,
                        tangent=tangent,
                        width=width_m,
                        aabb_min=aabb_min,
                        aabb_max=aabb_max,
                        opened=True,
                        locked=False,
                    )
                )
                arch_counter += 1
                split_done = True
                break

            if not split_done:
                break

        return labels, sizes

    @staticmethod
    def _contiguous_width_h(comp: np.ndarray, z: int, x_mid: int) -> int:
        if not comp[z, x_mid]:
            return 0
        w = comp.shape[1]
        l = x_mid
        while l > 0 and comp[z, l - 1]:
            l -= 1
        r = x_mid
        while r + 1 < w and comp[z, r + 1]:
            r += 1
        return r - l + 1

    @staticmethod
    def _contiguous_width_v(comp: np.ndarray, x: int, z_mid: int) -> int:
        if not comp[z_mid, x]:
            return 0
        h = comp.shape[0]
        t = z_mid
        while t > 0 and comp[t - 1, x]:
            t -= 1
        b = z_mid
        while b + 1 < h and comp[b + 1, x]:
            b += 1
        return b - t + 1

    def _room_idx_at_world_raw(self, room_grid: np.ndarray, x: float, z: float) -> int:
        cx, cz = self.world_to_cell(x, z)
        if not self.in_bounds(cx, cz):
            return -1
        return int(room_grid[cz, cx])

    def _resolve_portal_rooms(self, portal: Portal) -> tuple[str | None, str | None]:
        def probe(sign: float) -> str | None:
            for dn in (0.35, 0.55, 0.75, 1.0, 1.25):
                for dt in (0.0, 0.20, -0.20):
                    px = portal.center[0] + portal.normal[0] * (sign * dn) + portal.tangent[0] * dt
                    pz = portal.center[1] + portal.normal[1] * (sign * dn) + portal.tangent[1] * dt
                    idx = self._room_idx_at_world_raw(self.room_grid, px, pz)
                    if idx >= 0:
                        return self.room_id_by_index.get(idx)
            return None

        return probe(1.0), probe(-1.0)

    # ------------------------------------------------------------------
    # Topology queries
    # ------------------------------------------------------------------

    def room_at(self, x: float, z: float, *, max_snap_cells: int = 3) -> str | None:
        cx, cz = self.world_to_cell(x, z)
        if self.in_bounds(cx, cz):
            idx = int(self.room_grid[cz, cx])
            if idx >= 0:
                return self.room_id_by_index.get(idx)
        # Snap from doorway threshold / wall-adjacent spot to nearest room cell.
        best_idx = -1
        best_d2 = 1e9
        for r in range(1, max_snap_cells + 1):
            for dz in range(-r, r + 1):
                for dx in range(-r, r + 1):
                    nx, nz = cx + dx, cz + dz
                    if not self.in_bounds(nx, nz):
                        continue
                    idx = int(self.room_grid[nz, nx])
                    if idx >= 0:
                        d2 = dx * dx + dz * dz
                        if d2 < best_d2:
                            best_d2 = d2
                            best_idx = idx
            if best_idx >= 0:
                return self.room_id_by_index.get(best_idx)
        return None

    def door_by_entity_id(self, entity_id: int) -> Portal | None:
        return self.portals.get(f"D{int(entity_id)}")

    def portal_by_id(self, portal_id: str | int) -> Portal | None:
        if isinstance(portal_id, int):
            return self.portals.get(f"D{portal_id}") or self.portals.get(f"W{portal_id}")
        key = str(portal_id).strip().upper()
        if key in self.portals:
            return self.portals[key]
        if key.isdigit():
            return self.portals.get(f"D{key}") or self.portals.get(f"W{key}")
        return None

    def doors(self) -> list[Portal]:
        return [p for p in self.portals.values() if p.kind == "door"]

    def windows(self) -> list[Portal]:
        return [p for p in self.portals.values() if p.kind == "window"]

    def neighbors(
        self,
        room_id: str,
        *,
        include_windows: bool = False,
        include_locked: bool = True,
    ) -> list[tuple[str, Portal]]:
        room = self.rooms.get(room_id)
        if room is None:
            return []
        result: list[tuple[str, Portal]] = []
        for pid in room.portal_ids:
            portal = self.portals.get(pid)
            if portal is None:
                continue
            if portal.kind == "window" and not include_windows:
                continue
            if portal.locked and not include_locked:
                continue
            other = portal.other_room(room_id)
            if other is not None:
                result.append((other, portal))
        return result

    def shortest_room_path(
        self,
        start_room: str,
        goal_room: str,
        *,
        include_windows: bool = False,
        include_locked: bool = True,
    ) -> list[tuple[str, Portal]] | None:
        """BFS shortest sequence of (next_room_id, portal_crossed) from start_room to goal_room."""
        if start_room == goal_room:
            return []
        if start_room not in self.rooms or goal_room not in self.rooms:
            return None
        q: deque[tuple[str, list[tuple[str, Portal]]]] = deque([(start_room, [])])
        visited = {start_room}
        while q:
            cur, path = q.popleft()
            for nxt, portal in self.neighbors(cur, include_windows=include_windows, include_locked=include_locked):
                if nxt in visited:
                    continue
                new_path = path + [(nxt, portal)]
                if nxt == goal_room:
                    return new_path
                visited.add(nxt)
                q.append((nxt, new_path))
        return None

    def summary_dict(self) -> dict[str, Any]:
        return {
            "map_xml": self.map_xml,
            "grid_size": [self.width, self.height],
            "cell_size_meters": self.cell_size,
            "room_count": len(self.rooms),
            "portal_count": len(self.portals),
            "rooms": {rid: r.to_summary() for rid, r in self.rooms.items()},
            "portals": {pid: p.to_summary() for pid, p in self.portals.items()},
        }


# ----------------------------------------------------------------------
# Fair Exploration Tracker (accumulates friendly m_fov polygons ONLY)
# ----------------------------------------------------------------------


def _rasterize_polygon_mask(
    poly_xz: list[tuple[float, float]],
    map_graph: MapGraph,
) -> np.ndarray:
    """Rasterize a 2D world-space polygon onto the MapGraph grid using vectorized ray-casting."""
    mask = np.zeros((map_graph.height, map_graph.width), dtype=bool)
    n = len(poly_xz)
    if n < 3:
        return mask

    pts = np.asarray(poly_xz, dtype=np.float64)
    min_x, min_z = float(pts[:, 0].min()), float(pts[:, 1].min())
    max_x, max_z = float(pts[:, 0].max()), float(pts[:, 1].max())

    cx0, cz0 = map_graph.world_to_cell(min_x, min_z)
    cx1, cz1 = map_graph.world_to_cell(max_x, max_z)
    x_lo = max(0, cx0 - 1)
    x_hi = min(map_graph.width - 1, cx1 + 1)
    z_lo = max(0, cz0 - 1)
    z_hi = min(map_graph.height - 1, cz1 + 1)
    if x_lo > x_hi or z_lo > z_hi:
        return mask

    xs = (np.arange(x_lo, x_hi + 1, dtype=np.float64) + 0.5 - map_graph.origin_offset[0]) * map_graph.cell_size
    zs = (np.arange(z_lo, z_hi + 1, dtype=np.float64) + 0.5 - map_graph.origin_offset[1]) * map_graph.cell_size
    gx, gz = np.meshgrid(xs, zs)

    inside = np.zeros(gx.shape, dtype=bool)
    x1 = pts[:, 0]
    z1 = pts[:, 1]
    x2 = np.roll(x1, -1)
    z2 = np.roll(z1, -1)

    for i in range(n):
        za, zb = z1[i], z2[i]
        xa, xb = x1[i], x2[i]
        cond = (za > gz) != (zb > gz)
        denom = (zb - za) if abs(zb - za) > 1e-12 else 1e-12
        x_int = xa + (gz - za) * (xb - xa) / denom
        inside ^= cond & (gx < x_int)

    mask[z_lo : z_hi + 1, x_lo : x_hi + 1] = inside
    return mask


class ExplorationTracker:
    """Tracks fair team visual exploration strictly from friendly troopers' m_fov polygons."""

    def __init__(self, map_graph: MapGraph) -> None:
        self.map_graph = map_graph
        self.explored_mask: np.ndarray = np.zeros((map_graph.height, map_graph.width), dtype=bool)
        self.update_count: int = 0

    def reset(self, map_graph: MapGraph | None = None) -> None:
        if map_graph is not None:
            self.map_graph = map_graph
        self.explored_mask = np.zeros((self.map_graph.height, self.map_graph.width), dtype=bool)
        self.update_count = 0

    def update(self, state: dict[str, Any]) -> dict[str, Any]:
        """Accumulate live friendly m_fov polygons from GET /state?include_fov=1."""
        mg = self.map_graph
        if self.explored_mask.shape != (mg.height, mg.width):
            self.reset(mg)

        not_vision_block = ~mg.vision_block_mask()
        newly_seen = 0
        troopers_with_fov = 0

        for tr in state.get("troopers", []):
            if float(tr.get("health", 0.0)) <= 0.0:
                continue
            # Mark trooper's own standing cell (always seen by the trooper).
            pos = tr.get("pos")
            if pos and len(pos) >= 3:
                tcx, tcz = mg.world_to_cell(float(pos[0]), float(pos[2]))
                if mg.in_bounds(tcx, tcz) and not_vision_block[tcz, tcx]:
                    if not self.explored_mask[tcz, tcx]:
                        self.explored_mask[tcz, tcx] = True
                        newly_seen += 1

            raw_fov = tr.get("fov_polygon")
            if not raw_fov or len(raw_fov) < 3:
                continue
            troopers_with_fov += 1
            poly = [(float(p[0]), float(p[1])) for p in raw_fov]
            fov_mask = _rasterize_polygon_mask(poly, mg) & not_vision_block
            delta = fov_mask & ~self.explored_mask
            newly_seen += int(delta.sum())
            self.explored_mask |= fov_mask

        self.update_count += 1
        return {
            "update_count": self.update_count,
            "troopers_with_fov": troopers_with_fov,
            "newly_seen_cells": newly_seen,
            "total_seen_cells": int(self.explored_mask.sum()),
        }

    def room_status(self, room_id: str, *, max_blind_spots: int = 4) -> dict[str, Any]:
        mg = self.map_graph
        room = mg.rooms.get(room_id)
        if room is None:
            raise KeyError(f"Unknown room_id: {room_id}")
        rmask = mg.room_grid == room.index
        total = int(rmask.sum())
        seen = int((rmask & self.explored_mask).sum())
        coverage = (seen / total) if total > 0 else 0.0
        if coverage < 0.05:
            status = "unexplored"
        elif coverage >= 0.85:
            status = "cleared_visual"
        else:
            status = "partial"

        blind_spots = self.blind_spots_in_room(room_id, max_points=max_blind_spots)
        return {
            "room_id": room_id,
            "status": status,
            "coverage": round(coverage, 3),
            "seen_cells": seen,
            "total_cells": total,
            "blind_spots": [[round(p[0], 3), round(p[1], 3)] for p in blind_spots],
        }

    def blind_spots_in_room(self, room_id: str, *, max_points: int = 4) -> list[tuple[float, float]]:
        """Return representative world (x, z) coordinates of unseen regions inside a room."""
        mg = self.map_graph
        room = mg.rooms.get(room_id)
        if room is None:
            return []
        unseen = (mg.room_grid == room.index) & ~self.explored_mask
        if not np.any(unseen):
            return []

        labels, sizes = _connected_components_4(unseen)
        # Rank unseen pockets largest-first.
        ordered = sorted(range(len(sizes)), key=lambda i: -sizes[i])
        points: list[tuple[float, float]] = []
        for comp_id in ordered:
            if sizes[comp_id] <= 0:
                continue
            zs, xs = np.where(labels == comp_id)
            wx = (xs.astype(np.float64) + 0.5 - mg.origin_offset[0]) * mg.cell_size
            wz = (zs.astype(np.float64) + 0.5 - mg.origin_offset[1]) * mg.cell_size
            mx, mz = float(wx.mean()), float(wz.mean())
            # Pick actual unseen cell closest to pocket centroid.
            best_k = int(np.argmin((wx - mx) ** 2 + (wz - mz) ** 2))
            points.append((float(wx[best_k]), float(wz[best_k])))
            if len(points) >= max_points:
                break
        return points

    def all_room_status(self) -> dict[str, dict[str, Any]]:
        return {rid: self.room_status(rid) for rid in self.map_graph.rooms}
