"""A move refuses, before the pick, labware its arm could pick at the source but could not hold at the target."""

import json

import pytest
from cheshire_drivers import CartesianCoordinates as C
from cheshire_drivers import Teachpoint
from cheshire_drivers.move_parameters import MoveParameterPatch

from tests.sdk_features.device_world import shake_once
from tests.sdk_features.kit import (
    LH_ENTRY, PLATE_TYPE, SHELVES, Lab, build_world, close_world, new_lab, positions, run_to_pause,
)
from tests.setup_package import with_teachpoints, write_teachpoints

pytestmark = [pytest.mark.asyncio, pytest.mark.timeout(120)]


def _lab_whose_shaker_grips_the_plate_too_wide() -> Lab:
    """The arm holds 60 to 130 mm. The shaker grips the plate at 150 mm; every other site grips it inside the range."""
    lab = new_lab()
    devices = lab.stores.root / "devices"
    devices.mkdir(parents=True, exist_ok=True)
    setup = devices / "arm.json"
    existing = json.loads(setup.read_text(encoding="utf-8")) if setup.exists() else {}
    setup.write_text(json.dumps({**existing, "grip_range": {"min_mm": 60.0, "max_mm": 130.0}}), encoding="utf-8")
    sites = ["stacker", "waste", "pad_1", "pad_2", *SHELVES, "shaker_1", "shaker_2", LH_ENTRY]
    too_wide = {PLATE_TYPE: MoveParameterPatch(resource_width=150.0)}
    with_teachpoints(lab.arm, write_teachpoints(lab.stores, "arm", [
        Teachpoint(site, C(100.0 * i, 200, 300, 0, 90, 180), orientation="right",
                   by_labware=too_wide if site == "shaker_1" else None)
        for i, site in enumerate(sites)
    ]))
    return lab


async def test_labware_the_arm_cannot_hold_at_the_target_is_refused_before_the_pick() -> None:
    """Refused after the pick, the arm would be left holding a plate it cannot set down, and every retry the same."""
    lab = _lab_whose_shaker_grips_the_plate_too_wide()
    world = await build_world(lab, shake_once(lab, "pad_1", "pad_1"))
    try:
        _execution_id, paused = await run_to_pause(world)

        said = (paused.last_error or "") + (paused.pause_message or "")
        assert "gripped at 150 mm" in said, said
        assert positions(world, "arm", "pick_at_coords") == []
    finally:
        await close_world(world)
