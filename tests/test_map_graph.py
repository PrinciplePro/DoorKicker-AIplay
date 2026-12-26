"""Offline unit tests for MapGraph room segmentation, portals, refresh, and ExplorationTracker."""

from __future__ import annotations

import unittest

from tactics.map_graph import ExplorationTracker, MapGraph
from tests.fixtures import build_multiroom_house, build_uniform_corridor_map


class TestMapGraph(unittest.TestCase):
    def test_coordinate_roundtrip_matches_engine_convention(self) -> None:
        geom, state = build_multiroom_house()
        mg = MapGraph(geom, state)
        # Origin cell (0,0) on 64x48 (ox=32, oz=24) -> (-7.875, -5.875)
        self.assertEqual(mg.cell_to_world(0, 0), (-7.875, -5.875))
        self.assertEqual(mg.world_to_cell(-7.875, -5.875), (0, 0))
        self.assertEqual(mg.world_to_cell(0.0, 0.0), (32, 24))

    def test_room_segmentation_doors_and_open_archway(self) -> None:
        geom, state = build_multiroom_house()
        mg = MapGraph(geom, state)

        # Must split into 4 distinct rooms: NW (entry), NE (via archway), SW (via D101), SE (via D102/D103).
        self.assertEqual(len(mg.rooms), 4, f"Expected 4 rooms, got {list(mg.rooms.keys())}")

        # Verify open archway A0 was detected between NW and NE rooms
        archways = [p for p in mg.portals.values() if p.kind == "archway"]
        self.assertEqual(len(archways), 1)
        self.assertIsNotNone(archways[0].room_a)
        self.assertIsNotNone(archways[0].room_b)
        self.assertNotEqual(archways[0].room_a, archways[0].room_b)

        # Verify doors D101, D102, D103 all link two distinct rooms
        for did in (101, 102, 103):
            door = mg.door_by_entity_id(did)
            self.assertIsNotNone(door)
            assert door is not None
            self.assertIsNotNone(door.room_a)
            self.assertIsNotNone(door.room_b)
            self.assertNotEqual(door.room_a, door.room_b)

        # Verify locked flag on D102 and shortest_room_path respects include_locked
        d101 = mg.door_by_entity_id(101)
        d102 = mg.door_by_entity_id(102)
        assert d101 is not None and d102 is not None
        self.assertFalse(d101.locked)
        self.assertTrue(d102.locked)

        nw_room = mg.room_at(-4.5, -2.5)
        se_room = mg.room_at(4.0, 3.0)
        assert nw_room is not None and se_room is not None
        # Unlocked path from NW -> SE must go via archway -> NE -> D103 (not locked D102)
        unlocked_route = mg.shortest_room_path(nw_room, se_room, include_locked=False)
        self.assertIsNotNone(unlocked_route)
        assert unlocked_route is not None
        self.assertTrue(all(not portal.locked for _r, portal in unlocked_route))

    def test_uniform_corridor_not_over_fragmented(self) -> None:
        geom = build_uniform_corridor_map()
        mg = MapGraph(geom)
        # Exactly 2 rooms: the uniform corridor + the room behind D301 (no spurious corridor splits!)
        self.assertEqual(len(mg.rooms), 2)

    def test_refresh_preserves_door_frame_when_door_swings_open(self) -> None:
        geom_closed, state_closed = build_multiroom_house(door_main_opened=False)
        mg = MapGraph(geom_closed, state_closed)
        d101_before = mg.door_by_entity_id(101)
        assert d101_before is not None
        orig_center = d101_before.center

        # Open D101 (its entity pos/AABB swings away ~170 degrees, just like live DK2 Door #212!)
        geom_open, state_open = build_multiroom_house(door_main_opened=True)
        mg.refresh(geom_open, state_open)
        d101_after = mg.door_by_entity_id(101)
        assert d101_after is not None

        self.assertTrue(d101_after.opened)
        # Portal anchor MUST remain at original doorway frame center, keeping rooms split cleanly!
        self.assertEqual(d101_after.center, orig_center)
        self.assertEqual(len(mg.rooms), 4)
        self.assertNotEqual(d101_after.room_a, d101_after.room_b)

    def test_refresh_detects_new_breached_wall_opening(self) -> None:
        geom_intact, state_intact = build_multiroom_house(breach_north_wall=False)
        mg = MapGraph(geom_intact, state_intact)
        arch_before = len([p for p in mg.portals.values() if p.kind == "archway"])
        self.assertEqual(arch_before, 1)

        # Blow a 1.0m breach through the wall between NW and SW rooms -> refresh detects new archway!
        geom_breached, state_breached = build_multiroom_house(breach_north_wall=True)
        mg.refresh(geom_breached, state_breached)
        arch_after = [p for p in mg.portals.values() if p.kind == "archway"]
        self.assertEqual(len(arch_after), 2)
        self.assertEqual(len(mg.rooms), 4)

    def test_fair_exploration_tracker_accumulates_friendly_fov_only(self) -> None:
        geom, state = build_multiroom_house()
        mg = MapGraph(geom, state)
        tracker = ExplorationTracker(mg)

        nw_room = mg.room_at(-4.5, -2.5)
        sw_room = mg.room_at(-4.5, 3.0)
        assert nw_room is not None and sw_room is not None

        # Before update: everything unexplored
        self.assertEqual(tracker.room_status(nw_room)["status"], "unexplored")
        self.assertEqual(tracker.room_status(sw_room)["status"], "unexplored")

        # Update with NW FOV polygon -> NW becomes cleared_visual, SW stays unexplored (even though enemy exists!)
        res = tracker.update(state)
        self.assertGreater(res["newly_seen_cells"], 100)
        nw_stat = tracker.room_status(nw_room)
        sw_stat = tracker.room_status(sw_room)
        self.assertEqual(nw_stat["status"], "cleared_visual")
        self.assertGreater(nw_stat["coverage"], 0.85)
        self.assertEqual(sw_stat["status"], "unexplored")
        self.assertTrue(len(sw_stat["blind_spots"]) >= 1)

        # Partial peek into SW room transitions it to "partial"
        state_peek = {
            "troopers": [
                {
                    "id": 400,
                    "health": 100.0,
                    "pos": [-4.0, 0.0, 0.2],
                    "fov_polygon": [[-5.0, 0.0], [-2.5, 0.0], [-2.5, 2.5], [-5.0, 2.5]],
                }
            ]
        }
        tracker.update(state_peek)
        sw_after = tracker.room_status(sw_room)
        self.assertEqual(sw_after["status"], "partial")
        self.assertGreater(sw_after["coverage"], 0.05)
        self.assertLess(sw_after["coverage"], 0.85)
        self.assertTrue(len(sw_after["blind_spots"]) >= 1)


if __name__ == "__main__":
    unittest.main()
