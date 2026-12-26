"""Offline unit tests for A* pathfinding, narrow-door safety, door stacking, DDA, and pie-slicing."""

from __future__ import annotations

import math
import unittest

from tactics.geometry import (
    MAX_ENGINE_INTERACT_DIST,
    cast_ray_dda,
    compute_door_stack,
    compute_entry_destination,
    find_path,
    generate_pie_lookats,
    has_line_of_sight,
)
from tactics.map_graph import COL_BLOCK_WALK, ExplorationTracker, MapGraph
from tests.fixtures import build_multiroom_house, build_uniform_corridor_map


class TestGeometry(unittest.TestCase):
    def setUp(self) -> None:
        self.geom, self.state = build_multiroom_house()
        self.mg = MapGraph(self.geom, self.state)

    def test_dda_raycast_wall_hit_and_door_ignore(self) -> None:
        d101 = self.mg.door_by_entity_id(101)
        assert d101 is not None
        north_pt = (d101.center[0], d101.center[1] - 1.5)
        south_pt = (d101.center[0], d101.center[1] + 1.5)

        # Closed D101 blocks vision
        self.assertFalse(has_line_of_sight(self.mg, north_pt, south_pt))
        hit = cast_ray_dda(self.mg, north_pt, (0.0, 1.0), max_dist=10.0)
        self.assertTrue(hit.hit)
        self.assertLess(hit.distance, 1.8)

        # Ignoring D101 opens LOS through doorway
        self.assertTrue(has_line_of_sight(self.mg, north_pt, south_pt, ignore_door_ids={101}))

    def test_astar_closed_door_blocked_vs_passable_door_ids(self) -> None:
        start = (-4.5, -2.5)  # NW entry room
        goal = (-4.0, 2.5)  # SW target room behind closed D101

        # Without passable_door_ids, SW room is isolated (D101 closed, D102 closed, D103 closed)
        res_blocked = find_path(self.mg, start, goal, passable_door_ids=None)
        self.assertFalse(res_blocked.reachable)

        # With passable_door_ids={101}, A* routes smoothly through D101!
        res_open = find_path(self.mg, start, goal, passable_door_ids={101})
        self.assertTrue(res_open.reachable)
        self.assertIn(101, res_open.used_passable_doors)
        self.assertGreater(len(res_open.points), 4)

        # Consecutive resampled waypoints must respect <= 0.50m spacing
        for i in range(1, len(res_open.points)):
            seg = math.hypot(
                res_open.points[i][0] - res_open.points[i - 1][0],
                res_open.points[i][1] - res_open.points[i - 1][1],
            )
            self.assertLessEqual(seg, 0.51)

    def test_narrow_075m_door_not_sealed_by_clearance_inflation(self) -> None:
        # Door D103 is only 0.75m (3 cells) wide between NE and SE rooms.
        # Hard 1-cell inflation would reduce it to 1 cell or seal it; soft portal penalty MUST traverse cleanly!
        ne_pt = (3.5, -2.5)
        se_pt = (3.5, 2.5)
        res = find_path(self.mg, ne_pt, se_pt, passable_door_ids={103})
        self.assertTrue(res.reachable, "Narrow 0.75m door D103 must NOT be sealed off by A* wall clearance.")
        # Every point outside door D103 must be walkable
        d103 = self.mg.door_by_entity_id(103)
        assert d103 is not None
        door_mask = self.mg.door_cells_mask(d103, normal_half_thickness=0.45, tangent_inset=0.0)
        for px, pz in res.points:
            cx, cz = self.mg.world_to_cell(px, pz)
            if not door_mask[cz, cx]:
                self.assertEqual(int(self.mg.cells[cz, cx]) & COL_BLOCK_WALK, 0)

    def test_door_stack_avoids_fatal_funnel_and_respects_248m_limit(self) -> None:
        from_pos = (-4.5, -2.5)  # North of D101
        opts = compute_door_stack(self.mg, 101, from_pos, side="auto")
        self.assertGreaterEqual(len(opts), 2)  # Both left and right stack options available in wide NW room
        sides = {o.side for o in opts}
        self.assertEqual(sides, {"left", "right"})

        best = opts[0]
        self.assertLessEqual(best.door_dist, MAX_ENGINE_INTERACT_DIST)
        self.assertTrue(best.avoids_fatal_funnel)
        self.assertTrue(self.mg.is_walkable_world(*best.pos))

        # Check left/right handedness when facing south (0, +1):
        # Trooper's left is East (+X), right is West (-X).
        d101 = self.mg.door_by_entity_id(101)
        assert d101 is not None
        left_opt = next(o for o in opts if o.side == "left")
        right_opt = next(o for o in opts if o.side == "right")
        self.assertGreater(left_opt.pos[0], d101.center[0])
        self.assertLess(right_opt.pos[0], d101.center[0])

    def test_door_stack_graceful_fallback_in_corridor(self) -> None:
        mg_corr = MapGraph(build_uniform_corridor_map())
        opts = compute_door_stack(mg_corr, 301, (-1.0, 0.0), side="auto")
        self.assertGreaterEqual(len(opts), 1)
        self.assertLessEqual(opts[0].door_dist, MAX_ENGINE_INTERACT_DIST)

    def test_compute_entry_destination_and_pie_lookats(self) -> None:
        tracker = ExplorationTracker(self.mg)
        tracker.update(self.state)

        from_pos = (-4.5, -1.5)
        dest_res = compute_entry_destination(self.mg, 101, from_pos, entry_direction="right", exploration=tracker)
        self.assertIsNotNone(dest_res)
        assert dest_res is not None
        dest_pt, chosen_dir = dest_res
        self.assertEqual(chosen_dir, "right")
        d101 = self.mg.door_by_entity_id(101)
        assert d101 is not None
        # Going south (+Z), right is West (< center.x) and inside target room (> center.z)
        self.assertGreater(dest_pt[1], d101.center[1])
        self.assertLess(dest_pt[0], d101.center[0])

        path = find_path(self.mg, from_pos, dest_pt, passable_door_ids={101})
        self.assertTrue(path.reachable)

        lookats = generate_pie_lookats(
            self.mg,
            path.points,
            exploration=tracker,
            focus_portals={"D101"},
            ignore_door_ids={101},
        )
        self.assertGreaterEqual(len(lookats), 1)
        self.assertLessEqual(len(lookats), 8)
        for lp in lookats:
            self.assertAlmostEqual(math.hypot(lp.direction[0], lp.direction[1]), 1.0, places=2)

    def test_pie_lookats_avoids_teammate_line_of_fire(self) -> None:
        # Walk east through NW room toward archway, with a teammate directly east blocking that sightline
        path_pts = [(-6.0, -3.0), (-5.0, -3.0), (-4.0, -3.0)]
        mate_directly_ahead = [(-2.5, -3.0)]
        lookats = generate_pie_lookats(
            self.mg,
            path_pts,
            teammate_positions=mate_directly_ahead,
            focus_portals=set(),
        )
        self.assertGreaterEqual(len(lookats), 1)
        # Should pick a clear alternative direction rather than flagging teammate directly ahead
        end_lp = lookats[-1]
        self.assertFalse(end_lp.friendly_warning)


if __name__ == "__main__":
    unittest.main()
