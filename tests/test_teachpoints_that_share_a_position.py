"""Several teachpoints can reach one position, each with its own grip."""

from typing import List

import pytest

from cheshire_drivers import SimTransporterDriver
from cheshire_drivers.plate_side import PlateSide
from cheshire_drivers.teachpoints import AccessConfig, CartesianCoordinates, Teachpoint
from cheshire_drivers.transporter_models import PickAtCoordsRequest, PlaceAtCoordsRequest

from orca.resource_models.device_error import TeachpointNotFoundError
from orca.resource_models.location import Location
from orca.resource_models.plate_pad import PlatePad
from orca.resource_models.transporter import Transporter
from orca.sdk.system import ResourceRegistry, SystemMap
from tests.real_device_path import the_real_device_path
from tests.setup_package import package_stores, with_teachpoints, write_teachpoints
from tests.test_helpers import create_test_labware_instance, make_transporter_with_driver
from tests.arm_reach import pick_by_its_own_path

_ACCESS = AccessConfig(name="default_vertical", access_type="vertical")


def _teachpoint(
    name: str, x: float, *, gripper_at: PlateSide = PlateSide.COLUMN_1, site: str | None = None, elbow: str = "left",
) -> Teachpoint:
    return Teachpoint(
        position_id=name,
        coordinates=CartesianCoordinates(x=x, y=0.0, z=50.0, yaw=180.0, pitch=90.0, roll=0.0),
        orientation=elbow, access=_ACCESS, gripper_at=gripper_at, site=site,
    )


_TAUGHT = [
    _teachpoint("hotel", 100.0),
    _teachpoint("pad_1", 200.0),
    _teachpoint("pad_1_flipped", 250.0, gripper_at=PlateSide.COLUMN_LAST, site="pad_1"),
    _teachpoint("pad_1_flipped_right", 260.0, gripper_at=PlateSide.COLUMN_LAST, site="pad_1", elbow="right"),
    _teachpoint("flex", 300.0, gripper_at=PlateSide.COLUMN_LAST),
]


class _RecordingDriver(SimTransporterDriver):
    """Records what the driver was sent, skipping the sim's own plate tracking."""

    def __init__(self, name: str) -> None:
        super().__init__(name)
        self.picks: List[PickAtCoordsRequest] = []
        self.places: List[PlaceAtCoordsRequest] = []

    async def pick_at_coords(self, request: PickAtCoordsRequest) -> None:
        self.picks.append(request)

    async def place_at_coords(self, request: PlaceAtCoordsRequest) -> None:
        self.places.append(request)


def _arm() -> tuple[Transporter, _RecordingDriver]:
    driver = _RecordingDriver("arm")
    arm = make_transporter_with_driver("arm", driver)
    return with_teachpoints(arm, write_teachpoints(package_stores(), "arm", _TAUGHT)), driver


async def _map_with(arm: Transporter) -> SystemMap:
    registry = ResourceRegistry()
    registry.add_resource(arm)
    system_map = SystemMap(registry)
    for name in ("hotel", "pad_1", "flex"):
        await system_map.add_location(Location(name, PlatePad(name)))
    await system_map.initialize_transporters()
    return system_map


async def _pad_with_a_plate() -> Location:
    pad = Location("pad_1", PlatePad("pad_1"))
    pad.resource.initialize_labware(await create_test_labware_instance("plate_1"))
    return pad


class TestTheRouteGraph:
    async def test_two_teachpoints_at_one_position_are_one_node_with_no_move_to_itself(self) -> None:
        arm, _driver = _arm()
        system_map = await _map_with(arm)

        assert sorted(system_map.positions()) == ["flex", "hotel", "pad_1"]
        assert "pad_1" not in [onward for onward, _mover in system_map.moves_from("pad_1")]

    async def test_the_map_keeps_each_grip_once_first_by_name_first(self) -> None:
        arm, _driver = _arm()
        system_map = await _map_with(arm)

        assert tuple(system_map.gripper_sides("arm", "pad_1")) == (PlateSide.COLUMN_1, PlateSide.COLUMN_LAST)
        assert tuple(system_map.gripper_sides("arm", "flex")) == (PlateSide.COLUMN_LAST,)

    async def test_a_mover_with_no_teachpoints_is_grip_zero_everywhere(self) -> None:
        arm, _driver = _arm()
        system_map = await _map_with(arm)

        assert tuple(system_map.gripper_sides("lh/gripper", "pad_1")) == (PlateSide.COLUMN_1,)

    async def test_a_teachpoint_taught_later_at_a_position_the_arm_already_reaches_adds_its_grip(self) -> None:
        arm, _driver = _arm()
        system_map = await _map_with(arm)
        await arm.teachpoint_store.add(_teachpoint("hotel_landscape", 150.0, gripper_at=PlateSide.ROW_LAST, site="hotel"))

        await system_map.add_taught_position(arm, "hotel_landscape")

        assert tuple(system_map.gripper_sides("arm", "hotel")) == (PlateSide.COLUMN_1, PlateSide.ROW_LAST)
        assert sorted(system_map.positions()) == ["flex", "hotel", "pad_1"]

    async def test_a_deleted_teachpoints_grip_leaves_the_map_on_refresh(self) -> None:
        arm, _driver = _arm()
        system_map = await _map_with(arm)
        await arm.teachpoint_store.delete("pad_1_flipped")
        await arm.teachpoint_store.delete("pad_1_flipped_right")

        await system_map.refresh_gripper_sides(arm)

        assert tuple(system_map.gripper_sides("arm", "pad_1")) == (PlateSide.COLUMN_1,)


async def _connected_arm() -> tuple[Transporter, _RecordingDriver]:
    arm, driver = _arm()
    await the_real_device_path().connect_built()
    return arm, driver


class TestWhatTheDriverReceives:
    async def test_a_pick_with_no_grip_named_goes_through_the_first_teachpoint_by_name(self) -> None:
        arm, driver = await _connected_arm()

        await pick_by_its_own_path(arm, await _pad_with_a_plate())

        assert driver.picks[0].teachpoint.coordinates.x == 200.0

    async def test_a_pick_through_a_grip_goes_to_the_first_teachpoint_by_name_with_that_grip(self) -> None:
        arm, driver = await _connected_arm()

        await pick_by_its_own_path(arm, await _pad_with_a_plate(), PlateSide.COLUMN_LAST)

        assert driver.picks[0].teachpoint.coordinates.x == 250.0

    async def test_the_driver_is_sent_the_position_reached_not_the_teachpoints_own_name(self) -> None:
        """A sim finds the plate by the teachpoint's position id, and the plate is recorded at the position."""
        arm, driver = await _connected_arm()

        await pick_by_its_own_path(arm, await _pad_with_a_plate(), PlateSide.COLUMN_LAST)

        assert driver.picks[0].teachpoint.position_id == "pad_1"

    async def test_a_grip_no_teachpoint_there_has_is_refused_and_names_the_grip(self) -> None:
        arm, _driver = await _connected_arm()

        with pytest.raises(TeachpointNotFoundError, match="pad_1.*from gripper side ROW_LAST"):
            await pick_by_its_own_path(arm, await _pad_with_a_plate(), PlateSide.ROW_LAST)

    async def test_the_arm_reports_the_grips_it_has_at_a_position(self) -> None:
        arm, _driver = _arm()

        assert await arm.gripper_sides_at("pad_1") == (PlateSide.COLUMN_1, PlateSide.COLUMN_LAST)
        assert await arm.gripper_sides_at("nowhere") == ()
