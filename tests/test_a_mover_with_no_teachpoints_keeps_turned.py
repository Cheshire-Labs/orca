"""A mover with no teachpoints, a deck gripper or a stacker, keeps turned as it is."""

import pytest

from cheshire_drivers.plate_side import PlateOrientation, PlateSide
from cheshire_drivers.teachpoints import Teachpoint

from orca.resource_models.command_effects import Sender, pick_with_the_arm, place_with_the_arm
from orca.resource_models.labware_location_service import InMemoryLabwareLocationService
from orca.resource_models.labware_placement import Arrival
from orca.resource_models.location import Location
from orca.resource_models.plate_pad import PlatePad
from orca.resource_models.transporter_base import TransporterBase
from tests.placements_for_tests import this_tests_placements
from tests.test_helpers import create_test_labware_instance, make_command_pipeline
from orca.resource_models.arm_paths import NO_WAYPOINTS, ReachPath

pytestmark = pytest.mark.asyncio


class _Stacker(TransporterBase):
    """A mover with no teachpoints that moves nothing on its own."""

    async def initialize(self) -> None:
        return

    @property
    def is_initialized(self) -> bool:
        return True

    async def get_teachpoints(self) -> list[Teachpoint]:
        return []

    async def _do_pick(self, location: Location, through: PlateSide | None, path: ReachPath) -> None:
        return

    async def _do_place(self, location: Location, through: PlateSide | None, path: ReachPath) -> None:
        return


@pytest.mark.parametrize(("turned", "held_by"), [(True, PlateSide.COLUMN_LAST), (False, PlateSide.COLUMN_1)])
async def test_a_carry_holds_by_column_1_or_column_last_and_sets_the_plate_down_the_way_it_sat(
    turned: bool, held_by: PlateSide,
) -> None:
    service = InMemoryLabwareLocationService(this_tests_placements())
    pipeline = make_command_pipeline(service)
    stacker = _Stacker("stacker")
    source, target = Location("pad_1", PlatePad("pad_1")), Location("pad_2", PlatePad("pad_2"))
    plate = await create_test_labware_instance("plate_1")
    await pipeline.placer.arrived(plate, source, Arrival.STATED, orientation=PlateOrientation(turned=turned))
    sender = Sender(record=pipeline.record_by_name("stacker", "move", {}), checks=(), execution_id=None, events=None)

    await pick_with_the_arm(pipeline, stacker, source, plate, sender, NO_WAYPOINTS)
    held = service.orientation_of(plate)
    await place_with_the_arm(pipeline, stacker, target, plate, source, sender, NO_WAYPOINTS)

    assert (held, service.orientation_of(plate)) == (
        PlateOrientation.in_a_gripper(held_by), PlateOrientation(turned=turned),
    )
