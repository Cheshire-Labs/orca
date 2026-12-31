"""How a held plate lands through a teachpoint, the one refusal for a way round a site does not allow, and how an
orientation goes on the wire."""

import pytest
from cheshire_drivers.plate_side import PlateOrientation, PlateSide

from orca.operations.error_mapping import operator_answer
from orca.resource_models.command_effects import landing_or_refusal
from orca.resource_models.device_error import OrientationNotAllowedError
from orca.resource_models.labware import LabwareInstance
from orca.resource_models.location import Location
from orca.resource_models.orientation_rules import landing, refuse_unless_allowed
from orca.resource_models.plate_pad import PlatePad
from orca.state.orientation_wire import wire_orientation

REFERENCE, TURNED = PlateOrientation(), PlateOrientation(turned=True)
HELD_BY_COLUMN_1 = PlateOrientation.in_a_gripper(PlateSide.COLUMN_1)


def _plate() -> LabwareInstance:
    return LabwareInstance("plate_1", "plate_96")


def _site(*, allows_turned: bool) -> Location:
    return Location("pad_1", PlatePad("pad_1", allows_turned=allows_turned))


def test_a_plate_placed_through_the_side_it_is_held_by_lands_the_reference_way() -> None:
    assert landing(HELD_BY_COLUMN_1, PlateSide.COLUMN_1, allows_turned=False) == REFERENCE


def test_a_plate_placed_through_the_opposite_side_lands_turned_where_turned_is_allowed() -> None:
    assert landing(HELD_BY_COLUMN_1, PlateSide.COLUMN_LAST, allows_turned=True) == TURNED


def test_a_plate_that_would_land_turned_where_turned_is_not_allowed_has_no_landing() -> None:
    assert landing(HELD_BY_COLUMN_1, PlateSide.COLUMN_LAST, allows_turned=False) is None


def test_a_plate_held_on_the_other_axis_has_no_landing() -> None:
    assert landing(HELD_BY_COLUMN_1, PlateSide.ROW_A, allows_turned=True) is None


def test_a_plate_nothing_holds_has_no_landing() -> None:
    assert landing(REFERENCE, PlateSide.COLUMN_1, allows_turned=True) is None


def test_the_refusal_names_the_plate_the_site_and_the_way_round() -> None:
    plate = _plate()
    with pytest.raises(OrientationNotAllowedError) as refused:
        refuse_unless_allowed(plate, _site(allows_turned=False), TURNED)

    assert f"{plate.name} would sit turned at pad_1, which does not allow that" in str(refused.value)


def test_a_way_round_the_site_allows_is_not_refused() -> None:
    refuse_unless_allowed(_plate(), _site(allows_turned=True), TURNED)


def test_a_place_on_the_other_axis_says_it_needs_a_regrip_and_names_the_gripper_side() -> None:
    plate = _plate()
    with pytest.raises(OrientationNotAllowedError) as refused:
        landing_or_refusal(plate, _site(allows_turned=True), HELD_BY_COLUMN_1, PlateSide.ROW_A)

    assert refused.value.gripper_at is PlateSide.ROW_A
    assert f"{plate.name} is held by its COLUMN_1 side" in str(refused.value)
    assert "the teachpoint at pad_1 has the gripper at ROW_A" in str(refused.value)
    assert "move it to a regrip pad" in str(refused.value)


def test_a_place_through_an_allowed_side_lands_as_the_rule_says() -> None:
    assert landing_or_refusal(_plate(), _site(allows_turned=True), HELD_BY_COLUMN_1, PlateSide.COLUMN_LAST) == TURNED


def test_a_place_that_would_land_turned_where_it_is_not_allowed_is_refused_with_the_landing() -> None:
    with pytest.raises(OrientationNotAllowedError) as refused:
        landing_or_refusal(_plate(), _site(allows_turned=False), HELD_BY_COLUMN_1, PlateSide.COLUMN_LAST)

    assert (refused.value.orientation, refused.value.gripper_at) == (TURNED, None)


def test_on_the_wire_a_plate_at_a_site_says_turned_and_no_side() -> None:
    assert wire_orientation(TURNED) == (True, None)


def test_on_the_wire_a_plate_in_a_gripper_says_its_side_and_no_turned() -> None:
    assert wire_orientation(HELD_BY_COLUMN_1) == (None, PlateSide.COLUMN_1)


def test_on_the_wire_an_unknown_orientation_says_nothing() -> None:
    assert wire_orientation(None) == (None, None)


def test_the_orientation_not_allowed_error_carries_the_side_held_and_the_gripper_side() -> None:
    exc = OrientationNotAllowedError("plate_1", "pad_1", HELD_BY_COLUMN_1, True, gripper_at=PlateSide.ROW_A)

    error = operator_answer(exc)

    assert (error.http_status, error.surface_code()) == (409, "orientation_not_allowed")
    assert error.extras == {
        "position_id": "pad_1", "turned": None, "held_by": "COLUMN_1", "gripper_at": "ROW_A", "allows_turned": True,
    }
