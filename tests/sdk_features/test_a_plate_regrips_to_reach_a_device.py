"""A plate that has to be held the other way round for its device is turned on a pad on the way.

The shaker's teachpoint has its gripper at COLUMN_LAST and every other teachpoint at COLUMN_1. `pad_2` is the regrip
pad when it has a second teachpoint.
"""

import pytest

from cheshire_drivers import CartesianCoordinates as C
from cheshire_drivers.plate_side import PlateOrientation, PlateSide
from cheshire_drivers.teachpoints import Teachpoint

from orca.resource_models.plate_pad import PlatePad
from orca.resource_models.resource_pool import ResourcePool
from orca.sdk.devices import Shaker
from tests.sdk_features.device_world import shake_once
from tests.sdk_features.kit import (
    FeatureWorld,
    Lab,
    build_world,
    close_world,
    labware_of,
    new_lab,
    positions,
    run_to_end,
    run_to_pause,
    speeds,
)
from tests.setup_package import with_teachpoints, write_teachpoints

pytestmark = [pytest.mark.asyncio, pytest.mark.timeout(120)]

REFERENCE, TURNED = PlateOrientation(), PlateOrientation(turned=True)


def _teachpoint(
    name: str, x: float, *, gripper_at: PlateSide = PlateSide.COLUMN_1, site: str | None = None,
) -> Teachpoint:
    return Teachpoint(name, C(x, 200, 300, 0, 90, 180), orientation="right", gripper_at=gripper_at, site=site)


def _lab_with_the_shaker_taught_from_the_other_side(*, regrip_pad: bool) -> Lab:
    lab = new_lab()
    taught = [
        _teachpoint("pad_1", 100.0),
        _teachpoint("pad_2", 200.0),
        _teachpoint("shaker_1", 300.0, gripper_at=PlateSide.COLUMN_LAST),
    ]
    if regrip_pad:
        taught.append(_teachpoint("pad_2_flipped", 250.0, gripper_at=PlateSide.COLUMN_LAST, site="pad_2"))
    with_teachpoints(lab.arm, write_teachpoints(lab.stores, "arm", taught))
    return lab


async def _saved_orientation_of_the_plate(world: FeatureWorld, execution_id: str) -> PlateOrientation:
    """The orientation saved with the plate's last position. The run has ended, so the plate is off the system."""
    [labware_id] = labware_of(world, execution_id, "plate")
    return await world.runtime.labware._labware_service.get_orientation(labware_id)


@pytest.mark.slow
@pytest.mark.timeout(120)
async def test_the_plate_is_turned_on_the_regrip_pad_and_reaches_the_shaker() -> None:
    lab = _lab_with_the_shaker_taught_from_the_other_side(regrip_pad=True)
    world = await build_world(lab, shake_once(lab, "pad_1", "pad_1"))
    try:
        execution_id, ended = await run_to_end(world)

        assert list(ended.values()) == ["COMPLETED"]
        assert speeds(world, "shaker_1") == [100.0]
        assert positions(world, "arm", "pick_at_coords") == ["pad_1", "pad_2", "shaker_1"]
        assert positions(world, "arm", "place_at_coords") == ["pad_2", "shaker_1", "pad_1"]
    finally:
        await close_world(world)


@pytest.mark.slow
@pytest.mark.timeout(120)
async def test_the_plate_comes_back_to_a_pad_turned_with_no_second_regrip() -> None:
    """A pad allows turned, so the plate is set straight down as it left the shaker."""
    lab = _lab_with_the_shaker_taught_from_the_other_side(regrip_pad=True)
    world = await build_world(lab, shake_once(lab, "pad_1", "pad_1"))
    try:
        execution_id, _ended = await run_to_end(world)

        assert await _saved_orientation_of_the_plate(world, execution_id) == TURNED
    finally:
        await close_world(world)


@pytest.mark.slow
@pytest.mark.timeout(120)
async def test_a_pad_that_takes_the_reference_way_only_gets_the_plate_turned_back_first() -> None:
    lab = _lab_with_the_shaker_taught_from_the_other_side(regrip_pad=True)
    lab.pad_1 = PlatePad("pad_1", allows_turned=False)
    world = await build_world(lab, shake_once(lab, "pad_1", "pad_1"))
    try:
        execution_id, ended = await run_to_end(world)

        assert list(ended.values()) == ["COMPLETED"]
        assert positions(world, "arm", "place_at_coords") == ["pad_2", "shaker_1", "pad_2", "pad_1"]
        assert await _saved_orientation_of_the_plate(world, execution_id) == REFERENCE
    finally:
        await close_world(world)


async def test_with_no_regrip_pad_the_thread_pauses_and_says_why() -> None:
    lab = _lab_with_the_shaker_taught_from_the_other_side(regrip_pad=False)
    world = await build_world(lab, shake_once(lab, "pad_1", "pad_1"))
    try:
        _execution_id, paused = await run_to_pause(world)

        said = (paused.last_error or "") + (paused.pause_message or "")
        assert paused.pause_reason == "error"
        assert "is the reference way" in said, said
        assert "shaker_1/slot takes a plate the reference way only" in said, said
        assert "regrip pad" in said, said
        assert positions(world, "arm", "pick_at_coords") == []
    finally:
        await close_world(world)


@pytest.mark.slow
@pytest.mark.timeout(120)
async def test_a_device_that_allows_turned_takes_the_plate_with_no_regrip() -> None:
    lab = _lab_with_the_shaker_taught_from_the_other_side(regrip_pad=True)
    lab.shaker_1 = Shaker("shaker_1", allows_turned=True)
    lab.shakers = ResourcePool("shakers", [lab.shaker_1, lab.shaker_2])
    world = await build_world(lab, shake_once(lab, "pad_1", "pad_1"))
    try:
        _execution_id, ended = await run_to_end(world)

        assert list(ended.values()) == ["COMPLETED"]
        assert positions(world, "arm", "place_at_coords") == ["shaker_1", "pad_1"]
    finally:
        await close_world(world)
