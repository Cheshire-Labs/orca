"""The routes a plate can take given which way round it is.

Each lab here is a few positions one arm reaches, written as the gripper sides it is taught at each. Every pair
of positions an arm reaches is one move apart, as the system map wires them.
"""

from collections.abc import Iterable, Mapping, Sequence

from cheshire_drivers.plate_side import PlateOrientation, PlateSide

from orca.resource_models.jaw_widths import EVERY_GRIP_HAS_A_WIDTH, JawWidths
from orca.system.plate_routes import ArmReach, PlateRoutes, PutDown, Reach, UnreachableDevice, no_regrip_pad_on_the_way

REFERENCE, TURNED = PlateOrientation(), PlateOrientation(turned=True)
COLUMN_1, COLUMN_LAST, ROW_LAST = PlateSide.COLUMN_1, PlateSide.COLUMN_LAST, PlateSide.ROW_LAST
HELD_BY_COLUMN_1, HELD_BY_COLUMN_LAST = PlateOrientation.in_a_gripper(COLUMN_1), PlateOrientation.in_a_gripper(COLUMN_LAST)
REFERENCE_ONLY = False
PAD = True


class Lab:
    """A lab as the route search sees it."""

    def __init__(
        self,
        arms: Mapping[str, Mapping[str, Sequence[PlateSide]]],
        allowed: Mapping[str, bool],
        *,
        regrip_pads: Iterable[str] = (),
        devices: Mapping[str, str] | None = None,
    ) -> None:
        self._arms = arms
        self._allowed = allowed
        self._regrip_pads = set(regrip_pads)
        self._devices = dict(devices or {})

    def positions(self) -> Iterable[str]:
        return list(self._allowed)

    def moves_from(self, position_id: str) -> Iterable[tuple[str, str]]:
        return [
            (other, arm)
            for arm, reaches in self._arms.items() if position_id in reaches
            for other in reaches if other != position_id
        ]

    def gripper_sides(self, mover_name: str, position_id: str) -> Sequence[PlateSide]:
        return self._arms[mover_name][position_id]

    def allows_turned(self, position_id: str) -> bool:
        return self._allowed[position_id]

    def may_regrip_at(self, position_id: str) -> bool:
        return position_id in self._regrip_pads

    def device_of(self, position_id: str) -> str | None:
        return self._devices.get(position_id)


def _positions(routes: PlateRoutes, orientation: PlateOrientation, source: str, target: str) -> list[tuple[str, ...]]:
    return [route.positions for route in routes.routes(orientation, source, target, widths=EVERY_GRIP_HAS_A_WIDTH)]


def _orientation_after(orientation: PlateOrientation, moves: Sequence[Reach]) -> PlateOrientation:
    """Which way round the plate sits after ``moves``. A put-down starts with the plate already in the jaws."""
    for move in moves:
        held_in = orientation if isinstance(move, PutDown) else orientation.picked_through(move.pick_through)
        orientation = held_in.placed_through(move.place_through)
    return orientation


class TestALabWithEveryGripperAtOneSide:
    """What every lab is before anyone teaches a second gripper side: routes are the plain shortest ones."""

    lab = Lab(
        {"arm": {"hotel": [COLUMN_1], "pad": [COLUMN_1], "flex": [COLUMN_1]}},
        {"hotel": REFERENCE_ONLY, "pad": PAD, "flex": REFERENCE_ONLY},
        regrip_pads=["pad"],
    )

    def test_a_plate_goes_straight_to_its_target(self) -> None:
        assert _positions(PlateRoutes(self.lab), REFERENCE, "hotel", "flex") == [("hotel", "flex")]

    def test_the_one_move_goes_through_column_1_at_both_ends(self) -> None:
        [route] = PlateRoutes(self.lab).routes(REFERENCE, "hotel", "flex", widths=EVERY_GRIP_HAS_A_WIDTH)
        assert route.moves == (ArmReach(COLUMN_1, COLUMN_1),)

    def test_a_position_no_arm_reaches_has_no_route(self) -> None:
        lab = Lab({"arm": {"hotel": [COLUMN_1]}}, {"hotel": REFERENCE_ONLY, "island": REFERENCE_ONLY})
        assert PlateRoutes(lab).routes(REFERENCE, "hotel", "island", widths=EVERY_GRIP_HAS_A_WIDTH) == []


