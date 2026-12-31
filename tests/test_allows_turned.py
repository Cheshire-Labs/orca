"""Which way round a plate may be at each kind of position."""

from cheshire_drivers.plate_side import PlateOrientation, PlateSide
from orca.resource_models.deck_site import DeckSite
from orca.resource_models.gripper_pad import GripperPad
from orca.resource_models.location import Location
from orca.resource_models.plate_pad import PlatePad
from orca.resource_models.plate_hotel import PlateHotel

REFERENCE, TURNED = PlateOrientation(), PlateOrientation(turned=True)


def test_a_plate_pad_allows_turned_unless_the_topology_says_not() -> None:
    pad = PlatePad("pad_1")

    assert pad.allows_turned is True
    assert pad.allows(REFERENCE) and pad.allows(TURNED)


def test_a_topology_can_keep_a_plate_pad_to_the_reference_way() -> None:
    pad = PlatePad("pad_1", allows_turned=False)

    assert pad.allows(REFERENCE)
    assert not pad.allows(TURNED)


def test_a_deck_site_takes_a_plate_the_reference_way_only() -> None:
    site = DeckSite("lh/slot_1")

    assert site.allows_turned is False
    assert not site.allows(TURNED)


def test_no_site_takes_a_plate_still_held_by_a_side() -> None:
    assert not PlatePad("pad_1").allows(PlateOrientation.in_a_gripper(PlateSide.COLUMN_1))


def test_a_gripper_takes_a_plate_held_by_any_side_and_never_one_seated() -> None:
    gripper = GripperPad("arm_gripper")

    assert all(gripper.allows(PlateOrientation.in_a_gripper(side)) for side in PlateSide)
    assert not gripper.allows(REFERENCE)
    assert not gripper.allows(TURNED)


def test_a_location_answers_for_the_resource_at_it() -> None:
    pad = Location("pad_1", PlatePad("pad_1", allows_turned=False))
    gripper = Location("arm/gripper", GripperPad("arm/gripper"))

    assert (pad.allows_turned, pad.is_a_gripper) == (False, False)
    assert (gripper.allows_turned, gripper.is_a_gripper) == (False, True)
    assert not pad.allows(TURNED)


def test_every_shelf_of_a_hotel_allows_turned_unless_the_topology_says_not() -> None:
    assert {shelf.allows_turned for shelf in PlateHotel("hotel", shelves=3).shelves} == {True}
    assert {shelf.allows_turned for shelf in PlateHotel("hotel", shelves=3, allows_turned=False).shelves} == {False}
