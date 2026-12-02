"""A move refuses labware its arm cannot hold before any device is asked to make room for the arm."""

import json

import pytest

from orca.resource_models.location import Location
from tests.sdk_features.device_world import shake_once
from tests.sdk_features.kit import Lab, build_world, close_world, new_lab, positions, run_to_pause

pytestmark = [pytest.mark.asyncio, pytest.mark.timeout(120)]


def _lab_whose_arm_holds_only_vials() -> Lab:
    lab = new_lab()
    devices = lab.stores.root / "devices"
    devices.mkdir(parents=True, exist_ok=True)
    setup = devices / "arm.json"
    existing = json.loads(setup.read_text(encoding="utf-8")) if setup.exists() else {}
    setup.write_text(json.dumps({**existing, "grip_range": {"min_mm": 8.0, "max_mm": 30.0}}), encoding="utf-8")
    return lab


async def test_labware_the_arm_cannot_hold_is_refused_before_either_end_makes_room(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Making room can park a deck's gantry or open a door, which is a move for nothing when the arm cannot grip."""
    lab = _lab_whose_arm_holds_only_vials()
    made_room_at: list[str] = []

    async def record(location: Location) -> None:
        made_room_at.append(location.position_id)

    monkeypatch.setattr(lab.arm, "make_room_at", record)
    world = await build_world(lab, shake_once(lab, "pad_1", "pad_1"))
    try:
        _execution_id, paused = await run_to_pause(world)

        said = (paused.last_error or "") + (paused.pause_message or "")
        assert "holds 8 to 30 mm" in said, said
        assert made_room_at == []
        assert positions(world, "arm", "pick_at_coords") == []
    finally:
        await close_world(world)