class TestADeviceTaughtFromTheOtherSide:
    """The hotel is taught at COLUMN_1 and the Flex at COLUMN_LAST, so a plate must be turned on the way."""

    grips = {"hotel": [COLUMN_1], "flex": [COLUMN_LAST], "plain_pad": [COLUMN_1], "regrip_pad": [COLUMN_1, COLUMN_LAST]}
    allowed = {"hotel": REFERENCE_ONLY, "flex": REFERENCE_ONLY, "plain_pad": PAD, "regrip_pad": PAD}
    lab = Lab({"arm": grips}, allowed, regrip_pads=["plain_pad", "regrip_pad"])

    def test_the_plate_cannot_go_straight_there(self) -> None:
        direct = [positions for positions in _positions(PlateRoutes(self.lab), REFERENCE, "hotel", "flex") if len(positions) == 2]
        assert direct == []

    def test_it_goes_by_way_of_the_pad_with_two_grips(self) -> None:
        assert _positions(PlateRoutes(self.lab), REFERENCE, "hotel", "flex") == [("hotel", "regrip_pad", "flex")]

    def test_from_the_regrip_pad_it_goes_straight_there_through_the_other_teachpoint(self) -> None:
        [route] = PlateRoutes(self.lab).routes(REFERENCE, "regrip_pad", "flex", widths=EVERY_GRIP_HAS_A_WIDTH)
        assert route.positions == ("regrip_pad", "flex")
        assert route.moves == (ArmReach(pick_through=COLUMN_LAST, place_through=COLUMN_LAST),)

    def test_a_route_through_the_regrip_pad_gives_the_gripper_sides_of_both_moves(self) -> None:
        [route] = PlateRoutes(self.lab).routes(REFERENCE, "hotel", "flex", widths=EVERY_GRIP_HAS_A_WIDTH)
        first, second = route.moves
        assert isinstance(second, ArmReach) and second.pick_through is not first.place_through
        assert _orientation_after(REFERENCE, route.moves) == REFERENCE

    def test_a_plate_already_turned_on_a_pad_goes_straight_there(self) -> None:
        """A turned plate picked through COLUMN_1 is held by COLUMN_LAST, which is what the Flex teachpoint needs."""
        assert _positions(PlateRoutes(self.lab), TURNED, "plain_pad", "flex") == [("plain_pad", "flex")]

    def test_with_no_regrip_pad_there_is_no_route(self) -> None:
        lab = Lab(
            {"arm": {"hotel": [COLUMN_1], "flex": [COLUMN_LAST], "plain_pad": [COLUMN_1]}},
            {"hotel": REFERENCE_ONLY, "flex": REFERENCE_ONLY, "plain_pad": PAD},
            regrip_pads=["plain_pad"],
        )
        assert PlateRoutes(lab).routes(REFERENCE, "hotel", "flex", widths=EVERY_GRIP_HAS_A_WIDTH) == []

    def test_a_device_with_two_teachpoints_is_not_used_to_regrip(self) -> None:
        """Only a plate pad is a place to set a plate down just to pick it up differently."""
        lab = Lab(
            {"arm": {"hotel": [COLUMN_1], "flex": [COLUMN_LAST], "shaker": [COLUMN_1, COLUMN_LAST]}},
            {"hotel": REFERENCE_ONLY, "flex": REFERENCE_ONLY, "shaker": True},
        )
        assert PlateRoutes(lab).routes(REFERENCE, "hotel", "flex", widths=EVERY_GRIP_HAS_A_WIDTH) == []


