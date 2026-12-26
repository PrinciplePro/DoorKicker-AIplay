"""2D top-down tactical map renderer using Pillow (debug_overlay.png).

Renders:
  - 0.25m Pathfinder grid, room segmentation tints & labels (R0, R1, ... + coverage %)
  - Wall_Client::m_outlines & cover cells
  - Portals: Doors (red=locked, yellow=closed, green=opened), Windows (blue), Archways (cyan)
  - Friendly m_fov polygons & accumulated exploration shading
  - Troopers, visible enemies (!hidden_in_fow), visible others, and last_known_ghosts
  - Planned polylines, engine readback paths, door stack positions, and LookAt arrows
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageFont

from .map_graph import COL_COVER, COL_MOVEMENT_BLOCK, COL_VISION_BLOCK, ExplorationTracker, MapGraph
from .orders import CompiledOrder

# Distinct muted RGB room fills (unexplored shaded darker, explored brighter)
_ROOM_PALETTE = (
    (74, 112, 139),
    (112, 130, 88),
    (138, 106, 78),
    (114, 92, 140),
    (78, 132, 126),
    (142, 92, 112),
    (128, 124, 78),
    (88, 102, 148),
    (96, 138, 104),
    (146, 118, 92),
)


class TacticalVisualizer:
    """Renders MapGraph, live/offline /state, exploration, and planned orders to PNG."""

    def __init__(self, scale_px_per_cell: int = 18, header_px: int = 40, footer_px: int = 34) -> None:
        self.scale = max(8, int(scale_px_per_cell))
        self.header_px = header_px
        self.footer_px = footer_px
        self._font = ImageFont.load_default()

    def _world_to_px(self, mg: MapGraph, x: float, z: float) -> tuple[float, float]:
        gx = x / mg.cell_size + mg.origin_offset[0]
        gz = z / mg.cell_size + mg.origin_offset[1]
        return gx * self.scale, self.header_px + gz * self.scale

    def render(
        self,
        map_graph: MapGraph,
        *,
        state: dict[str, Any] | None = None,
        exploration: ExplorationTracker | None = None,
        compiled_orders: Sequence[CompiledOrder] = (),
        extra_paths: Sequence[tuple[str, Sequence[tuple[float, float]], tuple[int, int, int]]] = (),
        title: str | None = None,
        out_path: str | Path | None = None,
    ) -> Image.Image:
        mg = map_graph
        map_w_px = mg.width * self.scale
        map_h_px = mg.height * self.scale
        total_w = max(map_w_px, 640)
        total_h = self.header_px + map_h_px + self.footer_px

        img = Image.new("RGBA", (total_w, total_h), (18, 20, 26, 255))
        draw = ImageDraw.Draw(img)

        # 1. Draw cell grid: room fills, exploration brightening, cover, and walls
        explored = exploration.explored_mask if exploration is not None else None
        for cz in range(mg.height):
            y0 = self.header_px + cz * self.scale
            y1 = y0 + self.scale
            for cx in range(mg.width):
                x0 = cx * self.scale
                x1 = x0 + self.scale
                flags = int(mg.cells[cz, cx])
                r_idx = int(mg.room_grid[cz, cx])

                if flags & COL_VISION_BLOCK:
                    color = (42, 46, 54, 255)
                elif flags & COL_MOVEMENT_BLOCK:
                    if flags & COL_COVER:
                        color = (96, 78, 52, 255)
                    else:
                        color = (56, 60, 70, 255)
                elif r_idx >= 0:
                    base = _ROOM_PALETTE[r_idx % len(_ROOM_PALETTE)]
                    if explored is not None and bool(explored[cz, cx]):
                        color = (min(255, int(base[0] * 1.35)), min(255, int(base[1] * 1.35)), min(255, int(base[2] * 1.35)), 255)
                    elif explored is not None:
                        color = (int(base[0] * 0.58), int(base[1] * 0.58), int(base[2] * 0.58), 255)
                    else:
                        color = (base[0], base[1], base[2], 255)
                else:
                    color = (34, 38, 46, 255)

                draw.rectangle((x0, y0, x1 - 1, y1 - 1), fill=color)

                if (flags & COL_COVER) and not (flags & COL_VISION_BLOCK):
                    draw.rectangle((x0 + 2, y0 + 2, x1 - 3, y1 - 3), outline=(215, 175, 95, 220), width=1)

        # 2. Subtle 1m metric grid lines (every 4 cells)
        cells_per_m = max(1, int(round(1.0 / mg.cell_size)))
        for cx in range(0, mg.width + 1, cells_per_m):
            gx = cx * self.scale
            draw.line((gx, self.header_px, gx, self.header_px + map_h_px), fill=(255, 255, 255, 26), width=1)
        for cz in range(0, mg.height + 1, cells_per_m):
            gy = self.header_px + cz * self.scale
            draw.line((0, gy, map_w_px, gy), fill=(255, 255, 255, 26), width=1)

        # 3. Semi-transparent live friendly m_fov vision cones (alpha overlay)
        if state:
            fov_layer = Image.new("RGBA", (total_w, total_h), (0, 0, 0, 0))
            fov_draw = ImageDraw.Draw(fov_layer)
            for tr in state.get("troopers", []):
                raw_fov = tr.get("fov_polygon")
                if raw_fov and len(raw_fov) >= 3:
                    poly_px = [self._world_to_px(mg, float(p[0]), float(p[1])) for p in raw_fov]
                    fov_draw.polygon(poly_px, fill=(80, 235, 165, 52), outline=(120, 255, 190, 140))
            img = Image.alpha_composite(img, fov_layer)
            draw = ImageDraw.Draw(img)

        # 3b. Client-visible smoke clouds (!hidden_in_fow)
        if state:
            smokes = [s for s in state.get("active_smokes", []) if not s.get("hidden_in_fow", False)]
            if smokes:
                smoke_layer = Image.new("RGBA", (total_w, total_h), (0, 0, 0, 0))
                smoke_draw = ImageDraw.Draw(smoke_layer)
                smoke_labels: list[tuple[float, float, str]] = []
                for sm in smokes:
                    pos = sm.get("pos") or [0.0, 0.0, 0.0]
                    sx, sy = self._world_to_px(mg, float(pos[0]), float(pos[2]) if len(pos) >= 3 else float(pos[1]))
                    rad_m = max(0.25, float(sm.get("radius_m", 2.0)))
                    rad_px = (rad_m / mg.cell_size) * self.scale
                    bbox = (sx - rad_px, sy - rad_px, sx + rad_px, sy + rad_px)
                    is_active = str(sm.get("status", "active")).lower() == "active"
                    if is_active:
                        smoke_draw.ellipse(bbox, fill=(185, 192, 200, 125), outline=(225, 232, 240, 215), width=2)
                        rem_s = max(0.0, float(sm.get("est_remaining_ms", 0)) / 1000.0)
                        smoke_labels.append((sx, sy, f"SMK {rem_s:.1f}s"))
                    else:
                        smoke_draw.ellipse(bbox, fill=(185, 192, 200, 48), outline=(210, 218, 226, 175), width=1)
                        smoke_labels.append((sx, sy, "SMK(fly)"))
                img = Image.alpha_composite(img, smoke_layer)
                draw = ImageDraw.Draw(img)
                for lx, ly, ltxt in smoke_labels:
                    self._draw_label_badge(draw, lx - 22, ly - 7, ltxt, text_color=(230, 236, 244, 255))

        # 4. Crisp Wall_Client::m_outlines
        for poly in mg.wall_outlines:
            if len(poly) < 2:
                continue
            pts_px = [self._world_to_px(mg, x, z) for x, z in poly]
            if len(pts_px) >= 3:
                draw.polygon(pts_px, outline=(225, 230, 240, 230))
            else:
                draw.line(pts_px, fill=(225, 230, 240, 230), width=2)

        # 5. Portals (Doors: red=locked, yellow=closed, green=opened; Windows: cyan/blue; Archways: dashed)
        for portal in mg.portals.values():
            p0 = self._world_to_px(
                mg,
                portal.center[0] - portal.tangent[0] * (portal.width * 0.5),
                portal.center[1] - portal.tangent[1] * (portal.width * 0.5),
            )
            p1 = self._world_to_px(
                mg,
                portal.center[0] + portal.tangent[0] * (portal.width * 0.5),
                portal.center[1] + portal.tangent[1] * (portal.width * 0.5),
            )
            pc = self._world_to_px(mg, portal.center[0], portal.center[1])

            if portal.kind == "door":
                if portal.opened or portal.destroyed:
                    col = (60, 225, 110, 255)
                elif portal.locked:
                    col = (240, 68, 68, 255)
                else:
                    col = (245, 210, 55, 255)
                draw.line((p0, p1), fill=col, width=max(4, self.scale // 3))
                self._draw_label_badge(draw, pc[0] + 4, pc[1] - 12, portal.portal_id, text_color=col)
            elif portal.kind == "window":
                col = (95, 195, 255, 240)
                draw.line((p0, p1), fill=col, width=max(3, self.scale // 5))
            else:
                col = (120, 245, 245, 220)
                draw.line((p0, p1), fill=col, width=2)
                self._draw_label_badge(draw, pc[0] + 2, pc[1] - 10, portal.portal_id, text_color=col)

        # 6. Room labels (R0, R1, ... + optional coverage %)
        for rid, room in mg.rooms.items():
            rx, ry = self._world_to_px(mg, room.centroid[0], room.centroid[1])
            label = rid
            if exploration is not None:
                st_r = exploration.room_status(rid, max_blind_spots=0)
                label = f"{rid} ({int(round(st_r['coverage'] * 100))}%)"
            self._draw_label_badge(draw, rx - 18, ry - 7, label, text_color=(245, 248, 255, 255))

        # 7. Existing engine path_points on troopers from /state (subtle dashed/gray-cyan)
        if state:
            for tr in state.get("troopers", []):
                pts = tr.get("path_points", [])
                if len(pts) >= 2:
                    pxs = [self._world_to_px(mg, float(p[0]), float(p[1])) for p in pts]
                    draw.line(pxs, fill=(140, 220, 255, 180), width=2)

        # 8. Extra custom debug paths
        for _label, pts, rgb in extra_paths:
            if len(pts) >= 2:
                pxs = [self._world_to_px(mg, float(p[0]), float(p[1])) for p in pts]
                draw.line(pxs, fill=(rgb[0], rgb[1], rgb[2], 235), width=3)

        # 9. Compiled orders (paths, stack markers, LookAt arrows, Go-Code markers)
        order_colors = [(55, 220, 255), (255, 155, 55), (210, 120, 255), (120, 255, 130)]
        for idx, order in enumerate(compiled_orders):
            rgb = order_colors[idx % len(order_colors)]
            col = (rgb[0], rgb[1], rgb[2], 245)
            if len(order.polyline) >= 2:
                pxs = [self._world_to_px(mg, p[0], p[1]) for p in order.polyline]
                draw.line(pxs, fill=col, width=3)
                for px, py in pxs:
                    draw.ellipse((px - 2.5, py - 2.5, px + 2.5, py + 2.5), fill=col)

            # Stack marker (diamond) if present in metadata
            stack_pos = order.metadata.get("stack_pos")
            if stack_pos and len(stack_pos) == 2:
                sx, sy = self._world_to_px(mg, float(stack_pos[0]), float(stack_pos[1]))
                r = 6
                draw.polygon([(sx, sy - r), (sx + r, sy), (sx, sy + r), (sx - r, sy)], fill=(255, 220, 70, 240), outline=(20, 20, 20, 255))

            for act in order.planned_actions:
                ax, ay = self._world_to_px(mg, act.desired_pos[0], act.desired_pos[1])
                if act.action_type in ("LOOK_AT_DIR", "LOOK_AT_DIR_LOCKED") and act.direction is not None:
                    self._draw_arrow(draw, (ax, ay), act.direction, length_px=self.scale * 1.45, color=(255, 195, 45, 250))
                elif act.action_type == "LOOK_AT_POINT" and act.direction is not None:
                    tx, ty = self._world_to_px(mg, act.direction[0], act.direction[1])
                    vx, vy = tx - ax, ty - ay
                    vlen = math.hypot(vx, vy)
                    if vlen > 1e-3:
                        self._draw_arrow(draw, (ax, ay), (vx / vlen, vy / vlen), length_px=min(vlen, self.scale * 2.0), color=(255, 195, 45, 250))
                elif act.action_type == "WAIT_FOR_GOCODE":
                    draw.rectangle((ax - 5, ay - 5, ax + 5, ay + 5), fill=(255, 80, 180, 240), outline=(255, 255, 255, 255))
                    self._draw_label_badge(draw, ax + 6, ay - 8, f"GO:{act.gocode}", text_color=(255, 140, 210, 255))
                elif act.action_type == "THROW_GRENADE" and act.v1 is not None:
                    tx, ty = self._world_to_px(mg, act.v1[0], act.v1[1])
                    draw.line((ax, ay, tx, ty), fill=(255, 110, 40, 220), width=2)
                    draw.ellipse((tx - 6, ty - 6, tx + 6, ty + 6), outline=(255, 110, 40, 255), width=2)

        # 10. Entities from /state (strictly fair Client-side only)
        if state:
            # Last-known ghosts (hollow orange circles)
            for gh in state.get("last_known_ghosts", []):
                pos = gh["pos"]
                gx, gy = self._world_to_px(mg, float(pos[0]), float(pos[2]))
                draw.ellipse((gx - 7, gy - 7, gx + 7, gy + 7), outline=(255, 140, 50, 220), width=2)
                draw.text((gx - 3, gy - 6), "?", fill=(255, 160, 70, 240), font=self._font)

            # Visible others (hostages/civilians)
            for oth in state.get("visible_others", []):
                if oth.get("hidden_in_fow"):
                    continue
                pos = oth["pos"]
                ox, oy = self._world_to_px(mg, float(pos[0]), float(pos[2]))
                draw.ellipse((ox - 6, oy - 6, ox + 6, oy + 6), fill=(175, 125, 255, 240), outline=(255, 255, 255, 255), width=1)

            # Visible enemies (!hidden_in_fow)
            for en in state.get("visible_enemies", []):
                if en.get("hidden_in_fow"):
                    continue
                pos = en["pos"]
                ex, ey = self._world_to_px(mg, float(pos[0]), float(pos[2]))
                col = (240, 55, 55, 255) if en.get("alive", True) else (120, 45, 45, 200)
                draw.ellipse((ex - 7, ey - 7, ex + 7, ey + 7), fill=col, outline=(255, 225, 225, 255), width=2)
                aim = en.get("aim_dir")
                if aim and len(aim) >= 3 and en.get("alive", True):
                    self._draw_arrow(draw, (ex, ey), (float(aim[0]), float(aim[2])), length_px=self.scale * 1.1, color=(255, 110, 110, 240))
                self._draw_label_badge(draw, ex + 8, ey - 8, f"E{en['id']}", text_color=(255, 120, 120, 255))

            # Friendly troopers
            for tr in state.get("troopers", []):
                pos = tr["pos"]
                tx, ty = self._world_to_px(mg, float(pos[0]), float(pos[2]))
                draw.ellipse((tx - 8, ty - 8, tx + 8, ty + 8), fill=(45, 145, 255, 255), outline=(255, 255, 255, 255), width=2)
                aim = tr.get("aim_dir") or tr.get("forward")
                if aim and len(aim) >= 3:
                    self._draw_arrow(draw, (tx, ty), (float(aim[0]), float(aim[2])), length_px=self.scale * 1.35, color=(150, 230, 255, 255))
                name = tr.get("name") or f"T{tr['id']}"
                self._draw_label_badge(draw, tx + 9, ty - 9, f"{tr['id']}:{name}", text_color=(165, 225, 255, 255))

        # 11. Header & Footer HUD
        draw.rectangle((0, 0, total_w, self.header_px), fill=(14, 16, 22, 255))
        mission = state.get("mission", {}) if state else {}
        hdr_title = title or f"DK2 Tactical Map | {mg.map_xml or 'synthetic'} | Rooms={len(mg.rooms)} Doors={len(mg.doors())}"
        if mission:
            hdr_title += f" | t={mission.get('game_time_ms', 0)}ms paused={mission.get('is_paused')}"
        draw.text((10, 13), hdr_title, fill=(235, 242, 255, 255), font=self._font)

        fy = self.header_px + map_h_px
        draw.rectangle((0, fy, total_w, total_h), fill=(14, 16, 22, 255))
        legend = "Legend: [Blue]=Trooper  [Red]=Visible Enemy  [Gray]=Smoke  [Door: Red=Locked Yellow=Closed Green=Open]  [Diamond]=Stack  [Yellow Arrow]=LookAt"
        draw.text((10, fy + 10), legend, fill=(195, 205, 220, 255), font=self._font)

        rgb_img = img.convert("RGB")
        if out_path is not None:
            out = Path(out_path)
            out.parent.mkdir(parents=True, exist_ok=True)
            rgb_img.save(out)
        return rgb_img

    def _draw_label_badge(
        self,
        draw: ImageDraw.ImageDraw,
        x: float,
        y: float,
        text: str,
        *,
        text_color: tuple[int, int, int, int] = (255, 255, 255, 255),
    ) -> None:
        bbox = draw.textbbox((x, y), text, font=self._font)
        draw.rectangle((bbox[0] - 2, bbox[1] - 1, bbox[2] + 2, bbox[3] + 1), fill=(12, 14, 18, 195))
        draw.text((x, y), text, fill=text_color, font=self._font)

    @staticmethod
    def _draw_arrow(
        draw: ImageDraw.ImageDraw,
        origin: tuple[float, float],
        direction: tuple[float, float],
        *,
        length_px: float,
        color: tuple[int, int, int, int],
    ) -> None:
        dx, dz = float(direction[0]), float(direction[1])
        norm = math.hypot(dx, dz)
        if norm < 1e-6:
            return
        ux, uz = dx / norm, dz / norm
        ox, oy = origin
        ex, ey = ox + ux * length_px, oy + uz * length_px
        draw.line((ox, oy, ex, ey), fill=color, width=2)
        head = 5.5
        px, pz = -uz, ux
        p1 = (ex - ux * head + px * (head * 0.55), ey - uz * head + pz * (head * 0.55))
        p2 = (ex - ux * head - px * (head * 0.55), ey - uz * head - pz * (head * 0.55))
        draw.polygon([(ex, ey), p1, p2], fill=color)
