"""Stateful tactical session manager for the Door Kickers 2 Lean MCP bridge.

Owns all business logic cleanly separated from MCP transport wiring:
  - Fair Client-side state synchronization (enforces !hidden_in_fow whitelist).
  - Deploy-phase detection, map-switch / mission-restart auto-reset.
  - Incremental battlefield delta computation between observations/executions.
  - Cold-data inspection for troopers, rooms, and doors.
  - Atomic full-batch pre-check & sequential commit for 1..N troopers in plan().
  - Frame-0 false-pause-proof execution polling & disconnect protection in execute().
  - Resolution-capped (<= 1024px) Pillow tactical map rendering & PNG encoding.

Stdout hygiene: this module NEVER writes to stdout; all logs use Python logging (stderr).
"""

from __future__ import annotations

import io
import logging
import math
import time
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

import httpx
import numpy as np
from PIL import Image

from tactics.bridge import BridgeClient, BridgeError
from tactics.geometry import MAX_ENGINE_INTERACT_DIST, compute_door_stack, polyline_length
from tactics.map_graph import COL_COVER, ExplorationTracker, MapGraph, Portal
from tactics.orders import (
    CompiledOrder,
    TacticalCompiler,
    _DOOR_BREACH_ACTIONS_FOR_LOCKED,
    _find_matching_inventory_slot,
    _find_playable_trooper,
)
from tactics.visualizer import TacticalVisualizer

logger = logging.getLogger("mcp_bridge.session")

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_BRIDGE_URL = "http://127.0.0.1:18765"
DEFAULT_MAP_OUTPUT_PATH = PROJECT_ROOT / "reports" / "latest_tactical_map.png"

DEFAULT_PAUSE_ON: tuple[str, ...] = (
    "new_enemy",
    "trooper_injured",
    "trooper_path_done",
    "mission_ended",
)

_PAUSE_EVENT_ALIASES: dict[str, str] = {
    "new_enemy": "new_enemy",
    "new_visible_enemy": "new_enemy",
    "trooper_injured": "trooper_injured",
    "trooper_killed": "trooper_injured",
    "trooper_path_done": "trooper_path_done",
    "mission_ended": "mission_ended",
}

_UNINTERRUPTIBLE_COMMANDS: set[str] = {
    "EQUIP_ITEM",
    "HOLSTER_ITEM",
    "THROW_GRENADE",
    "PLANT_EXPLOSIVES",
    "BREACH_DOOR",
    "OPEN_DOOR",
    "CLOSE_DOOR",
    "FIREARM_RELOAD",
    "HAMMER_HIT",
    "SHOTGUN_DOOR",
    "TEC_TORCH",
    "BOLT_CUTTER",
    "TIMEBOMB_DEFUSE",
}

_GOCODE_ALIASES: dict[str, str] = {
    "A": "A",
    "ALPHA": "A",
    "1": "A",
    "B": "B",
    "BRAVO": "B",
    "2": "B",
    "C": "C",
    "CHARLIE": "C",
    "3": "C",
    "D": "D",
    "DELTA": "D",
    "4": "D",
}

_UTILITY_ITEM_TYPES = {
    "GRENADE",
    "EXPLOSIVE_CHARGE",
    "CROWBAR",
    "DYNAMIC_HAMMER",
    "BOLT_CUTTER",
    "TEC_TORCH",
    "LOCKPICK",
    "LOCKPICK_MACHINE",
    "SPY_CAMERA",
    "BREACHING_KIT",
}

_CONSUMABLE_ITEM_TYPES = {"GRENADE", "EXPLOSIVE_CHARGE"}

_VALID_ROE_KEYS = {"silent", "always_wait", "trooper_id", "toggle_silent", "allow_shoot"}

_ORDER_ALLOWED_KEYS: dict[str, set[str]] = {
    "move_and_scan": {
        "trooper_id",
        "action",
        "order",
        "type",
        "target",
        "look_dir",
        "look_at_pos",
        "look_at_door_id",
        "auto_pie",
        "crouch",
        "silent",
        "gocode",
        "gocode_at",
        "passable_door_ids",
    },
    "stack_on_door": {
        "trooper_id",
        "action",
        "order",
        "type",
        "door_id",
        "side",
        "door_action",
        "breach_action",
        "inventory_slot",
        "gocode",
        "crouch",
        "auto_pie",
        "standoff_normal",
    },
    "breach_and_enter": {
        "trooper_id",
        "action",
        "order",
        "type",
        "door_id",
        "entry_direction",
        "breach_action",
        "door_action",
        "inventory_slot",
        "stack_side",
        "stack_standoff_normal",
        "gocode",
        "depth_meters",
        "target_pos",
        "crouch",
    },
    "hold_angle": {
        "trooper_id",
        "action",
        "order",
        "type",
        "target_pos",
        "door_id",
        "room_id",
        "stand_pos",
        "crouch",
        "silent",
        "gocode",
        "lock_direction",
    },
    "throw_utility": {
        "trooper_id",
        "action",
        "order",
        "type",
        "target_pos",
        "utility_kind",
        "inventory_slot",
        "throw_from_pos",
        "gocode",
        "ignore_door_ids",
        "max_throw_range_m",
    },
    "clear_path": {
        "trooper_id",
        "action",
        "order",
        "type",
    },
}


@dataclass
class ObservationResult:
    """Structured observation payload plus optional rendered PNG bytes."""

    payload: dict[str, Any]
    image_png_bytes: bytes | None = None
    image_size: tuple[int, int] | None = None


@dataclass
class _DiffSnapshot:
    """Compact previous-turn snapshot used to compute incremental deltas."""

    game_time_ms: int
    visible_enemy_alive: dict[int, bool] = field(default_factory=dict)
    trooper_health: dict[int, float] = field(default_factory=dict)
    trooper_names: dict[int, str] = field(default_factory=dict)
    trooper_idle: dict[int, bool] = field(default_factory=dict)
    door_states: dict[str, str] = field(default_factory=dict)
    room_status: dict[str, str] = field(default_factory=dict)


@dataclass
class _ValidatedOrder:
    index: int
    trooper_id: int
    action_name: str
    compiled: CompiledOrder | None = None  # None when action_name == "clear_path"


def _round2(val: float) -> float:
    return round(float(val), 2)


def _round_pos_xz(pos: Sequence[float]) -> list[float]:
    if len(pos) >= 3:
        return [_round2(pos[0]), _round2(pos[2])]
    if len(pos) == 2:
        return [_round2(pos[0]), _round2(pos[1])]
    return [0.0, 0.0]


def _door_state_label(portal: Portal) -> str:
    if portal.destroyed:
        return "destroyed"
    if portal.opened:
        return "open"
    if portal.locked:
        return "locked"
    return "closed"


def _parse_int_id(raw: Any, *, prefix: str = "") -> int | None:
    if isinstance(raw, bool):
        return None
    if isinstance(raw, int):
        return raw
    if isinstance(raw, str):
        s = raw.strip().upper()
        if prefix and s.startswith(prefix.upper()):
            s = s[len(prefix) :]
        if s.isdigit():
            return int(s)
    return None


def _parse_door_id(raw: Any) -> int | None:
    return _parse_int_id(raw, prefix="D")


def _parse_gocode(raw: Any) -> tuple[str | None, str | None]:
    if raw is None:
        return None, None
    s = str(raw).strip().upper()
    if s.startswith("GOCODE_"):
        s = s[7:]
    norm = _GOCODE_ALIASES.get(s)
    if norm is None:
        return None, f"Invalid gocode '{raw}'. Expected one of 'A', 'B', 'C', 'D'."
    return norm, None


def _parse_point_2d(raw: Any, field_name: str) -> tuple[tuple[float, float] | None, str | None]:
    if not isinstance(raw, (list, tuple)) or len(raw) != 2:
        return None, f"Parameter '{field_name}' must be a 2-element [x, z] list."
    try:
        x = float(raw[0])
        z = float(raw[1])
    except (TypeError, ValueError):
        return None, f"Parameter '{field_name}' must contain numeric [x, z] coordinates."
    if not (math.isfinite(x) and math.isfinite(z)):
        return None, f"Parameter '{field_name}' contains non-finite coordinates."
    return (x, z), None


def _parse_door_id_set(raw: Any, field_name: str) -> tuple[set[int] | None, str | None]:
    if raw is None:
        return None, None
    if not isinstance(raw, (list, tuple, set)):
        return None, f"Parameter '{field_name}' must be a list of door IDs (e.g. [212] or ['D212'])."
    out: set[int] = set()
    for item in raw:
        did = _parse_door_id(item)
        if did is None:
            return None, f"Invalid door ID '{item}' in '{field_name}'."
        out.add(did)
    return out, None


def _trooper_pending_gocodes(tr: dict[str, Any]) -> list[str]:
    codes: list[str] = []
    for act in tr.get("action_waypoints", []):
        if act.get("triggered") or act.get("disabled") or act.get("invalid"):
            continue
        gc = str(act.get("gocode_name", "NONE")).upper()
        if gc in ("A", "B", "C", "D") and gc not in codes:
            codes.append(gc)
    return codes


def _trooper_is_idle(tr: dict[str, Any]) -> bool:
    if not bool(tr.get("path_idle", True)):
        return False
    if int(tr.get("current_command", 42)) < 42:
        return False
    for act in tr.get("action_waypoints", []):
        if act.get("triggered") or act.get("disabled") or act.get("invalid"):
            continue
        tname = str(act.get("type_name", "")).upper()
        if tname not in ("LOOK_AT_DIR", "LOOK_AT_DIR_LOCKED", "LOOK_AT_POINT"):
            return False
    return True


def _trooper_stance(tr: dict[str, Any]) -> str:
    if tr.get("crouched"):
        return "crouched"
    if tr.get("sprinting"):
        return "sprinting"
    return "standing"


def _trooper_primary_ammo(tr: dict[str, Any]) -> dict[str, Any] | None:
    for item in tr.get("inventory", []):
        if int(item.get("slot", -1)) == 1 or str(item.get("slot_name", "")).upper() == "PRIMARY_WEAPON":
            return {
                "weapon": str(item.get("item_name", "")),
                "qty": int(item.get("quantity", 0)),
            }
    return None


def _trooper_secondary_ammo(tr: dict[str, Any]) -> dict[str, Any] | None:
    for item in tr.get("inventory", []):
        if int(item.get("slot", -1)) == 5 or str(item.get("slot_name", "")).upper() == "SECONDARY_WEAPON":
            return {
                "weapon": str(item.get("item_name", "")),
                "qty": int(item.get("quantity", 0)),
            }
    return None