class TestAPlateAlreadyInTheJaws:
    """The arm holds a plate. The route starts in its gripper with putting the plate down."""

    lab = TestADeviceTaughtFromTheOtherSide.lab

    def test_a_plate_held_the_wrong_way_is_put_down_on_the_regrip_pad_and_regripped(self) -> None:
        [route] = PlateRoutes(self.lab).routes_from_the_jaws(HELD_BY_COLUMN_1, "arm", "arm/gripper", "hotel", "flex", widths=EVERY_GRIP_HAS_A_WIDTH)
        assert route.positions == ("arm/gripper", "regrip_pad", "flex")
        put_down, onward = route.moves
        assert isinstance(put_down, PutDown) and isinstance(onward, ArmReach)
        assert onward.pick_through is not put_down.place_through
        assert _orientation_after(HELD_BY_COLUMN_1, route.moves) == REFERENCE

    def test_a_plate_held_the_right_way_is_put_straight_down_on_its_target(self) -> None:
        [route] = PlateRoutes(self.lab).routes_from_the_jaws(HELD_BY_COLUMN_LAST, "arm", "arm/gripper", "hotel", "flex", widths=EVERY_GRIP_HAS_A_WIDTH)
        assert route.positions == ("arm/gripper", "flex")
        assert route.moves == (PutDown(place_through=COLUMN_LAST),)

    def test_with_nothing_saying_where_it_was_picked_from_it_is_still_routed(self) -> None:
        """What a restart leaves: the record has the plate in the jaws, and the arm no longer knows its pick."""
        routes = PlateRoutes(self.lab).routes_from_the_jaws(HELD_BY_COLUMN_1, "arm", "arm/gripper", None, "flex", widths=EVERY_GRIP_HAS_A_WIDTH)
        assert [route.positions for route in routes] == [("arm/gripper", "regrip_pad", "flex")]

    def test_a_put_down_counts_so_picking_up_through_another_side_is_a_regrip(self) -> None:
        """The pad has two teachpoints but is not a regrip pad, so the plate may not be turned there."""
        lab = Lab(
            {"arm": {"hotel": [COLUMN_1], "flex": [COLUMN_LAST], "plain_pad": [COLUMN_1, COLUMN_LAST]}},
            {"hotel": REFERENCE_ONLY, "flex": REFERENCE_ONLY, "plain_pad": PAD},
        )
        assert PlateRoutes(lab).routes_from_the_jaws(HELD_BY_COLUMN_1, "arm", "arm/gripper", "hotel", "flex", widths=EVERY_GRIP_HAS_A_WIDTH) == []

    def test_with_no_recorded_pick_a_target_past_another_devices_site_is_not_reached_by_position(self) -> None:
        """Set down on the reader's site, the plate may only stay on the reader, so the flex is not reached."""
        lab = Lab(
            {"arm": {"pad": [COLUMN_1], "reader/slot": [COLUMN_1]}, "arm_2": {"reader/slot": [COLUMN_1], "flex": [COLUMN_1]}},
            {"pad": PAD, "reader/slot": REFERENCE_ONLY, "flex": REFERENCE_ONLY},
            devices={"reader/slot": "reader", "flex": "flex"},
        )
        assert PlateRoutes(lab).positions_reached_from_the_jaws("arm", None) == {"pad", "reader/slot"}


