"""HTTP JSON client and offline snapshot recorder for dk2_ai_bridge (127.0.0.1:18765).

Covers all Phase 1B bridge endpoints with ActionWP/path loopback readback verification
and offline (state, geometry) JSON snapshot persistence.
"""

from __future__ import annotations

import json
import time
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx


class BridgeError(RuntimeError):
    """Raised when dk2_ai_bridge returns a non-2xx or ok=false response."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        error_code: str | None = None,
        payload: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.error_code = error_code
        self.payload = payload or {}


@dataclass
class Snapshot:
    """Offline pair of fair Client-side /state and /geometry payloads."""

    state: dict[str, Any]
    geometry: dict[str, Any]
    health: dict[str, Any] | None = None
    recorded_at: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "recorded_at": self.recorded_at or datetime.now(timezone.utc).isoformat(),
            "health": self.health,
            "state": self.state,
            "geometry": self.geometry,
        }

    def save(self, path: str | Path) -> Path:
        out = Path(path)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(self.to_dict(), indent=2, ensure_ascii=False), encoding="utf-8")
        return out

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Snapshot:
        if "state" not in data or "geometry" not in data:
            raise ValueError("Snapshot JSON must contain both 'state' and 'geometry' keys.")
        return cls(
            state=data["state"],
            geometry=data["geometry"],
            health=data.get("health"),
            recorded_at=data.get("recorded_at"),
        )

    @classmethod
    def load(cls, path: str | Path) -> Snapshot:
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
        return cls.from_dict(raw)


def _normalize_gocode(code: str | int) -> str:
    if isinstance(code, int):
        mapping = {0: "NONE", 1: "A", 2: "B", 3: "C", 4: "D", 5: "WAIT_FOR_CLEAR", 6: "WAIT_IN_PLACE"}
        return mapping.get(code, str(code))
    s = str(code).strip().upper()
    if s.startswith("GOCODE_"):
        s = s[7:]
    aliases = {"ALPHA": "A", "BRAVO": "B", "CHARLIE": "C", "DELTA": "D", "1": "A", "2": "B", "3": "C", "4": "D"}
    return aliases.get(s, s)


class BridgeClient:
    """Synchronous HTTP client for dk2_ai_bridge v0.2.0-phase1b."""

    def __init__(
        self,
        base_url: str = "http://127.0.0.1:18765",
        *,
        timeout: float = 3.0,
        client: httpx.Client | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self._owns_client = client is None
        self._client = client if client is not None else httpx.Client(timeout=timeout)

    def __enter__(self) -> BridgeClient:
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()

    def close(self) -> None:
        if self._owns_client:
            self._client.close()

    def _request_json(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        url = f"{self.base_url}{path}"
        resp = self._client.request(
            method,
            url,
            params=params,
            json=json_body,
            timeout=timeout if timeout is not None else self.timeout,
        )
        try:
            data = resp.json()
        except Exception as exc:
            raise BridgeError(
                f"{method} {path} returned non-JSON HTTP {resp.status_code}: {resp.text[:200]}",
                status_code=resp.status_code,
            ) from exc

        if resp.status_code >= 400 or (isinstance(data, dict) and data.get("ok") is False):
            err_code = data.get("error") if isinstance(data, dict) else None
            detail = data.get("detail") if isinstance(data, dict) else None
            msg = f"{method} {path} failed (HTTP {resp.status_code}, error={err_code})"
            if detail:
                msg += f": {detail}"
            raise BridgeError(
                msg,
                status_code=resp.status_code,
                error_code=str(err_code) if err_code is not None else None,
                payload=data if isinstance(data, dict) else {},
            )
        return data

    # ------------------------------------------------------------------
    # Read-only endpoints
    # ------------------------------------------------------------------

    def health(self) -> dict[str, Any]:
        return self._request_json("GET", "/health")

    def get_state(self, *, include_fov: bool = True) -> dict[str, Any]:
        params = {"include_fov": "1"} if include_fov else None
        return self._request_json("GET", "/state", params=params)

    def get_geometry(self) -> dict[str, Any]:
        return self._request_json("GET", "/geometry")

    def capture_snapshot(self, *, include_fov: bool = True, include_health: bool = True) -> Snapshot:
        health_data = self.health() if include_health else None
        geom = self.get_geometry()
        state = self.get_state(include_fov=include_fov)
        return Snapshot(
            state=state,
            geometry=geom,
            health=health_data,
            recorded_at=datetime.now(timezone.utc).isoformat(),
        )

    def wait_for_health(self, timeout_sec: float = 15.0, poll_interval: float = 0.5) -> dict[str, Any]:
        deadline = time.monotonic() + timeout_sec
        last_err: str | None = None
        while time.monotonic() < deadline:
            try:
                return self.health()
            except Exception as exc:
                last_err = str(exc)
            time.sleep(poll_interval)
        raise BridgeError(f"Bridge /health unreachable after {timeout_sec:.1f}s (last error: {last_err})")

    def wait_for_mission(self, timeout_sec: float = 60.0, poll_interval: float = 0.5) -> dict[str, Any]:
        deadline = time.monotonic() + timeout_sec
        while time.monotonic() < deadline:
            data = self.health()
            if (
                bool(data.get("in_mission"))
                and not bool(data.get("is_deploying"))
                and not bool(data.get("unpause_blocked_by_tutorial"))
            ):
                return data
            time.sleep(poll_interval)
        raise BridgeError(f"Timed out after {timeout_sec:.1f}s waiting for an active unlocked mission.")

    # ------------------------------------------------------------------
    # Pause & ROE control
    # ------------------------------------------------------------------

    def set_pause(
        self,
        paused: bool | None = None,
        *,
        auto_pause_on_new_enemy: bool | None = None,
        reset_seen_enemies: bool | None = None,
        auto_pause_events: dict[str, bool] | None = None,
        max_run_ms: int | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {}
        if paused is not None:
            payload["paused"] = bool(paused)
        if auto_pause_on_new_enemy is not None:
            payload["auto_pause_on_new_enemy"] = bool(auto_pause_on_new_enemy)
        if reset_seen_enemies is not None:
            payload["reset_seen_enemies"] = bool(reset_seen_enemies)
        if auto_pause_events is not None:
            payload["auto_pause_events"] = {k: bool(v) for k, v in auto_pause_events.items()}
        if max_run_ms is not None:
            payload["max_run_ms"] = int(max_run_ms)
        return self._request_json("POST", "/control/pause", json_body=payload)

    def wait_pause_state(
        self,
        expected_paused: bool,
        *,
        timeout_sec: float = 2.0,
        poll_interval: float = 0.06,
    ) -> bool:
        deadline = time.monotonic() + timeout_sec
        while time.monotonic() < deadline:
            st = self.get_state(include_fov=False)
            if bool(st.get("mission", {}).get("is_paused")) == expected_paused:
                return True
            time.sleep(poll_interval)
        return False

    def set_roe(
        self,
        *,
        silent: bool | None = None,
        always_wait: bool | None = None,
        trooper_id: int | None = None,
        toggle_silent: bool | None = None,
        allow_shoot: bool | None = None,
        verify_sync: bool = True,
        sync_timeout_sec: float = 0.6,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {}
        if silent is not None:
            payload["silent"] = bool(silent)
        if always_wait is not None:
            payload["always_wait"] = bool(always_wait)
        if trooper_id is not None:
            payload["trooper_id"] = int(trooper_id)
        if toggle_silent is not None:
            payload["toggle_silent"] = bool(toggle_silent)
        if allow_shoot is not None:
            payload["allow_shoot"] = bool(allow_shoot)
        resp = self._request_json("POST", "/control/roe", json_body=payload)

        if verify_sync and (silent is not None or always_wait is not None):
            synced = False
            deadline = time.monotonic() + sync_timeout_sec
            while time.monotonic() < deadline:
                st = self.get_state(include_fov=False)
                troopers = [t for t in st.get("troopers", []) if t.get("playable")]
                if trooper_id is not None:
                    troopers = [t for t in troopers if int(t["id"]) == trooper_id]
                if troopers and all(
                    (silent is None or bool(t.get("roe", {}).get("silent")) == silent)
                    and (always_wait is None or bool(t.get("roe", {}).get("always_wait")) == always_wait)
                    for t in troopers
                ):
                    synced = True
                    break
                time.sleep(0.04)
            resp["synced"] = synced
        return resp

    # ------------------------------------------------------------------
    # Path, ActionWP, and Go-Code injection with readback confirmation
    # ------------------------------------------------------------------

    @staticmethod
    def _find_trooper_in_state(state: dict[str, Any], trooper_id: int) -> dict[str, Any] | None:
        for tr in state.get("troopers", []):
            if int(tr.get("id", -1)) == trooper_id:
                return tr
        return None

    def set_path(
        self,
        trooper_id: int,
        points: Sequence[Sequence[float]],
        *,
        auto_actions: bool = False,
        readback: bool = True,
        readback_timeout_sec: float = 0.5,
    ) -> dict[str, Any]:
        formatted = [[round(float(p[0]), 4), round(float(p[1]), 4)] for p in points]
        resp = self._request_json(
            "POST",
            f"/trooper/{int(trooper_id)}/path",
            json_body={"points": formatted, "auto_actions": bool(auto_actions)},
        )
        expected_count = int(resp.get("waypoint_count", 0))
        if not readback:
            return resp

        deadline = time.monotonic() + readback_timeout_sec
        latest_points: list[tuple[float, float]] = []
        synced = False
        while time.monotonic() < deadline:
            st = self.get_state(include_fov=False)
            tr = self._find_trooper_in_state(st, int(trooper_id))
            if tr is not None:
                raw_pts = tr.get("path_points", [])
                latest_points = [(float(pt[0]), float(pt[1])) for pt in raw_pts]
                if len(latest_points) == expected_count:
                    synced = True
                    break
            time.sleep(0.03)
        resp["synced"] = synced
        resp["path_points"] = latest_points
        return resp

    def clear_path(self, trooper_id: int, *, readback: bool = True) -> dict[str, Any]:
        return self.set_path(trooper_id, [], auto_actions=False, readback=readback)

    def add_action(
        self,
        trooper_id: int,
        action_type: str | int,
        *,
        wp_index: int | None = None,
        pos: Sequence[float] | None = None,
        direction: Sequence[float] | None = None,
        v1: Sequence[float] | None = None,
        v2_x: float | None = None,
        target_id: int | None = None,
        inventory_slot: str | int | None = None,
        gocode: str | int | None = None,
        flags: int | None = None,
        verify_sync: bool = True,
        sync_timeout_sec: float = 0.5,
        known_action_ids: set[int] | None = None,
    ) -> dict[str, Any]:
        tid = int(trooper_id)
        prev_ids: set[int] | None = set(known_action_ids) if known_action_ids is not None else None
        if verify_sync and prev_ids is None:
            st_before = self.get_state(include_fov=False)
            tr_before = self._find_trooper_in_state(st_before, tid)
            prev_ids = {int(a["id"]) for a in (tr_before.get("action_waypoints", []) if tr_before else [])}

        payload: dict[str, Any] = {"type": action_type}
        if wp_index is not None:
            payload["wp_index"] = int(wp_index)
        if pos is not None:
            payload["pos"] = [round(float(pos[0]), 4), round(float(pos[1]), 4)]
        if direction is not None:
            payload["direction"] = [round(float(direction[0]), 4), round(float(direction[1]), 4)]
        if v1 is not None:
            payload["v1"] = [round(float(v1[0]), 4), round(float(v1[1]), 4)]
        if v2_x is not None:
            payload["v2_x"] = round(float(v2_x), 4)
        if target_id is not None:
            payload["target_id"] = int(target_id)
        if inventory_slot is not None:
            payload["inventory_slot"] = inventory_slot
        if gocode is not None:
            payload["gocode"] = _normalize_gocode(gocode) if isinstance(gocode, str) else int(gocode)
        if flags is not None:
            payload["flags"] = int(flags)

        resp = self._request_json("POST", f"/trooper/{tid}/action", json_body=payload)
        if not verify_sync:
            return resp

        sent = resp.get("sent_action", {})
        expected_type_name = str(sent.get("type_name", "")).upper()
        expected_wp_idx = sent.get("wp_index")
        expected_target = int(sent.get("target_id", 0))
        expected_gocode = str(sent.get("gocode_name", "")).upper()

        deadline = time.monotonic() + sync_timeout_sec
        matched: dict[str, Any] | None = None
        latest_actions: list[dict[str, Any]] = []
        while time.monotonic() < deadline:
            st = self.get_state(include_fov=False)
            tr = self._find_trooper_in_state(st, tid)
            if tr is not None:
                latest_actions = list(tr.get("action_waypoints", []))
                # Prefer a brand-new ActionWP ID matching the requested signature.
                for act in latest_actions:
                    aid = int(act.get("id", -1))
                    if prev_ids is not None and aid in prev_ids:
                        continue
                    if expected_type_name and str(act.get("type_name", "")).upper() != expected_type_name:
                        continue
                    if expected_target and int(act.get("target_id", 0)) != expected_target:
                        continue
                    if expected_gocode and expected_gocode != "NONE" and str(act.get("gocode_name", "")).upper() != expected_gocode:
                        continue
                    matched = act
                    break
                if matched is not None:
                    break
                # Fallback: if server coalesced an action onto an existing waypoint index, match exact tuple.
                for act in latest_actions:
                    if (
                        expected_type_name
                        and str(act.get("type_name", "")).upper() == expected_type_name
                        and expected_wp_idx is not None
                        and int(act.get("wp_index", -999)) == int(expected_wp_idx)
                        and int(act.get("target_id", 0)) == expected_target
                    ):
                        matched = act
                        break
                if matched is not None:
                    break
            time.sleep(0.04)

        resp["synced"] = matched is not None
        resp["synced_action"] = matched
        resp["action_waypoints"] = latest_actions
        return resp

    def execute_gocode(self, code: str | int) -> dict[str, Any]:
        norm = _normalize_gocode(code)
        return self._request_json("POST", f"/gocode/{norm}")