def _trooper_utility_brief(tr: dict[str, Any]) -> list[str]:
    brief: list[str] = []
    for item in tr.get("inventory", []):
        itype = str(item.get("item_type_name", "")).upper()
        slot = int(item.get("slot", 0))
        name = str(item.get("item_name", ""))
        qty = int(item.get("quantity", 0))
        if itype in _CONSUMABLE_ITEM_TYPES:
            if qty > 0:
                brief.append(f"{name} x{qty}")
        elif itype in _UTILITY_ITEM_TYPES:
            brief.append(name)
        elif itype == "FIREARM" and slot >= 12:
            brief.append(f"{name} ({qty})" if qty > 0 else name)
    return brief


def _is_enemy_visible_fair(en: dict[str, Any]) -> bool:
    """Belt-and-suspenders fairness gate: never surface any fog-hidden non-friendly unit."""
    return not bool(en.get("hidden_in_fow", False))


class TacticalSession:
    """Manages Door Kickers 2 tactical state, topology, exploration, and 4-tool operations."""

    def __init__(
        self,
        *,
        bridge: BridgeClient | None = None,
        bridge_url: str = DEFAULT_BRIDGE_URL,
        map_output_path: str | Path = DEFAULT_MAP_OUTPUT_PATH,
        max_map_edge_px: int = 1024,
        poll_interval_sec: float = 0.08,
        resume_grace_sec: float = 2.0,
        wall_timeout_buffer_sec: float = 5.0,
    ) -> None:
        self._owns_bridge = bridge is None
        self.bridge: BridgeClient = bridge if bridge is not None else BridgeClient(base_url=bridge_url)
        self.map_output_path = Path(map_output_path)
        self.max_map_edge_px = max(320, int(max_map_edge_px))
        self.poll_interval_sec = max(0.001, float(poll_interval_sec))
        self.resume_grace_sec = max(0.05, float(resume_grace_sec))
        self.wall_timeout_buffer_sec = max(0.2, float(wall_timeout_buffer_sec))

        self.map_graph: MapGraph | None = None
        self.geometry_raw: dict[str, Any] | None = None
        self.exploration: ExplorationTracker | None = None
        self.map_xml: str | None = None
        self.last_game_time_ms: int | None = None
        self.last_state: dict[str, Any] | None = None
        self._last_diff_snap: _DiffSnapshot | None = None
        self._last_door_sig: dict[int, tuple[bool, bool, bool]] = {}
        self._last_compiled_orders: list[CompiledOrder] = []

    def close(self) -> None:
        if self._owns_bridge:
            self.bridge.close()

    # ------------------------------------------------------------------
    # Bridge error wrapping & session synchronization
    # ------------------------------------------------------------------

    def _error_payload(
        self,
        error_code: str,
        message: str,
        *,
        suggestion: str | None = None,
        extra: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "ok": False,
            "error_code": error_code,
            "error": message,
        }
        if suggestion:
            payload["suggestion"] = suggestion
        if extra:
            payload.update(extra)
        return payload

    def _handle_bridge_exception(self, exc: Exception) -> dict[str, Any]:
        if isinstance(exc, BridgeError):
            if exc.status_code == 409:
                health_info: dict[str, Any] | None = None
                try:
                    health_info = self.bridge.health()
                except Exception:
                    health_info = None
                state_name = (health_info or {}).get("m_state_name", "UNKNOWN")
                game_state_name = (health_info or {}).get("m_game_state_name", "UNKNOWN")
                return self._error_payload(
                    exc.error_code or "not_in_mission",
                    f"Game is not in an active mission ({state_name} / {game_state_name}).",
                    suggestion="Load a single-player mission in Door Kickers 2 and click Start/Deploy before calling observe().",
                    extra={"status": "not_in_mission", "m_state_name": state_name, "m_game_state_name": game_state_name},
                )
            return self._error_payload(
                exc.error_code or "bridge_error",
                str(exc),
                suggestion="Check Door Kickers 2 is running with dk2_ai_bridge loaded and responsive on 127.0.0.1:18765.",
                extra={"status": "bridge_error", "http_status": exc.status_code},
            )
        if isinstance(exc, (httpx.HTTPError, OSError)):
            return self._error_payload(
                "bridge_unreachable",
                f"Could not connect to dk2_ai_bridge at {self.bridge.base_url}: {exc}",
                suggestion="Ensure Door Kickers 2 is running (unsandboxed with dk2ml enabled) and dk2_ai_bridge is listening on 127.0.0.1:18765.",
                extra={"status": "bridge_unreachable"},
            )
        logger.exception("Unexpected error in TacticalSession")
        return self._error_payload(
            "internal_error",
            f"Unexpected error: {exc}",
            extra={"status": "internal_error"},
        )

    @staticmethod
    def _extract_door_sig(state: dict[str, Any]) -> dict[int, tuple[bool, bool, bool]]:
        sig: dict[int, tuple[bool, bool, bool]] = {}
        for d in state.get("doors", []):
            did = int(d["id"])
            opened = bool(d.get("opened", False))
            locked = bool(d.get("locked", False))
            destroyed = float(d.get("health", 100.0)) <= 0.0
            sig[did] = (opened, locked, destroyed)
        return sig

    def _sync_live_state(
        self,
        *,
        include_fov: bool = True,
        force_refresh_geometry: bool = False,
    ) -> tuple[dict[str, Any] | None, str | None, dict[str, Any] | None]:
        """Fetch /state, handle Deploy/reset/door updates, and return (state, reset_reason, early_payload).

        If early_payload is not None, the caller should return it immediately (e.g. deploying or error).
        """
        try:
            state = self.bridge.get_state(include_fov=include_fov)
        except Exception as exc:
            return None, None, self._handle_bridge_exception(exc)

        mission = state.get("mission") or {}
        if bool(mission.get("is_deploying", False)):
            deploy_payload = {
                "ok": True,
                "status": "deploying",
                "mission": {
                    "map_xml": mission.get("map_xml", ""),
                    "map_name": mission.get("map_name", ""),
                    "scenario": mission.get("scenario_type_name", ""),
                    "num_deployable_troops": int(mission.get("num_deployable_troops", 0)),
                    "is_deploying": True,
                    "is_paused": bool(mission.get("is_paused", True)),
                },
                "message": (
                    "Mission is currently in the Deploy phase (is_deploying=true). "
                    "Please click Start / Deploy in Door Kickers 2 to enter the tactical planning phase, "
                    "then call observe() again."
                ),
            }
            return None, None, deploy_payload

        map_xml = str(mission.get("map_xml", ""))
        game_time_ms = int(mission.get("game_time_ms", 0))

        reset_reason: str | None = None
        if self.map_graph is None or self.exploration is None:
            reset_reason = "initial_load"
        elif map_xml != self.map_xml:
            reset_reason = "map_changed"
        elif self.last_game_time_ms is not None and game_time_ms < self.last_game_time_ms:
            reset_reason = "mission_restarted"

        if reset_reason is not None:
            try:
                geometry = self.bridge.get_geometry()
            except Exception as exc:
                return None, None, self._handle_bridge_exception(exc)
            self.geometry_raw = geometry
            self.map_graph = MapGraph(geometry, state)
            self.exploration = ExplorationTracker(self.map_graph)
            self.map_xml = map_xml
            self._last_diff_snap = None
            self._last_compiled_orders = []
            self._last_door_sig = self._extract_door_sig(state)
            logger.info("Session topology reset (%s): map=%s rooms=%d doors=%d",
                        reset_reason, map_xml, len(self.map_graph.rooms), len(self.map_graph.doors()))
        else:
            assert self.map_graph is not None
            cur_door_sig = self._extract_door_sig(state)
            doors_changed = cur_door_sig != self._last_door_sig
            if force_refresh_geometry or doors_changed:
                geom = self.geometry_raw
                try:
                    geom = self.bridge.get_geometry()
                    self.geometry_raw = geom
                except Exception as exc:
                    logger.warning("Failed to refresh /geometry (%s); reusing cached geometry", exc)
                if geom is not None:
                    self.map_graph.refresh(geom, state)
                self._last_door_sig = cur_door_sig

        assert self.exploration is not None
        self.exploration.update(state)
        self.last_game_time_ms = game_time_ms
        self.last_state = state
        return state, reset_reason, None

    # ------------------------------------------------------------------
    # Delta computation & tactical map rendering
    # ------------------------------------------------------------------

    def _capture_diff_snapshot(self, state: dict[str, Any]) -> _DiffSnapshot:
        assert self.map_graph is not None and self.exploration is not None
        mission = state.get("mission") or {}
        vis_enemies: dict[int, bool] = {}
        for en in state.get("visible_enemies", []):
            if not _is_enemy_visible_fair(en):
                continue
            vis_enemies[int(en["id"])] = bool(en.get("alive", float(en.get("health", 0.0)) > 0.0))

        tr_hp: dict[int, float] = {}
        tr_names: dict[int, str] = {}
        tr_idle: dict[int, bool] = {}
        for tr in state.get("troopers", []):
            tid = int(tr["id"])
            tr_hp[tid] = float(tr.get("health", 0.0))
            tr_names[tid] = str(tr.get("name", f"T{tid}"))
            tr_idle[tid] = _trooper_is_idle(tr)

        door_states = {p.portal_id: _door_state_label(p) for p in self.map_graph.doors()}
        room_status = {
            rid: str(self.exploration.room_status(rid, max_blind_spots=0)["status"])
            for rid in self.map_graph.rooms
        }
        return _DiffSnapshot(
            game_time_ms=int(mission.get("game_time_ms", 0)),
            visible_enemy_alive=vis_enemies,
            trooper_health=tr_hp,
            trooper_names=tr_names,
            trooper_idle=tr_idle,
            door_states=door_states,
            room_status=room_status,
        )

    def _compute_delta(
        self,
        prev: _DiffSnapshot | None,
        cur: _DiffSnapshot,
        state: dict[str, Any],
    ) -> dict[str, Any]:
        assert self.map_graph is not None and self.exploration is not None
        if prev is None:
            return {
                "is_initial": True,
                "since_game_time_ms": cur.game_time_ms,
                "elapsed_ms": 0,
                "new_enemies": [],
                "enemies_lost_or_down": [],
                "trooper_damage": [],
                "door_changes": [],
                "troopers_now_idle": [],
                "newly_explored_rooms": [],
            }

        mg = self.map_graph
        cur_enemies_by_id = {
            int(en["id"]): en
            for en in state.get("visible_enemies", [])
            if _is_enemy_visible_fair(en)
        }
        ghost_ids = {int(g["id"]) for g in state.get("last_known_ghosts", [])}
        troopers_by_id = {int(tr["id"]): tr for tr in state.get("troopers", [])}

        new_enemies: list[dict[str, Any]] = []
        for eid, alive in cur.visible_enemy_alive.items():
            if alive and not prev.visible_enemy_alive.get(eid, False):
                en = cur_enemies_by_id[eid]
                pxz = _round_pos_xz(en.get("pos", [0.0, 0.0, 0.0]))
                new_enemies.append(
                    {
                        "id": eid,
                        "type": str(en.get("template_name", "")),
                        "room": mg.room_at(pxz[0], pxz[1]),
                        "pos": pxz,
                        "hp": round(float(en.get("health", 0.0)), 1),
                    }
                )

        enemies_lost_or_down: list[dict[str, Any]] = []
        for eid, was_alive in prev.visible_enemy_alive.items():
            if not was_alive:
                continue
            now_alive = cur.visible_enemy_alive.get(eid)
            if now_alive is False:
                enemies_lost_or_down.append({"id": eid, "status": "down"})
            elif now_alive is None:
                enemies_lost_or_down.append(
                    {"id": eid, "status": "lost_sight", "has_ghost": eid in ghost_ids}
                )

        trooper_damage: list[dict[str, Any]] = []
        for tid, old_hp in prev.trooper_health.items():
            new_hp = cur.trooper_health.get(tid, 0.0)
            if new_hp < old_hp - 0.01:
                trooper_damage.append(
                    {
                        "id": tid,
                        "name": cur.trooper_names.get(tid, prev.trooper_names.get(tid, f"T{tid}")),
                        "hp_before": round(old_hp, 1),
                        "hp_after": round(new_hp, 1),
                        "delta_hp": round(new_hp - old_hp, 1),
                        "killed": new_hp <= 0.0,
                    }
                )

        door_changes: list[dict[str, Any]] = []
        all_pids = sorted(set(prev.door_states.keys()) | set(cur.door_states.keys()))
        for pid in all_pids:
            old_st = prev.door_states.get(pid)
            new_st = cur.door_states.get(pid)
            if old_st != new_st:
                door_changes.append({"id": pid, "before": old_st, "after": new_st})

        troopers_now_idle: list[dict[str, Any]] = []
        for tid, is_idle in cur.trooper_idle.items():
            if is_idle and prev.trooper_idle.get(tid) is False:
                tr = troopers_by_id.get(tid)
                pxz = _round_pos_xz(tr.get("pos", [0.0, 0.0, 0.0])) if tr else [0.0, 0.0]
                troopers_now_idle.append(
                    {
                        "id": tid,
                        "name": cur.trooper_names.get(tid, f"T{tid}"),
                        "room": mg.room_at(pxz[0], pxz[1]),
                        "pos": pxz,
                    }
                )

        rank = {"unexplored": 0, "partial": 1, "cleared_visual": 2}
        newly_explored_rooms: list[dict[str, Any]] = []
        for rid, new_st in cur.room_status.items():
            old_st = prev.room_status.get(rid, "unexplored")
            if rank.get(new_st, 0) > rank.get(old_st, 0):
                rinfo = self.exploration.room_status(rid, max_blind_spots=0)
                newly_explored_rooms.append(
                    {
                        "id": rid,
                        "before": old_st,
                        "after": new_st,
                        "coverage": rinfo["coverage"],
                    }
                )

        return {
            "is_initial": False,
            "since_game_time_ms": prev.game_time_ms,
            "elapsed_ms": max(0, cur.game_time_ms - prev.game_time_ms),
            "new_enemies": new_enemies,
            "enemies_lost_or_down": enemies_lost_or_down,
            "trooper_damage": trooper_damage,
            "door_changes": door_changes,
            "troopers_now_idle": troopers_now_idle,
            "newly_explored_rooms": newly_explored_rooms,
        }

    def _render_tactical_map(self, state: dict[str, Any]) -> tuple[bytes, tuple[int, int], str]:
        assert self.map_graph is not None and self.exploration is not None
        mg = self.map_graph
        header_footer_px = 74
        avail_w = self.max_map_edge_px
        avail_h = max(240, self.max_map_edge_px - header_footer_px)
        scale_w = avail_w // max(mg.width, 1)
        scale_h = avail_h // max(mg.height, 1)
        scale = max(8, min(18, scale_w, scale_h))

        viz = TacticalVisualizer(scale_px_per_cell=scale)
        img = viz.render(
            mg,
            state=state,
            exploration=self.exploration,
            compiled_orders=self._last_compiled_orders,
            out_path=None,
        )

        # Guarantee longest edge <= max_map_edge_px to stay crisp and vision-token efficient.
        max_dim = max(img.width, img.height)
        if max_dim > self.max_map_edge_px:
            ratio = self.max_map_edge_px / float(max_dim)
            new_w = max(1, int(round(img.width * ratio)))
            new_h = max(1, int(round(img.height * ratio)))
            img = img.resize((new_w, new_h), Image.Resampling.LANCZOS)

        buf = io.BytesIO()
        img.save(buf, format="PNG", optimize=True)
        png_bytes = buf.getvalue()

        self.map_output_path.parent.mkdir(parents=True, exist_ok=True)
        self.map_output_path.write_bytes(png_bytes)

        try:
            display_path = str(self.map_output_path.relative_to(PROJECT_ROOT)).replace("\\", "/")
        except ValueError:
            display_path = str(self.map_output_path)
        return png_bytes, img.size, display_path

    # ------------------------------------------------------------------
    # Tool 1: observe(include_tactical_map=False)
    # ------------------------------------------------------------------

    def observe(
        self,
        *,
        include_tactical_map: bool = False,
        _force_refresh_geometry: bool = False,
        _execution_meta: dict[str, Any] | None = None,
    ) -> ObservationResult:
        state, reset_reason, early = self._sync_live_state(
            include_fov=True,
            force_refresh_geometry=_force_refresh_geometry,
        )
        if early is not None or state is None:
            payload = early or self._error_payload("unknown_state", "Unable to read game state.")
            if _execution_meta is not None:
                payload["execution"] = _execution_meta
            return ObservationResult(payload=payload)

        assert self.map_graph is not None and self.exploration is not None
        mg = self.map_graph
        mission = state.get("mission") or {}
        lap = state.get("last_auto_pause") or {}

        cur_snap = self._capture_diff_snapshot(state)
        delta = self._compute_delta(self._last_diff_snap, cur_snap, state)
        self._last_diff_snap = cur_snap

        # Compact room-portal summary table
        rooms_summary: list[dict[str, Any]] = []
        for rid, room in mg.rooms.items():
            r_exp = self.exploration.room_status(rid, max_blind_spots=0)
            doors_brief: list[dict[str, Any]] = []
            windows_brief: list[str] = []
            archways_brief: list[dict[str, Any]] = []
            for pid in room.portal_ids:
                portal = mg.portals.get(pid)
                if portal is None:
                    continue
                other = portal.other_room(rid)
                if portal.kind == "door":
                    doors_brief.append(
                        {
                            "id": portal.portal_id,
                            "state": _door_state_label(portal),
                            "to": other,
                        }
                    )
                elif portal.kind == "window":
                    windows_brief.append(f"{portal.portal_id}->{other}" if other else portal.portal_id)
                else:
                    archways_brief.append({"id": portal.portal_id, "to": other})
            entry: dict[str, Any] = {
                "id": rid,
                "status": r_exp["status"],
                "coverage": r_exp["coverage"],
                "doors": doors_brief,
            }
            if windows_brief:
                entry["windows"] = windows_brief
            if archways_brief:
                entry["archways"] = archways_brief
            rooms_summary.append(entry)

        # Hot summary for all 1..N squad troopers
        troopers_hot: list[dict[str, Any]] = []
        for tr in state.get("troopers", []):
            tid = int(tr["id"])
            pxz = _round_pos_xz(tr.get("pos", [0.0, 0.0, 0.0]))
            status_flags = [
                flag
                for flag in ("suppressed", "pinned", "burning")
                if bool(tr.get(flag, False))
            ]
            sec_ammo = _trooper_secondary_ammo(tr)
            t_entry: dict[str, Any] = {
                "id": tid,
                "name": str(tr.get("name", f"T{tid}")),
                "class_name": str(tr.get("class_name", "")),
                "playable": bool(tr.get("playable", False)),
                "room": mg.room_at(pxz[0], pxz[1]),
                "pos": pxz,
                "hp": round(float(tr.get("health", 0.0)), 1),
                "stance": _trooper_stance(tr),
                "roe": {
                    "silent": bool((tr.get("roe") or {}).get("silent", False)),
                    "always_wait": bool((tr.get("roe") or {}).get("always_wait", False)),
                },
                "idle": _trooper_is_idle(tr),
                "cmd": str(tr.get("current_command_name", "NONE_OR_IDLE")),
                "gocodes": _trooper_pending_gocodes(tr),
                "primary_ammo": _trooper_primary_ammo(tr),
                "utility": _trooper_utility_brief(tr),
            }
            if sec_ammo is not None:
                t_entry["secondary_ammo"] = sec_ammo
            if status_flags:
                t_entry["flags"] = status_flags
            troopers_hot.append(t_entry)

        # Strictly fair visible enemies (!hidden_in_fow)
        vis_enemies_hot: list[dict[str, Any]] = []
        for en in state.get("visible_enemies", []):
            if not _is_enemy_visible_fair(en):
                continue
            pxz = _round_pos_xz(en.get("pos", [0.0, 0.0, 0.0]))
            vis_enemies_hot.append(
                {
                    "id": int(en["id"]),
                    "type": str(en.get("template_name", "")),
                    "room": mg.room_at(pxz[0], pxz[1]),
                    "pos": pxz,
                    "hp": round(float(en.get("health", 0.0)), 1),
                    "alive": bool(en.get("alive", float(en.get("health", 0.0)) > 0.0)),
                    "suppressed": bool(
                        en.get("suppressed", False)
                        or str(en.get("current_command_name", "")).upper() == "SUPPRESSION"
                    ),
                    "surrendered": bool(en.get("surrendered", False)),
                }
            )

        # Fair visible hostages / civilians (only present if non-empty to save tokens)
        vis_others_hot: list[dict[str, Any]] = []
        for oth in state.get("visible_others", []):
            if not _is_enemy_visible_fair(oth):
                continue
            pxz = _round_pos_xz(oth.get("pos", [0.0, 0.0, 0.0]))
            vis_others_hot.append(
                {
                    "id": int(oth["id"]),
                    "kind": str(oth.get("human_type_name", "")),
                    "room": mg.room_at(pxz[0], pxz[1]),
                    "pos": pxz,
                    "hp": round(float(oth.get("health", 0.0)), 1),
                    "needs_rescue": bool(oth.get("needs_rescue", False)),
                }
            )

        # Last-known fading ghosts (Client-rendered only)
        ghosts_hot: list[dict[str, Any]] = []
        for gh in state.get("last_known_ghosts", []):
            pxz = _round_pos_xz(gh.get("pos", [0.0, 0.0, 0.0]))
            ghosts_hot.append(
                {
                    "id": int(gh["id"]),
                    "kind": str(gh.get("human_type_name", "BADGUY")),
                    "room": mg.room_at(pxz[0], pxz[1]),
                    "pos": pxz,
                    "fade_ms": int(gh.get("ghost_fade_time_ms", 0)),
                }
            )

        # Fair client-visible smoke clouds (!hidden_in_fow)
        active_smokes_hot: list[dict[str, Any]] = []
        for sm in state.get("active_smokes", []):
            if bool(sm.get("hidden_in_fow", False)):
                continue
            s_pxz = _round_pos_xz(sm.get("pos", [0.0, 0.0, 0.0]))
            active_smokes_hot.append(
                {
                    "id": int(sm.get("id", 0)),
                    "room": mg.room_at(s_pxz[0], s_pxz[1]),
                    "pos": s_pxz,
                    "radius_m": _round2(float(sm.get("radius_m", 0.0))),
                    "duration_ms": int(sm.get("duration_ms", 0)),
                    "est_remaining_ms": int(sm.get("est_remaining_ms", 0)),
                    "status": str(sm.get("status", "active")),
                }
            )

        mission_ended = bool(mission.get("mission_ended", False))
        payload: dict[str, Any] = {
            "ok": True,
            "status": "mission_ended" if mission_ended else "active",
            "session_reset": reset_reason,
            "mission": {
                "map_xml": str(mission.get("map_xml", "")),
                "map_name": str(mission.get("map_name", "")),
                "scenario": str(mission.get("scenario_type_name", "")),
                "game_time_ms": int(mission.get("game_time_ms", 0)),
                "is_paused": bool(mission.get("is_paused", False)),
                "mission_ended": mission_ended,
                "map_end_reason": str(mission.get("map_end_reason", "")),
                "combat_started": bool(mission.get("combat_started", False)),
                "alarm_sounded": bool(mission.get("alarm_sounded", False)),
                "last_auto_pause": {
                    "triggered": bool(lap.get("triggered", False)),
                    "reason": str(lap.get("reason", "")),
                    "entity_ids": list(lap.get("trigger_entity_ids", [])),
                    "game_time_ms": int(lap.get("game_time_ms", 0)),
                },
            },
            "delta": delta,
            "rooms": rooms_summary,
            "troopers": troopers_hot,
            "visible_enemies": vis_enemies_hot,
            "last_known_ghosts": ghosts_hot,
            "active_smokes": active_smokes_hot,
        }
        if vis_others_hot:
            payload["visible_others"] = vis_others_hot
        if _execution_meta is not None:
            payload["execution"] = _execution_meta

        png_bytes: bytes | None = None
        img_size: tuple[int, int] | None = None
        if include_tactical_map:
            png_bytes, img_size, map_path_str = self._render_tactical_map(state)
            payload["tactical_map"] = {
                "path": map_path_str,
                "width": img_size[0],
                "height": img_size[1],
            }

        return ObservationResult(payload=payload, image_png_bytes=png_bytes, image_size=img_size)

    # ------------------------------------------------------------------
    # Tool 2: inspect(target_type, target_id)
    # ------------------------------------------------------------------

    def inspect(
        self,
        target_type: Literal["trooper", "room", "door"],
        target_id: str,
    ) -> dict[str, Any]:
        ttype = str(target_type).strip().lower()
        if ttype not in ("trooper", "room", "door"):
            return self._error_payload(
                "invalid_target_type",
                f"Unsupported target_type '{target_type}'.",
                suggestion="Use one of: 'trooper', 'room', 'door'.",
            )

        state, _reset, early = self._sync_live_state(include_fov=True)
        if early is not None or state is None:
            return early or self._error_payload("unknown_state", "Unable to read game state.")

        assert self.map_graph is not None and self.exploration is not None
        if ttype == "trooper":
            return self._inspect_trooper(state, target_id)
        if ttype == "room":
            return self._inspect_room(state, target_id)
        return self._inspect_door(state, target_id)

    def _inspect_trooper(self, state: dict[str, Any], target_id: str) -> dict[str, Any]:
        assert self.map_graph is not None
        mg = self.map_graph
        troopers = state.get("troopers", [])
        tid_int = _parse_int_id(target_id, prefix="T")
        needle = str(target_id).strip().lower()

        matched: dict[str, Any] | None = None
        for tr in troopers:
            if tid_int is not None and int(tr["id"]) == tid_int:
                matched = tr
                break
            if str(tr.get("name", "")).strip().lower() == needle:
                matched = tr
                break

        if matched is None:
            avail = [f"{tr['id']}:{tr.get('name', '')}" for tr in troopers]
            return self._error_payload(
                "trooper_not_found",
                f"Trooper '{target_id}' not found.",
                suggestion=f"Available troopers: {avail}.",
            )

        raw_pts = [(float(p[0]), float(p[1])) for p in matched.get("path_points", [])]
        pxz = _round_pos_xz(matched.get("pos", [0.0, 0.0, 0.0]))

        # Summarize path cleanly (include rounded waypoints, sampling if excessively long)
        if len(raw_pts) <= 40:
            pts_out = [[_round2(p[0]), _round2(p[1])] for p in raw_pts]
            pts_sampled = False
        else:
            step = max(1, len(raw_pts) // 36)
            sampled = [raw_pts[i] for i in range(0, len(raw_pts), step)]
            if sampled[-1] != raw_pts[-1]:
                sampled.append(raw_pts[-1])
            pts_out = [[_round2(p[0]), _round2(p[1])] for p in sampled]
            pts_sampled = True

        inventory_full = [
            {
                "slot": int(item.get("slot", 0)),
                "slot_name": str(item.get("slot_name", "")),
                "item_name": str(item.get("item_name", "")),
                "item_type": str(item.get("item_type_name", "")),
                "quantity": int(item.get("quantity", 0)),
                "state": int(item.get("state", 0)),
            }
            for item in matched.get("inventory", [])
        ]

        actions_full = [
            {
                "id": int(a.get("id", 0)),
                "type": str(a.get("type_name", "")),
                "wp_index": int(a.get("wp_index", 0)),
                "origin": _round_pos_xz(a.get("origin", [0.0, 0.0, 0.0])),
                "target_id": int(a.get("target_id", 0)),
                "gocode": str(a.get("gocode_name", "NONE")),
                "inventory_slot": str(a.get("inventory_slot_name", "")),
                "disabled": bool(a.get("disabled", False)),
                "triggered": bool(a.get("triggered", False)),
                "invalid": bool(a.get("invalid", False)),
            }
            for a in matched.get("action_waypoints", [])
        ]

        return {
            "ok": True,
            "target_type": "trooper",
            "trooper": {
                "id": int(matched["id"]),
                "name": str(matched.get("name", "")),
                "unit": str(matched.get("unit", "")),
                "class_name": str(matched.get("class_name", "")),
                "playable": bool(matched.get("playable", False)),
                "room": mg.room_at(pxz[0], pxz[1]),
                "pos": pxz,
                "aim_dir": _round_pos_xz(matched.get("aim_dir", [1.0, 0.0, 0.0])),
                "hp": round(float(matched.get("health", 0.0)), 1),
                "stance": _trooper_stance(matched),
                "roe": dict(matched.get("roe") or {}),
                "idle": _trooper_is_idle(matched),
                "cmd": str(matched.get("current_command_name", "NONE_OR_IDLE")),
                "move_speed": _round2(float(matched.get("move_speed", 0.0))),
                "equipped_slot": str(matched.get("equipped_slot_name", "")),
                "inventory": inventory_full,
                "path": {
                    "waypoint_count": int(matched.get("waypoint_count", len(raw_pts))),
                    "waypoint_index": int(matched.get("waypoint_index", 0)),
                    "path_idle": bool(matched.get("path_idle", True)),
                    "length_m": _round2(polyline_length(raw_pts)) if len(raw_pts) >= 2 else 0.0,
                    "start": [_round2(raw_pts[0][0]), _round2(raw_pts[0][1])] if raw_pts else None,
                    "end": [_round2(raw_pts[-1][0]), _round2(raw_pts[-1][1])] if raw_pts else None,
                    "sampled": pts_sampled,
                    "points": pts_out,
                },
                "action_waypoints": actions_full,
            },
        }

    def _inspect_room(self, state: dict[str, Any], target_id: str) -> dict[str, Any]:
        assert self.map_graph is not None and self.exploration is not None
        mg = self.map_graph
        rid = str(target_id).strip().upper()
        if rid.isdigit():
            rid = f"R{rid}"
        room = mg.rooms.get(rid)
        if room is None:
            return self._error_payload(
                "room_not_found",
                f"Room '{target_id}' not found.",
                suggestion=f"Valid rooms: {sorted(mg.rooms.keys())}.",
            )

        r_exp = self.exploration.room_status(rid, max_blind_spots=6)

        # Cover summary: COL_COVER cells inside or immediately bordering this room
        rmask = mg.room_grid == room.index
        cover_mask = (mg.cells & COL_COVER) != 0
        # 4-dilate room mask by 1 cell to include low tables/cover hugging the room floor
        dilated = rmask.copy()
        dilated[1:, :] |= rmask[:-1, :]
        dilated[:-1, :] |= rmask[1:, :]
        dilated[:, 1:] |= rmask[:, :-1]
        dilated[:, :-1] |= rmask[:, 1:]
        room_cover = cover_mask & dilated
        czs, cxs = np.where(room_cover)
        cover_count = int(len(cxs))
        cover_samples: list[list[float]] = []
        if cover_count > 0:
            step = max(1, cover_count // 6)
            for idx in range(0, cover_count, step):
                wx, wz = mg.cell_to_world(int(cxs[idx]), int(czs[idx]))
                cover_samples.append([_round2(wx), _round2(wz)])
                if len(cover_samples) >= 6:
                    break

        portals_detail: list[dict[str, Any]] = []
        for pid in room.portal_ids:
            p = mg.portals.get(pid)
            if p is None:
                continue
            portals_detail.append(
                {
                    "id": p.portal_id,
                    "entity_id": p.entity_id,
                    "kind": p.kind,
                    "template": p.template_name,
                    "center": [_round2(p.center[0]), _round2(p.center[1])],
                    "width": _round2(p.width),
                    "state": _door_state_label(p) if p.kind == "door" else ("open" if p.kind == "archway" else "window"),
                    "room_a": p.room_a,
                    "room_b": p.room_b,
                    "to_room": p.other_room(rid),
                }
            )

        troopers_in_room = [
            {"id": int(t["id"]), "name": str(t.get("name", "")), "pos": _round_pos_xz(t["pos"])}
            for t in state.get("troopers", [])
            if mg.room_at(float(t["pos"][0]), float(t["pos"][2])) == rid
        ]
        enemies_in_room = [
            {
                "id": int(e["id"]),
                "type": str(e.get("template_name", "")),
                "pos": _round_pos_xz(e["pos"]),
                "hp": round(float(e.get("health", 0.0)), 1),
                "alive": bool(e.get("alive", float(e.get("health", 0.0)) > 0.0)),
            }
            for e in state.get("visible_enemies", [])
            if _is_enemy_visible_fair(e) and mg.room_at(float(e["pos"][0]), float(e["pos"][2])) == rid
        ]
        ghosts_in_room = [
            {"id": int(g["id"]), "pos": _round_pos_xz(g["pos"]), "fade_ms": int(g.get("ghost_fade_time_ms", 0))}
            for g in state.get("last_known_ghosts", [])
            if mg.room_at(float(g["pos"][0]), float(g["pos"][2])) == rid
        ]

        return {
            "ok": True,
            "target_type": "room",
            "room": {
                "id": rid,
                "area_m2": _round2(room.area_m2),
                "centroid": [_round2(room.centroid[0]), _round2(room.centroid[1])],
                "bbox": [_round2(v) for v in room.bbox_world],
                "touches_map_border": room.touches_map_border,
                "exploration": {
                    "status": r_exp["status"],
                    "coverage": r_exp["coverage"],
                    "seen_cells": r_exp["seen_cells"],
                    "total_cells": r_exp["total_cells"],
                    "blind_spots": [[_round2(p[0]), _round2(p[1])] for p in r_exp["blind_spots"]],
                },
                "cover": {
                    "cell_count": cover_count,
                    "sample_positions": cover_samples,
                },
                "portals": portals_detail,
                "units": {
                    "troopers": troopers_in_room,
                    "visible_enemies": enemies_in_room,
                    "last_known_ghosts": ghosts_in_room,
                },
            },
        }

    def _inspect_door(self, state: dict[str, Any], target_id: str) -> dict[str, Any]:
        assert self.map_graph is not None
        mg = self.map_graph
        did = _parse_door_id(target_id)
        portal = mg.door_by_entity_id(did) if did is not None else mg.portal_by_id(target_id)
        if portal is None or portal.kind != "door" or portal.entity_id is None:
            avail = [p.portal_id for p in mg.doors()]
            return self._error_payload(
                "door_not_found",
                f"Door '{target_id}' not found.",
                suggestion=f"Valid doors: {avail}.",
            )

        door_id = portal.entity_id
        # Compute safe stack points from both sides (room_a along +normal, room_b along -normal)
        stack_by_side: dict[str, list[dict[str, Any]]] = {}
        for side_label, side_room, sign in (
            ("room_a", portal.room_a, 1.0),
            ("room_b", portal.room_b, -1.0),
        ):
            probe: tuple[float, float] | None = None
            if side_room is not None and side_room in mg.rooms:
                probe = mg.rooms[side_room].centroid
            else:
                # Fallback probe offset on this side of doorway
                px = portal.center[0] + portal.normal[0] * (sign * 1.2)
                pz = portal.center[1] + portal.normal[1] * (sign * 1.2)
                if mg.is_walkable_world(px, pz):
                    probe = (px, pz)
            opts_out: list[dict[str, Any]] = []
            if probe is not None:
                opts = compute_door_stack(mg, door_id, probe, side="auto")
                for o in opts:
                    opts_out.append(
                        {
                            "side": o.side,
                            "pos": [_round2(o.pos[0]), _round2(o.pos[1])],
                            "look_dir": [_round2(o.look_dir[0]), _round2(o.look_dir[1])],
                            "door_dist_m": _round2(o.door_dist),
                            "avoids_fatal_funnel": o.avoids_fatal_funnel,
                        }
                    )
            key = f"from_{side_room}" if side_room else side_label
            stack_by_side[key] = opts_out

        # Compute feasible breach/open methods with squad equipment capability
        playable = [
            t for t in state.get("troopers", []) if bool(t.get("playable", False)) and float(t.get("health", 0.0)) > 0.0
        ]
        feasible_methods: list[dict[str, Any]] = []
        if portal.destroyed:
            feasible_methods.append({"method": "NONE_ALREADY_DESTROYED", "capable_troopers": [int(t["id"]) for t in playable]})
        elif portal.opened:
            feasible_methods.append({"method": "NONE_ALREADY_OPEN", "capable_troopers": [int(t["id"]) for t in playable]})
            feasible_methods.append({"method": "DOOR_CLOSE", "capable_troopers": [int(t["id"]) for t in playable]})
        else:
            if not portal.locked:
                for m in ("DOOR_OPEN", "DOOR_KICK"):
                    feasible_methods.append({"method": m, "capable_troopers": [int(t["id"]) for t in playable]})
            for m in _DOOR_BREACH_ACTIONS_FOR_LOCKED:
                capable: list[int] = []
                for tr in playable:
                    _slot, err = _find_matching_inventory_slot(tr, m)
                    if err is None:
                        capable.append(int(tr["id"]))
                if capable:
                    feasible_methods.append({"method": m, "capable_troopers": capable})

        return {
            "ok": True,
            "target_type": "door",
            "door": {
                "id": portal.portal_id,
                "entity_id": door_id,
                "template": portal.template_name,
                "center": [_round2(portal.center[0]), _round2(portal.center[1])],
                "normal": [_round2(portal.normal[0]), _round2(portal.normal[1])],
                "width": _round2(portal.width),
                "state": _door_state_label(portal),
                "opened": portal.opened,
                "locked": portal.locked,
                "destroyed": portal.destroyed,
                "health": round(portal.health, 1),
                "hidden_in_fow": portal.hidden_in_fow,
                "room_a": portal.room_a,
                "room_b": portal.room_b,
                "stack_options": stack_by_side,
                "feasible_breach_methods": feasible_methods,
            },
        }

    # ------------------------------------------------------------------
    # Tool 3: plan(orders, roe=None) — ATOMIC pre-check before ANY write
    # ------------------------------------------------------------------

    def _suggest_fix(
        self,
        errors: Sequence[str],
        action_name: str,
        order: dict[str, Any],
        state: dict[str, Any],
    ) -> list[str]:
        assert self.map_graph is not None
        mg = self.map_graph
        joined = " ".join(errors).lower()
        suggestions: list[str] = []

        if "locked" in joined:
            playable = [
                t for t in state.get("troopers", []) if bool(t.get("playable", False)) and float(t.get("health", 0.0)) > 0.0
            ]
            tools_found: list[str] = []
            for m in _DOOR_BREACH_ACTIONS_FOR_LOCKED:
                ids = [int(t["id"]) for t in playable if _find_matching_inventory_slot(t, m)[1] is None]
                if ids:
                    tools_found.append(f"{m}(troopers={ids})")
            if tools_found:
                suggestions.append(
                    f"Use a locked-door breach action available on your squad: {', '.join(tools_found)}, or breach_action='AUTO'."
                )
            else:
                suggestions.append("No squad member carries a locked-door breach tool; route through another unlocked door.")

        if "unreachable" in joined:
            suggestions.append(
                "Target lies behind a closed door or obstacle. Use 'breach_and_enter' on the connecting door, "
                "or pass 'passable_door_ids' if planning through a door another teammate will open."
            )

        if "2.48" in joined or "exceeds" in joined or "distance" in joined:
            suggestions.append(
                f"Engine requires door interaction within <= {MAX_ENGINE_INTERACT_DIST:.2f}m. "
                "Use 'stack_on_door' or 'breach_and_enter' (auto-computes safe <=2.48m stack) or call inspect('door', ...) first."
            )

        if "lacks required" in joined or "depleted" in joined or "no remaining" in joined or "slot" in joined:
            tid = order.get("trooper_id")
            suggestions.append(
                f"Call inspect('trooper', '{tid}') to verify available equipment/quantities, or assign a teammate who carries it."
            )

        if "trajectory" in joined or "obstructed" in joined:
            suggestions.append(
                "Throw line-of-sight is blocked by a wall or closed door. Open the door first, set 'throw_from_pos' near the doorway, "
                "or pass 'ignore_door_ids' if synced after a door breach."
            )

        if "already open" in joined:
            suggestions.append("Door is already open; set breach_action=null or use 'move_and_scan' to enter.")

        if "room" in joined and "not found" in joined or "unknown target room" in joined:
            suggestions.append(f"Valid room IDs: {sorted(mg.rooms.keys())}.")

        if "door" in joined and "not found" in joined:
            suggestions.append(f"Valid door IDs: {[p.portal_id for p in mg.doors()]}.")

        if "trooper" in joined and ("not found" in joined or "not playable" in joined or "dead" in joined):
            playable_ids = [
                f"{t['id']}:{t.get('name', '')}"
                for t in state.get("troopers", [])
                if bool(t.get("playable", False)) and float(t.get("health", 0.0)) > 0.0
            ]
            suggestions.append(f"Playable alive troopers: {playable_ids}.")

        if not suggestions:
            suggestions.append(
                f"Review parameters for '{action_name}' and use observe()/inspect() to verify valid IDs and coordinates."
            )
        return suggestions

    def _validate_roe_spec(self, roe: dict[str, Any], state: dict[str, Any]) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
        if not isinstance(roe, dict) or not roe:
            return None, {
                "scope": "roe",
                "errors": ["'roe' must be a non-empty object when provided."],
                "suggestions": ["Pass e.g. {'silent': true} or {'silent': false, 'trooper_id': 400}, or omit 'roe'."],
            }
        unknown = sorted(set(roe.keys()) - _VALID_ROE_KEYS)
        if unknown:
            return None, {
                "scope": "roe",
                "errors": [f"Unknown roe parameter(s): {unknown}."],
                "suggestions": [f"Allowed roe keys: {sorted(_VALID_ROE_KEYS)}."],
            }
        cleaned: dict[str, Any] = {}
        errs: list[str] = []
        for bkey in ("silent", "always_wait", "toggle_silent", "allow_shoot"):
            if bkey in roe and roe[bkey] is not None:
                if not isinstance(roe[bkey], bool):
                    errs.append(f"roe.{bkey} must be a boolean.")
                else:
                    cleaned[bkey] = roe[bkey]
        if "trooper_id" in roe and roe["trooper_id"] is not None:
            tid = _parse_int_id(roe["trooper_id"], prefix="T")
            if tid is None:
                errs.append(f"Invalid roe.trooper_id '{roe['trooper_id']}'.")
            else:
                _tr, terr = _find_playable_trooper(state, tid)
                if terr is not None:
                    errs.append(terr)
                else:
                    cleaned["trooper_id"] = tid
        if not cleaned and not errs:
            errs.append("roe object contains no effective settings.")
        if errs:
            return None, {
                "scope": "roe",
                "errors": errs,
                "suggestions": ["Fix roe types/trooper_id or check observe() for playable trooper IDs."],
            }
        return cleaned, None

    def _compile_single_order(
        self,
        compiler: TacticalCompiler,
        state: dict[str, Any],
        index: int,
        order: Any,
    ) -> tuple[_ValidatedOrder | None, dict[str, Any] | None]:
        if not isinstance(order, dict):
            return None, {
                "index": index,
                "trooper_id": None,
                "action": None,
                "errors": ["Each order entry must be a JSON object."],
                "suggestions": ["Format each order as {'trooper_id': 400, 'action': 'move_and_scan', ...}."],
            }

        raw_action = order.get("action") or order.get("order") or order.get("type")
        action_name = str(raw_action).strip().lower() if raw_action is not None else ""
        tid = _parse_int_id(order.get("trooper_id"), prefix="T")

        if action_name not in _ORDER_ALLOWED_KEYS:
            return None, {
                "index": index,
                "trooper_id": tid,
                "action": raw_action,
                "errors": [f"Unknown or missing order action '{raw_action}'."],
                "suggestions": [f"Supported actions: {sorted(_ORDER_ALLOWED_KEYS.keys())}."],
            }

        if tid is None:
            playable_ids = [int(t["id"]) for t in state.get("troopers", []) if t.get("playable")]
            return None, {
                "index": index,
                "trooper_id": order.get("trooper_id"),
                "action": action_name,
                "errors": [f"Missing or invalid 'trooper_id': {order.get('trooper_id')!r}."],
                "suggestions": [f"Specify an integer trooper_id from {playable_ids}."],
            }

        unknown_keys = sorted(set(order.keys()) - _ORDER_ALLOWED_KEYS[action_name])
        if unknown_keys:
            return None, {
                "index": index,
                "trooper_id": tid,
                "action": action_name,
                "errors": [f"Unknown parameter(s) for '{action_name}': {unknown_keys}."],
                "suggestions": [f"Allowed keys for '{action_name}': {sorted(_ORDER_ALLOWED_KEYS[action_name])}."],
            }

        # Validate gocode if present
        gocode: str | None = None
        if order.get("gocode") is not None:
            gocode, gerr = _parse_gocode(order["gocode"])
            if gerr is not None:
                return None, {
                    "index": index,
                    "trooper_id": tid,
                    "action": action_name,
                    "errors": [gerr],
                    "suggestions": ["Use gocode 'A', 'B', 'C', 'D', or omit/null."],
                }

        # Dispatch to compiler pre-check
        if action_name == "clear_path":
            _tr, terr = _find_playable_trooper(state, tid)
            if terr is not None:
                return None, {
                    "index": index,
                    "trooper_id": tid,
                    "action": action_name,
                    "errors": [terr],
                    "suggestions": self._suggest_fix([terr], action_name, order, state),
                }
            return _ValidatedOrder(index=index, trooper_id=tid, action_name="clear_path", compiled=None), None

        compiled: CompiledOrder | None = None
        param_errors: list[str] = []

        if action_name == "move_and_scan":
            raw_target = order.get("target")
            if raw_target is None:
                param_errors.append("move_and_scan requires 'target' (room ID like 'R1' or [x, z] coordinates).")
                target_val: tuple[float, float] | str = ""
            elif isinstance(raw_target, str):
                target_val = raw_target
            else:
                pt, perr = _parse_point_2d(raw_target, "target")
                if perr or pt is None:
                    param_errors.append(perr or "Invalid 'target'.")
                    target_val = ""
                else:
                    target_val = pt

            look_dir = None
            if order.get("look_dir") is not None:
                look_dir, err = _parse_point_2d(order["look_dir"], "look_dir")
                if err:
                    param_errors.append(err)

            look_at_pos = None
            if order.get("look_at_pos") is not None:
                look_at_pos, err = _parse_point_2d(order["look_at_pos"], "look_at_pos")
                if err:
                    param_errors.append(err)

            look_at_door_id = None
            if order.get("look_at_door_id") is not None:
                look_at_door_id = _parse_door_id(order["look_at_door_id"])
                if look_at_door_id is None:
                    param_errors.append(f"Invalid look_at_door_id '{order['look_at_door_id']}'.")

            passable_doors, pd_err = _parse_door_id_set(order.get("passable_door_ids"), "passable_door_ids")
            if pd_err:
                param_errors.append(pd_err)

            gocode_at = str(order.get("gocode_at", "end")).strip().lower()
            if gocode_at not in ("start", "end"):
                param_errors.append("gocode_at must be 'start' or 'end'.")

            if not param_errors:
                compiled = compiler.compile_move_and_scan(
                    state,
                    tid,
                    target_val,
                    look_dir=look_dir,
                    look_at_pos=look_at_pos,
                    look_at_door_id=look_at_door_id,
                    auto_pie=bool(order.get("auto_pie", True)),
                    crouch=order.get("crouch"),
                    silent=order.get("silent"),
                    gocode=gocode,
                    gocode_at=gocode_at,  # type: ignore[arg-type]
                    passable_door_ids=passable_doors,
                )

        elif action_name == "stack_on_door":
            did = _parse_door_id(order.get("door_id"))
            if did is None:
                param_errors.append("stack_on_door requires valid 'door_id' (e.g. 212 or 'D212').")
            side = str(order.get("side", "auto")).strip().lower()
            if side not in ("auto", "left", "right"):
                param_errors.append("side must be 'auto', 'left', or 'right'.")
            # Use door_action / breach_action to avoid collision with top-level 'action': 'stack_on_door'
            if "door_action" in order:
                door_act = order["door_action"]
            elif "breach_action" in order:
                door_act = order["breach_action"]
            else:
                door_act = "DOOR_OPEN"
            try:
                standoff = float(order.get("standoff_normal", 0.65))
            except (TypeError, ValueError):
                param_errors.append("standoff_normal must be a number.")
                standoff = 0.65

            if not param_errors and did is not None:
                compiled = compiler.compile_stack_on_door(
                    state,
                    tid,
                    did,
                    side=side,  # type: ignore[arg-type]
                    action=door_act,
                    inventory_slot=order.get("inventory_slot"),
                    gocode=gocode,
                    crouch=order.get("crouch"),
                    auto_pie=bool(order.get("auto_pie", True)),
                    standoff_normal=standoff,
                )

        elif action_name == "breach_and_enter":
            did = _parse_door_id(order.get("door_id"))
            if did is None:
                param_errors.append("breach_and_enter requires valid 'door_id' (e.g. 212 or 'D212').")
            entry_dir = str(order.get("entry_direction", "auto")).strip().lower()
            if entry_dir not in ("auto", "left", "right", "center"):
                param_errors.append("entry_direction must be 'auto', 'left', 'right', or 'center'.")
            stack_side = str(order.get("stack_side", "auto")).strip().lower()
            if stack_side not in ("auto", "left", "right"):
                param_errors.append("stack_side must be 'auto', 'left', or 'right'.")
            if "breach_action" in order:
                breach_act = order["breach_action"]
            elif "door_action" in order:
                breach_act = order["door_action"]
            else:
                breach_act = "DOOR_OPEN"

            target_pos = None
            if order.get("target_pos") is not None:
                target_pos, err = _parse_point_2d(order["target_pos"], "target_pos")
                if err:
                    param_errors.append(err)

            try:
                depth_m = float(order.get("depth_meters", 2.0))
                stack_standoff = float(order.get("stack_standoff_normal", 0.65))
            except (TypeError, ValueError):
                param_errors.append("depth_meters and stack_standoff_normal must be numbers.")
                depth_m = 2.0
                stack_standoff = 0.65

            if not param_errors and did is not None:
                compiled = compiler.compile_breach_and_enter(
                    state,
                    tid,
                    did,
                    entry_direction=entry_dir,  # type: ignore[arg-type]
                    breach_action=breach_act,
                    inventory_slot=order.get("inventory_slot"),
                    stack_side=stack_side,  # type: ignore[arg-type]
                    stack_standoff_normal=stack_standoff,
                    gocode=gocode,
                    depth_meters=depth_m,
                    target_pos=target_pos,
                    crouch=order.get("crouch"),
                )

        elif action_name == "hold_angle":
            target_pos = None
            if order.get("target_pos") is not None:
                target_pos, err = _parse_point_2d(order["target_pos"], "target_pos")
                if err:
                    param_errors.append(err)
            stand_pos = None
            if order.get("stand_pos") is not None:
                stand_pos, err = _parse_point_2d(order["stand_pos"], "stand_pos")
                if err:
                    param_errors.append(err)
            did = None
            if order.get("door_id") is not None:
                did = _parse_door_id(order["door_id"])
                if did is None:
                    param_errors.append(f"Invalid door_id '{order['door_id']}'.")
            room_id = str(order["room_id"]) if order.get("room_id") is not None else None

            if not param_errors:
                compiled = compiler.compile_hold_angle(
                    state,
                    tid,
                    target_pos=target_pos,
                    door_id=did,
                    room_id=room_id,
                    stand_pos=stand_pos,
                    crouch=order.get("crouch"),
                    silent=order.get("silent"),
                    gocode=gocode,
                    lock_direction=bool(order.get("lock_direction", True)),
                )

        elif action_name == "throw_utility":
            target_pos = None
            if order.get("target_pos") is None:
                param_errors.append("throw_utility requires 'target_pos' [x, z].")
            else:
                target_pos, err = _parse_point_2d(order["target_pos"], "target_pos")
                if err:
                    param_errors.append(err)
            throw_from_pos = None
            if order.get("throw_from_pos") is not None:
                throw_from_pos, err = _parse_point_2d(order["throw_from_pos"], "throw_from_pos")
                if err:
                    param_errors.append(err)
            ignore_doors, id_err = _parse_door_id_set(order.get("ignore_door_ids"), "ignore_door_ids")
            if id_err:
                param_errors.append(id_err)
            try:
                max_range = float(order.get("max_throw_range_m", 14.0))
            except (TypeError, ValueError):
                param_errors.append("max_throw_range_m must be a number.")
                max_range = 14.0

            if not param_errors and target_pos is not None:
                compiled = compiler.compile_throw_utility(
                    state,
                    tid,
                    target_pos,
                    utility_kind=str(order.get("utility_kind", "flashbang")),
                    inventory_slot=order.get("inventory_slot"),
                    throw_from_pos=throw_from_pos,
                    gocode=gocode,
                    ignore_door_ids=ignore_doors,
                    max_throw_range_m=max_range,
                )

        if param_errors:
            return None, {
                "index": index,
                "trooper_id": tid,
                "action": action_name,
                "errors": param_errors,
                "suggestions": self._suggest_fix(param_errors, action_name, order, state),
            }

        assert compiled is not None
        if not compiled.ok:
            return None, {
                "index": index,
                "trooper_id": tid,
                "action": action_name,
                "errors": list(compiled.errors),
                "suggestions": self._suggest_fix(compiled.errors, action_name, order, state),
            }

        return _ValidatedOrder(index=index, trooper_id=tid, action_name=action_name, compiled=compiled), None

    def plan(
        self,
        orders: list[dict[str, Any]],
        *,
        roe: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        if not isinstance(orders, list):
            return self._error_payload(
                "invalid_orders",
                "'orders' must be a list of order objects.",
                suggestion="Pass a list of 1..N trooper orders, or [] together with 'roe'.",
            )
        if not orders and roe is None:
            return self._error_payload(
                "empty_plan",
                "Both 'orders' and 'roe' are empty; nothing to plan.",
                suggestion="Provide at least one order in 'orders' or a 'roe' update.",
            )

        state, _reset, early = self._sync_live_state(include_fov=True)
        if early is not None or state is None:
            return early or self._error_payload("unknown_state", "Unable to read game state.")

        mission = state.get("mission") or {}
        if bool(mission.get("mission_ended", False)):
            return self._error_payload(
                "mission_ended",
                f"Mission has already ended ({mission.get('map_end_reason', '')}); cannot plan new orders.",
                suggestion="Call observe() to review the final mission status.",
            )
        if bool(mission.get("is_replaying", False)):
            return self._error_payload(
                "replay_mode_active",
                "Cannot plan orders while replay mode is active.",
            )

        assert self.map_graph is not None
        compiler = TacticalCompiler(self.map_graph, bridge=self.bridge, exploration=self.exploration)

        # ---- Phase A: FULL ATOMIC PRE-CHECK (ZERO bridge writes!) ----
        failures: list[dict[str, Any]] = []
        validated_roe: dict[str, Any] | None = None
        if roe is not None:
            validated_roe, roe_fail = self._validate_roe_spec(roe, state)
            if roe_fail is not None:
                failures.append(roe_fail)

        validated_orders: list[_ValidatedOrder] = []
        seen_troopers: dict[int, int] = {}
        for idx, raw_order in enumerate(orders):
            v_ord, err_obj = self._compile_single_order(compiler, state, idx, raw_order)
            if err_obj is not None:
                failures.append(err_obj)
                continue
            assert v_ord is not None
            if v_ord.trooper_id in seen_troopers:
                prev_idx = seen_troopers[v_ord.trooper_id]
                failures.append(
                    {
                        "index": idx,
                        "trooper_id": v_ord.trooper_id,
                        "action": v_ord.action_name,
                        "errors": [
                            f"Duplicate order for trooper #{v_ord.trooper_id} in same plan() batch "
                            f"(already assigned at index {prev_idx})."
                        ],
                        "suggestions": [
                            "Issue at most one order per trooper per plan() call (a new path order already replaces any old path)."
                        ],
                    }
                )
                continue
            seen_troopers[v_ord.trooper_id] = idx
            validated_orders.append(v_ord)

        if failures:
            return {
                "ok": False,
                "applied": False,
                "rejected_count": len(failures),
                "total_orders": len(orders),
                "errors": failures,
                "hint": "Entire plan() batch was rejected atomically during pre-check; no game paths or ROE were modified.",
            }

        # ---- Phase B: SEQUENTIAL COMMIT WITH READBACK ----
        roe_result: dict[str, Any] | None = None
        commit_errors: list[dict[str, Any]] = []
        all_warnings: list[dict[str, Any]] = []
        order_results: list[dict[str, Any]] = []
        committed_compiled: list[CompiledOrder] = []

        if validated_roe is not None:
            try:
                r_resp = self.bridge.set_roe(
                    silent=validated_roe.get("silent"),
                    always_wait=validated_roe.get("always_wait"),
                    trooper_id=validated_roe.get("trooper_id"),
                    toggle_silent=validated_roe.get("toggle_silent"),
                    allow_shoot=validated_roe.get("allow_shoot"),
                    verify_sync=True,
                )
                roe_result = {
                    "ok": True,
                    "affected_troopers": r_resp.get("affected_troopers", 0),
                    "synced": r_resp.get("synced", True),
                    "settings": validated_roe,
                }
            except Exception as exc:
                err_p = self._handle_bridge_exception(exc)
                roe_result = {"ok": False, "error": err_p.get("error")}
                commit_errors.append({"scope": "roe", "errors": [err_p.get("error", str(exc))]})

        troopers_pre_plan = {int(t["id"]): t for t in state.get("troopers", [])}

        for v_ord in validated_orders:
            pre_tr = troopers_pre_plan.get(v_ord.trooper_id)
            pre_cmd = str((pre_tr or {}).get("current_command_name", "NONE_OR_IDLE")).upper()
            unint_warn: str | None = None
            if pre_cmd in _UNINTERRUPTIBLE_COMMANDS:
                unint_warn = (
                    f"Trooper #{v_ord.trooper_id} is currently executing '{pre_cmd}'. "
                    "DK2's client protocol cannot cancel an already-started command mid-animation "
                    "(only queued un-triggered ActionWPs are cleared; the new path begins after the command finishes)."
                )
                all_warnings.append({"trooper_id": v_ord.trooper_id, "warning": unint_warn})

            if v_ord.action_name == "clear_path":
                try:
                    c_resp = self.bridge.clear_path(v_ord.trooper_id, readback=True)
                    clr_entry: dict[str, Any] = {
                        "trooper_id": v_ord.trooper_id,
                        "action": "clear_path",
                        "ok": True,
                        "waypoints": 0,
                        "actions": [],
                        "gocodes": [],
                        "synced": bool(c_resp.get("synced", True)),
                    }
                    if unint_warn:
                        clr_entry["warnings"] = [unint_warn]
                    order_results.append(clr_entry)
                except Exception as exc:
                    err_p = self._handle_bridge_exception(exc)
                    order_results.append(
                        {
                            "trooper_id": v_ord.trooper_id,
                            "action": "clear_path",
                            "ok": False,
                            "errors": [err_p.get("error", str(exc))],
                        }
                    )
                    commit_errors.append(
                        {"trooper_id": v_ord.trooper_id, "action": "clear_path", "errors": [err_p.get("error", str(exc))]}
                    )
                continue

            assert v_ord.compiled is not None
            try:
                exec_res = compiler.execute(v_ord.compiled, verify_sync=True)
            except Exception as exc:
                err_p = self._handle_bridge_exception(exc)
                order_results.append(
                    {
                        "trooper_id": v_ord.trooper_id,
                        "action": v_ord.action_name,
                        "ok": False,
                        "errors": [err_p.get("error", str(exc))],
                    }
                )
                commit_errors.append(
                    {"trooper_id": v_ord.trooper_id, "action": v_ord.action_name, "errors": [err_p.get("error", str(exc))]}
                )
                continue

            committed_compiled.append(v_ord.compiled)
            gocodes_attached = sorted(
                {
                    p.planned.gocode
                    for p in exec_res.projected_actions
                    if p.planned.gocode in ("A", "B", "C", "D")
                }
            )
            proj_summary = [
                {
                    "type": p.planned.action_type,
                    "wp_index": p.wp_index,
                    **({"target_id": p.planned.target_id} if p.planned.target_id else {}),
                    **({"gocode": p.planned.gocode} if p.planned.gocode else {}),
                    **({"target_dist_m": _round2(p.target_distance_m)} if p.target_distance_m is not None else {}),
                }
                for p in exec_res.projected_actions
            ]
            order_warnings = list(v_ord.compiled.warnings)
            for warn in order_warnings:
                all_warnings.append({"trooper_id": v_ord.trooper_id, "warning": warn})
            if unint_warn:
                order_warnings.append(unint_warn)

            entry: dict[str, Any] = {
                "trooper_id": v_ord.trooper_id,
                "action": v_ord.action_name,
                "ok": exec_res.ok,
                "waypoints": len(exec_res.engine_path_points),
                "actions": proj_summary,
                "gocodes": gocodes_attached,
                "metadata": v_ord.compiled.metadata,
            }
            if "sampled_waypoints" in v_ord.compiled.metadata:
                entry["sampled_waypoints"] = v_ord.compiled.metadata["sampled_waypoints"]
            if "detour_ratio" in v_ord.compiled.metadata:
                entry["detour_ratio"] = v_ord.compiled.metadata["detour_ratio"]
            if order_warnings:
                entry["warnings"] = order_warnings
            if exec_res.errors:
                entry["errors"] = list(exec_res.errors)
                commit_errors.append(
                    {"trooper_id": v_ord.trooper_id, "action": v_ord.action_name, "errors": list(exec_res.errors)}
                )
            order_results.append(entry)

        self._last_compiled_orders = committed_compiled

        # Read back latest squad Go-Codes for commander confirmation & sync idle baseline
        active_gocodes: dict[str, list[int]] = {}
        try:
            st_after = self.bridge.get_state(include_fov=False)
            self.last_state = st_after
            for tr in st_after.get("troopers", []):
                tid = int(tr["id"])
                if self._last_diff_snap is not None and not _trooper_is_idle(tr):
                    self._last_diff_snap.trooper_idle[tid] = False
                for gc in _trooper_pending_gocodes(tr):
                    active_gocodes.setdefault(gc, []).append(tid)
        except Exception as exc:
            logger.warning("Post-plan readback failed: %s", exc)

        return {
            "ok": len(commit_errors) == 0,
            "applied": True,
            "roe_result": roe_result,
            "results": order_results,
            "active_gocodes": active_gocodes,
            "warnings": all_warnings,
            "errors": commit_errors,
        }

    # ------------------------------------------------------------------
    # Tool 4: execute(gocode, max_seconds, pause_on, include_tactical_map)
    # ------------------------------------------------------------------

    def execute(
        self,
        *,
        gocode: Literal["A", "B", "C", "D"] | None = None,
        max_seconds: float = 5.0,
        pause_on: list[str] | None = None,
        include_tactical_map: bool = False,
    ) -> ObservationResult:
        # 1. Validate arguments
        norm_gocode: str | None = None
        if gocode is not None:
            norm_gocode, gerr = _parse_gocode(gocode)
            if gerr is not None:
                return ObservationResult(
                    payload=self._error_payload("invalid_gocode", gerr, suggestion="Use 'A', 'B', 'C', 'D', or null.")
                )

        try:
            max_sec = float(max_seconds)
        except (TypeError, ValueError):
            return ObservationResult(
                payload=self._error_payload("invalid_max_seconds", "max_seconds must be a positive number.")
            )
        if not math.isfinite(max_sec) or max_sec <= 0.0 or max_sec > 60.0:
            return ObservationResult(
                payload=self._error_payload(
                    "invalid_max_seconds",
                    f"max_seconds={max_seconds} out of valid range (0, 60].",
                    suggestion="Use a step window between 0.2 and 30.0 seconds (default 5.0).",
                )
            )

        raw_events = list(DEFAULT_PAUSE_ON) if pause_on is None else list(pause_on)
        pause_events = {k: False for k in DEFAULT_PAUSE_ON}
        unknown_events: list[str] = []
        for ev in raw_events:
            canon = _PAUSE_EVENT_ALIASES.get(str(ev).strip().lower())
            if canon is None:
                unknown_events.append(str(ev))
            else:
                pause_events[canon] = True
        if unknown_events:
            return ObservationResult(
                payload=self._error_payload(
                    "invalid_pause_on",
                    f"Unknown pause_on event(s): {unknown_events}.",
                    suggestion=f"Allowed pause_on events: {list(DEFAULT_PAUSE_ON)}.",
                )
            )

        # 2. Read baseline pre-execution state & anchor delta baseline if needed
        state_before, _reset, early = self._sync_live_state(include_fov=True)
        if early is not None or state_before is None:
            return ObservationResult(payload=early or self._error_payload("unknown_state", "Unable to read game state."))

        mission_before = state_before.get("mission") or {}
        if bool(mission_before.get("mission_ended", False)):
            return self.observe(
                include_tactical_map=include_tactical_map,
                _execution_meta={
                    "gocode": norm_gocode,
                    "stop_reason": "already_mission_ended",
                    "elapsed_game_ms": 0,
                    "saw_running": False,
                },
            )
        if bool(mission_before.get("is_replaying", False)):
            return ObservationResult(
                payload=self._error_payload("replay_mode_active", "Cannot execute while replay mode is active.")
            )
        if bool(mission_before.get("unpause_blocked_by_tutorial", False)):
            return ObservationResult(
                payload=self._error_payload(
                    "unpause_blocked_by_tutorial",
                    "Interactive tutorial currently blocks unpausing via bridge.",
                    suggestion="Advance the in-game tutorial prompt or switch to a standard single-player mission (e.g. wooddoorsareeasy.xml).",
                )
            )

        # Ensure diff baseline reflects state immediately prior to this execute() step
        if self._last_diff_snap is None:
            self._last_diff_snap = self._capture_diff_snapshot(state_before)
        else:
            for tr in state_before.get("troopers", []):
                tid = int(tr["id"])
                if not _trooper_is_idle(tr):
                    self._last_diff_snap.trooper_idle[tid] = False

        # Validate matching Go-Code waiting action exists before firing
        if norm_gocode is not None:
            pending_by_code: dict[str, list[int]] = {}
            for tr in state_before.get("troopers", []):
                if not bool(tr.get("playable", False)) or float(tr.get("health", 0.0)) <= 0.0:
                    continue
                for gc in _trooper_pending_gocodes(tr):
                    pending_by_code.setdefault(gc, []).append(int(tr["id"]))
            if norm_gocode not in pending_by_code:
                avail_desc = pending_by_code if pending_by_code else "none"
                return ObservationResult(
                    payload=self._error_payload(
                        "no_matching_gocode",
                        f"No active trooper waypoint is waiting for Go-Code '{norm_gocode}'.",
                        suggestion=(
                            f"Currently pending Go-Codes: {avail_desc}. "
                            "Assign a Go-Code via plan() first, or call execute(gocode=None) to resume without a Go-Code."
                        ),
                        extra={"pending_gocodes": pending_by_code},
                    )
                )

        # 3. Record frame-0 baseline BEFORE mutating pause/gocode
        base_game_time_ms = int(mission_before.get("game_time_ms", 0))
        lap_before = state_before.get("last_auto_pause") or {}
        base_lap_tick = int(lap_before.get("tick", 0))
        base_lap_time = int(lap_before.get("game_time_ms", 0))
        base_lap_triggered = bool(lap_before.get("triggered", False))
        base_lap_reason = str(lap_before.get("reason", ""))

        max_run_ms = int(round(max_sec * 1000))
        exec_warnings: list[str] = []

        # 4. Push pause_on + max_run_ms and trigger resume or Go-Code
        try:
            if norm_gocode is not None:
                self.bridge.set_pause(
                    paused=None,
                    auto_pause_events=pause_events,
                    max_run_ms=max_run_ms,
                )
                go_resp = self.bridge.execute_gocode(norm_gocode)
                if not bool(go_resp.get("triggered", False)):
                    return ObservationResult(
                        payload=self._error_payload(
                            "gocode_not_triggered",
                            f"POST /gocode/{norm_gocode} reported triggered=false (matching_waypoints={go_resp.get('matching_waypoints', 0)}).",
                            suggestion="Re-check active Go-Codes with observe() or assign Go-Codes in plan().",
                        )
                    )
            else:
                p_resp = self.bridge.set_pause(
                    paused=False,
                    auto_pause_events=pause_events,
                    max_run_ms=max_run_ms,
                )
                p_action = str(p_resp.get("pause_action", ""))
                if p_action in ("blocked_by_tutorial", "skipped_deploying", "skipped_replaying"):
                    return ObservationResult(
                        payload=self._error_payload(
                            p_action,
                            f"Could not unpause game (bridge returned pause_action='{p_action}').",
                            suggestion="Check mission status with observe().",
                        )
                    )
        except Exception as exc:
            return ObservationResult(payload=self._handle_bridge_exception(exc))

        # 5. Poll with frame-0 false-pause protection & wall-clock safeguard
        start_wall = time.monotonic()
        wall_timeout_sec = max(max_sec + self.wall_timeout_buffer_sec, 1.5)
        wall_deadline = start_wall + wall_timeout_sec

        saw_running = False
        stop_reason = "wall_timeout"
        autopause_seen_wall: float | None = None
        last_polled_state: dict[str, Any] = state_before

        while True:
            try:
                st = self.bridge.get_state(include_fov=True)
            except Exception as exc:
                return ObservationResult(payload=self._handle_bridge_exception(exc))

            last_polled_state = st
            if self.exploration is not None:
                self.exploration.update(st)

            m = st.get("mission") or {}
            cur_paused = bool(m.get("is_paused", False))
            cur_time_ms = int(m.get("game_time_ms", 0))
            cur_ended = bool(m.get("mission_ended", False))
            cur_lap = st.get("last_auto_pause") or {}

            new_autopause = bool(cur_lap.get("triggered", False)) and (
                int(cur_lap.get("tick", 0)) != base_lap_tick
                or int(cur_lap.get("game_time_ms", 0)) != base_lap_time
                or (not base_lap_triggered)
                or str(cur_lap.get("reason", "")) != base_lap_reason
            )

            if cur_ended:
                if cur_time_ms > base_game_time_ms or not cur_paused:
                    saw_running = True
                stop_reason = "mission_ended"
                break

            if (not cur_paused) or (cur_time_ms > base_game_time_ms):
                saw_running = True

            if new_autopause:
                saw_running = True
                if autopause_seen_wall is None:
                    autopause_seen_wall = time.monotonic()
                if cur_paused:
                    stop_reason = str(cur_lap.get("reason", "")) or "auto_pause"
                    break
                # Wait briefly for loopback Pause(true) to take effect so we return frozen state
                if time.monotonic() - autopause_seen_wall >= 1.5:
                    stop_reason = str(cur_lap.get("reason", "")) or "auto_pause_unconfirmed_pause"
                    exec_warnings.append("Auto-pause triggered but is_paused did not flip to true within 1.5s.")
                    break

            if saw_running and cur_paused:
                stop_reason = str(cur_lap.get("reason", "")) if new_autopause else "paused"
                break

            now = time.monotonic()
            if (not saw_running) and cur_paused and (not new_autopause):
                # Still inside 1-2 frame loopback sync window; guard against permanently stuck pause
                if now - start_wall >= self.resume_grace_sec:
                    stop_reason = "resume_did_not_start"
                    exec_warnings.append(
                        f"Game remained paused at t={cur_time_ms}ms after {self.resume_grace_sec:.1f}s "
                        "(check tutorial prompts or in-game modal dialogs)."
                    )
                    break

            if now >= wall_deadline:
                stop_reason = "wall_timeout"
                exec_warnings.append(
                    f"Wall-clock timeout ({wall_timeout_sec:.1f}s) reached before auto-pause; requesting pause."
                )
                if not cur_paused:
                    try:
                        self.bridge.set_pause(paused=True)
                        self.bridge.wait_pause_state(True, timeout_sec=1.0, poll_interval=self.poll_interval_sec)
                    except Exception as exc:
                        exec_warnings.append(f"Best-effort re-pause after timeout failed: {exc}")
                break

            time.sleep(self.poll_interval_sec)

        # Clear pre-execution compiled plan overlay now that execution advanced
        self._last_compiled_orders = []

        end_time_ms = int((last_polled_state.get("mission") or {}).get("game_time_ms", base_game_time_ms))
        exec_meta: dict[str, Any] = {
            "gocode": norm_gocode,
            "max_seconds": max_sec,
            "pause_on": [k for k, v in pause_events.items() if v],
            "start_game_time_ms": base_game_time_ms,
            "end_game_time_ms": end_time_ms,
            "elapsed_game_ms": max(0, end_time_ms - base_game_time_ms),
            "saw_running": saw_running,
            "stop_reason": stop_reason,
        }
        if exec_warnings:
            exec_meta["warnings"] = exec_warnings

        # 6. Refresh geometry (catches breached doors / blown walls) & return fresh observe() delta
        return self.observe(
            include_tactical_map=include_tactical_map,
            _force_refresh_geometry=True,
            _execution_meta=exec_meta,
        )