class TestChoosingBetweenRoutes:
    def test_a_route_with_no_regrip_wins_over_a_shorter_one_with_a_regrip(self) -> None:
        """A second arm reaches the reader with a grip that fits, by a handoff that takes one more move."""
        lab = Lab(
            {
                "arm_1": {"hotel": [COLUMN_1], "regrip_pad": [COLUMN_1, COLUMN_LAST], "reader": [COLUMN_LAST], "handoff_1": [COLUMN_1]},
                "belt": {"handoff_1": [COLUMN_1], "handoff_2": [COLUMN_1]},
                "arm_2": {"handoff_2": [COLUMN_1], "reader": [COLUMN_1]},
            },
            {
                "hotel": REFERENCE_ONLY, "reader": REFERENCE_ONLY, "regrip_pad": PAD,
                "handoff_1": PAD, "handoff_2": PAD,
            },
            regrip_pads=["regrip_pad", "handoff_1", "handoff_2"],
        )
        assert _positions(PlateRoutes(lab), REFERENCE, "hotel", "reader") == [
            ("hotel", "handoff_1", "handoff_2", "reader"),
        ]

    def test_among_equal_routes_the_regrip_closest_to_the_target_comes_first(self) -> None:
        """Two arms meet at a handoff. Either arm can turn the plate at its own regrip pad."""
        lab = Lab(
            {
                "arm_1": {"hotel": [COLUMN_1], "near_pad": [COLUMN_1, COLUMN_LAST], "handoff": [COLUMN_1]},
                "arm_2": {"handoff": [COLUMN_1], "far_pad": [COLUMN_1, COLUMN_LAST], "flex": [COLUMN_LAST]},
            },
            {"hotel": REFERENCE_ONLY, "flex": REFERENCE_ONLY, "near_pad": PAD, "far_pad": PAD, "handoff": PAD},
            regrip_pads=["near_pad", "far_pad", "handoff"],
        )
        assert _positions(PlateRoutes(lab), REFERENCE, "hotel", "flex") == [
            ("hotel", "handoff", "far_pad", "flex"),
            ("hotel", "near_pad", "handoff", "flex"),
        ]

    def test_a_handoff_between_two_arms_is_not_a_regrip(self) -> None:
        """Each arm has its own teachpoint at the handoff, and their grips differ."""
        lab = Lab(
            {"arm_1": {"hotel": [COLUMN_1], "handoff": [COLUMN_1]}, "arm_2": {"handoff": [COLUMN_LAST], "flex": [COLUMN_LAST]}},
            {"hotel": REFERENCE_ONLY, "flex": REFERENCE_ONLY, "handoff": PAD},
        )
        assert _positions(PlateRoutes(lab), REFERENCE, "hotel", "flex") == [("hotel", "handoff", "flex")]


class TestLandscape:
    """A reader taught at ROW_LAST needs the plate held by a long side."""

    lab = Lab(
        {"arm": {"hotel": [COLUMN_1], "reader": [ROW_LAST], "portrait_pad": [COLUMN_1], "both_pad": [COLUMN_1, ROW_LAST]}},
        {"hotel": REFERENCE_ONLY, "reader": REFERENCE_ONLY, "portrait_pad": PAD, "both_pad": PAD},
        regrip_pads=["portrait_pad", "both_pad"],
    )

    def test_the_plate_changes_axis_at_the_pad_taught_on_both(self) -> None:
        assert _positions(PlateRoutes(self.lab), REFERENCE, "hotel", "reader") == [("hotel", "both_pad", "reader")]

    def test_a_plate_held_by_a_long_side_is_not_set_down_through_a_short_side_teachpoint(self) -> None:
        """It would sit a quarter turn off, which no site takes."""
        routes = PlateRoutes(self.lab).routes(REFERENCE, "reader", "portrait_pad", widths=EVERY_GRIP_HAS_A_WIDTH)
        assert [route.positions for route in routes] == [("reader", "both_pad", "portrait_pad")]

    def test_a_labware_with_no_length_has_no_step_through_a_row_side_teachpoint(self) -> None:
        """So a run never plans a regrip it cannot grip."""
        no_length_at_the_pad = JawWidths(frozenset({("arm", "both_pad")}))

        assert PlateRoutes(self.lab).routes(REFERENCE, "hotel", "reader", widths=no_length_at_the_pad) == []

    def test_a_labware_with_no_length_still_moves_by_its_column_sides(self) -> None:
        no_length_at_the_reader = JawWidths(frozenset({("arm", "reader")}))

        routes = PlateRoutes(self.lab).routes(REFERENCE, "hotel", "portrait_pad", widths=no_length_at_the_reader)

        assert [route.positions for route in routes] == [("hotel", "portrait_pad")]


