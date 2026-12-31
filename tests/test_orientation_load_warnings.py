"""What load says about plate orientation. It warns and never refuses."""

import logging

import pytest

from cheshire_drivers.plate_side import PlateSide
from cheshire_drivers.teachpoints import AccessConfig, CartesianCoordinates, Teachpoint

from orca.resource_models.location import Location
from orca.resource_models.plate_pad import PlatePad
from orca.resource_models.transporter import Transporter
from orca.sdk.system import ResourceRegistry, SystemMap
from orca.system.orientation_warnings import orientation_warnings, warn_of_orientation_gaps
from tests.setup_package import package_stores, with_teachpoints, write_teachpoints
from tests.test_helpers import outside_any_system

_ACCESS = AccessConfig(name="default_vertical", access_type="vertical")


def _teachpoint(name: str, *, gripper_at: PlateSide = PlateSide.COLUMN_1, site: str | None = None) -> Teachpoint:
    return Teachpoint(
        position_id=name, coordinates=CartesianCoordinates(x=1.0, y=0.0, z=50.0, yaw=180.0, pitch=90.0, roll=0.0),
        orientation="left", access=_ACCESS, gripper_at=gripper_at, site=site,
    )


async def _lab(taught: list[Teachpoint], pads: dict[str, PlatePad]) -> SystemMap:
    arm = with_teachpoints(outside_any_system(Transporter("arm")), write_teachpoints(package_stores(), "arm", taught))
    registry = ResourceRegistry()
    registry.add_resource(arm)
    system_map = SystemMap(registry)
    for name, pad in pads.items():
        await system_map.add_location(Location(name, pad))
    await system_map.initialize_transporters()
    return system_map


def _restricted(name: str) -> PlatePad:
    """A pad that takes a plate the reference way only, as a device position does."""
    return PlatePad(name, allows_turned=False)


async def test_a_lab_with_every_gripper_at_one_side_warns_of_nothing() -> None:
    system_map = await _lab(
        [_teachpoint("hotel"), _teachpoint("flex"), _teachpoint("pad_1")],
        {"hotel": _restricted("hotel"), "flex": _restricted("flex"), "pad_1": PlatePad("pad_1")},
    )
    assert orientation_warnings(system_map) == []


async def test_a_device_plates_cannot_reach_the_right_way_round_is_named_with_where_from() -> None:
    system_map = await _lab(
        [_teachpoint("hotel"), _teachpoint("flex", gripper_at=PlateSide.COLUMN_LAST)],
        {"hotel": _restricted("hotel"), "flex": _restricted("flex")},
    )

    warnings = orientation_warnings(system_map)

    assert any("hotel" in line and "cannot reach flex" in line and "regrip pad" in line for line in warnings)


async def test_a_regrip_pad_plates_may_park_on_is_named() -> None:
    system_map = await _lab(
        [_teachpoint("hotel"), _teachpoint("flex", gripper_at=PlateSide.COLUMN_LAST), _teachpoint("pad_1"),
         _teachpoint("pad_1_flipped", gripper_at=PlateSide.COLUMN_LAST, site="pad_1")],
        {"hotel": _restricted("hotel"), "flex": _restricted("flex"), "pad_1": PlatePad("pad_1")},
    )

    warnings = orientation_warnings(system_map)

    assert len(warnings) == 1
    assert "pad_1" in warnings[0] and "supports_deadlock_resolution=False" in warnings[0]


async def test_a_regrip_pad_that_is_not_a_parking_pad_warns_of_nothing() -> None:
    system_map = await _lab(
        [_teachpoint("hotel"), _teachpoint("flex", gripper_at=PlateSide.COLUMN_LAST), _teachpoint("pad_1"),
         _teachpoint("pad_1_flipped", gripper_at=PlateSide.COLUMN_LAST, site="pad_1")],
        {
            "hotel": _restricted("hotel"), "flex": _restricted("flex"),
            "pad_1": PlatePad("pad_1", supports_deadlock_resolution=False),
        },
    )
    assert orientation_warnings(system_map) == []


async def test_load_logs_each_warning_and_does_not_raise(caplog: pytest.LogCaptureFixture) -> None:
    system_map = await _lab(
        [_teachpoint("hotel"), _teachpoint("flex", gripper_at=PlateSide.COLUMN_LAST)],
        {"hotel": _restricted("hotel"), "flex": _restricted("flex")},
    )

    with caplog.at_level(logging.WARNING, logger="orca"):
        warn_of_orientation_gaps(system_map)

    assert any("cannot reach flex" in record.getMessage() for record in caplog.records)