class TestAPathChosenByPosition:
    """A parking path is chosen by position. The search says whether the plate can follow it."""

    lab = Lab(
        {"arm": {"reader": [ROW_LAST], "portrait_pad": [COLUMN_1], "both_pad": [COLUMN_1, ROW_LAST]}},
        {"reader": REFERENCE_ONLY, "portrait_pad": PAD, "both_pad": PAD},
        regrip_pads=["portrait_pad", "both_pad"],
    )

    def test_a_pad_the_plate_can_be_set_down_on_gives_the_reach_for_the_move(self) -> None:
        assert PlateRoutes(self.lab).reach_along(REFERENCE, ["reader", "both_pad"], widths=EVERY_GRIP_HAS_A_WIDTH) == ArmReach(ROW_LAST, ROW_LAST)

    def test_a_pad_taught_on_the_other_axis_gives_none(self) -> None:
        assert PlateRoutes(self.lab).reach_along(REFERENCE, ["reader", "portrait_pad"], widths=EVERY_GRIP_HAS_A_WIDTH) is None

    def test_a_path_that_needs_a_regrip_on_the_way_gives_none(self) -> None:
        assert PlateRoutes(self.lab).reach_along(REFERENCE, ["reader", "both_pad", "portrait_pad"], widths=EVERY_GRIP_HAS_A_WIDTH) is None

    def test_a_longer_path_gives_the_reach_of_its_first_move(self) -> None:
        lab = Lab(
            {"arm_1": {"hotel": [COLUMN_1], "handoff": [COLUMN_1]}, "arm_2": {"handoff": [COLUMN_LAST], "flex": [COLUMN_LAST]}},
            {"hotel": REFERENCE_ONLY, "flex": REFERENCE_ONLY, "handoff": PAD},
        )
        assert PlateRoutes(lab).reach_along(REFERENCE, ["hotel", "handoff", "flex"], widths=EVERY_GRIP_HAS_A_WIDTH) == ArmReach(COLUMN_1, COLUMN_1)


class TestTheLoadWarning:
    def test_a_lab_where_every_plate_can_reach_every_device_warns_of_nothing(self) -> None:
        assert PlateRoutes(TestALabWithEveryGripperAtOneSide.lab).unreachable_devices() == []

    def test_a_device_no_plate_can_reach_the_right_way_round_is_named_with_where_from(self) -> None:
        lab = Lab(
            {"arm": {"hotel/shelf_1": [COLUMN_1], "hotel/shelf_2": [COLUMN_1], "reader": [COLUMN_1], "flex/C2": [COLUMN_LAST]}},
            {
                "hotel/shelf_1": REFERENCE_ONLY, "hotel/shelf_2": REFERENCE_ONLY,
                "reader": REFERENCE_ONLY, "flex/C2": REFERENCE_ONLY,
            },
            devices={"hotel/shelf_1": "hotel", "hotel/shelf_2": "hotel", "flex/C2": "flex"},
        )
        assert PlateRoutes(lab).unreachable_devices() == [
            UnreachableDevice("flex", ("hotel", "reader")),
            UnreachableDevice("hotel", ("flex",)),
            UnreachableDevice("reader", ("flex",)),
        ]

    def test_a_regrip_pad_on_the_way_clears_the_warning(self) -> None:
        assert PlateRoutes(TestADeviceTaughtFromTheOtherSide.lab).unreachable_devices() == []


class TestADeviceSiteIsNeverAStopBetweenTwoOtherDevices:
    """The deck transit ban. A shorter route across another device's site must not hide the regrip route."""

    lab = Lab(
        {
            "arm_1": {"hotel": [COLUMN_1], "regrip_pad": [COLUMN_1, COLUMN_LAST], "reader": [COLUMN_LAST], "washer/site": [COLUMN_1]},
            "arm_2": {"washer/site": [COLUMN_1], "reader": [COLUMN_1]},
        },
        {"hotel": REFERENCE_ONLY, "reader": REFERENCE_ONLY, "regrip_pad": PAD, "washer/site": REFERENCE_ONLY},
        regrip_pads=["regrip_pad"],
        devices={"washer/site": "washer"},
    )

    def test_the_route_across_the_other_device_is_not_offered_and_the_regrip_route_is(self) -> None:
        assert _positions(PlateRoutes(self.lab), REFERENCE, "hotel", "reader") == [("hotel", "regrip_pad", "reader")]

    def test_a_route_may_end_on_a_device_site(self) -> None:
        assert _positions(PlateRoutes(self.lab), REFERENCE, "hotel", "washer/site") == [("hotel", "washer/site")]

    def test_a_route_may_cross_sites_of_the_device_it_ends_on(self) -> None:
        lab = Lab(
            {"arm": {"pad": [COLUMN_1], "lh/handoff": [COLUMN_1]}, "lh/gripper": {"lh/handoff": [COLUMN_1], "lh/slot": [COLUMN_1]}},
            {"pad": PAD, "lh/handoff": REFERENCE_ONLY, "lh/slot": REFERENCE_ONLY},
            devices={"lh/handoff": "lh", "lh/slot": "lh"},
        )
        assert _positions(PlateRoutes(lab), REFERENCE, "pad", "lh/slot") == [("pad", "lh/handoff", "lh/slot")]

    def test_a_route_may_cross_sites_of_the_device_it_starts_on(self) -> None:
        lab = Lab(
            {"arm": {"pad": [COLUMN_1], "lh/handoff": [COLUMN_1]}, "lh/gripper": {"lh/handoff": [COLUMN_1], "lh/slot": [COLUMN_1]}},
            {"pad": PAD, "lh/handoff": REFERENCE_ONLY, "lh/slot": REFERENCE_ONLY},
            devices={"lh/handoff": "lh", "lh/slot": "lh"},
        )
        assert _positions(PlateRoutes(lab), REFERENCE, "lh/slot", "pad") == [("lh/slot", "lh/handoff", "pad")]


class TestEqualRoutesInALabWithEveryGripperAtOneSide:
    def test_every_equally_short_route_is_returned(self) -> None:
        """Two handoffs between two arms: both two-move routes are candidates, as plain shortest paths give."""
        lab = Lab(
            {"arm_1": {"hotel": [COLUMN_1], "handoff_a": [COLUMN_1], "handoff_b": [COLUMN_1]},
             "arm_2": {"handoff_a": [COLUMN_1], "handoff_b": [COLUMN_1], "flex": [COLUMN_1]}},
            {"hotel": REFERENCE_ONLY, "flex": REFERENCE_ONLY, "handoff_a": PAD, "handoff_b": PAD},
        )
        assert sorted(_positions(PlateRoutes(lab), REFERENCE, "hotel", "flex")) == [
            ("hotel", "handoff_a", "flex"), ("hotel", "handoff_b", "flex"),
        ]


class TestLandingAWayAsked:
    """An operator's move may say which way round the plate must land."""

    lab = Lab({"arm": {"hotel": [COLUMN_1], "pad": [COLUMN_1, COLUMN_LAST]}}, {"hotel": REFERENCE_ONLY, "pad": PAD})

    def test_a_route_asked_to_land_turned_sets_the_plate_down_through_the_opposite_side(self) -> None:
        [route] = PlateRoutes(self.lab).routes(REFERENCE, "hotel", "pad", lands_turned=True, widths=EVERY_GRIP_HAS_A_WIDTH)
        assert route.moves == (ArmReach(COLUMN_1, COLUMN_LAST),)
        assert _orientation_after(REFERENCE, route.moves) == TURNED

    def test_a_route_asked_to_land_the_reference_way_sets_the_plate_down_through_the_side_it_holds(self) -> None:
        [route] = PlateRoutes(self.lab).routes(REFERENCE, "hotel", "pad", lands_turned=False, widths=EVERY_GRIP_HAS_A_WIDTH)
        assert route.moves == (ArmReach(COLUMN_1, COLUMN_1),)
        assert _orientation_after(REFERENCE, route.moves) == REFERENCE

    def test_a_target_that_takes_the_reference_way_only_has_no_route_that_lands_turned(self) -> None:
        assert PlateRoutes(self.lab).routes(REFERENCE, "pad", "hotel", lands_turned=True, widths=EVERY_GRIP_HAS_A_WIDTH) == []


def test_the_no_regrip_pad_message_names_the_way_round_the_move_asked_for() -> None:
    said = no_regrip_pad_on_the_way("plate_1", "on pad", REFERENCE, [("reader", True)], lands_turned=True)

    assert "plate_1 on pad is the reference way" in said
    assert "reader takes a plate either way round" in said
    assert "it was asked to land turned" in said
    assert "regrip pad" in said
