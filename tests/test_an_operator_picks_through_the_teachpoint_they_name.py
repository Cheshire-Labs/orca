"""An operator's pick or place that names a teachpoint entry goes through that teachpoint."""

import json
from collections.abc import Awaitable, Callable
from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock

import pytest

from cheshire_drivers import CartesianCoordinates as C
from cheshire_drivers.move_parameters import MoveParameterPatch
from cheshire_drivers.plate_side import PlateOrientation, PlateSide
from cheshire_drivers.teachpoints import Teachpoint
from cheshire_drivers.transporter_models import PickAtCoordsRequest

from orca.operations.error_mapping import error_label
from orca.runtime.operator.commands import OperatorDeviceCommands
from orca.device_commands.snapshot import DeviceSnapshot
from orca.modes.run_modes import WorkflowRunMode, current_run_mode
from orca.operations.operator_device import TransporterPickPlateOperation, TransporterPlacePlateOperation
from orca.operations.operator_device_models import PickPlateRequest, PlacePlateRequest
from orca.operations.protocol import OperationError
from orca.resource_models.jaw_widths import jaw_widths_of
from orca.resource_models.labware import LabwareInstance
from orca.resource_models.labware_placeable_interface import IPlateMover
from orca.resource_models.transporter import Transporter
from orca.runtime.store_factory import default_package_root
from tests.gateway_parts import gateway_with
from tests.setup_package import package_stores
from tests.test_adhoc_commands_are_recorded import _Bench, running_arm_bench

pytestmark = [pytest.mark.asyncio, pytest.mark.timeout(60)]



def _arm(bench: _Bench) -> Transporter:
    arm = next(m for m in bench.runtime.system.movers if m.name == "arm")
    assert isinstance(arm, Transporter)
    return arm


def _operator(bench: _Bench) -> OperatorDeviceCommands:
    snapshot = DeviceSnapshot(
        type="transporter", name="arm", interfaces=["ITransporter"], capabilities=[],
        provides_state=False, methods={}, site="test", lab="test", workcell=None,
        status="ready", last_seen=datetime.now(timezone.utc),
    )
    tracker = MagicMock()
    tracker.get_device = AsyncMock(return_value=snapshot)
    return OperatorDeviceCommands(gateway_with(tracker=tracker, controller=MagicMock()), lambda: bench.runtime, error_label)


async def _live(send: Callable[[], Awaitable[object]]) -> None:
    token = current_run_mode.set(WorkflowRunMode.LIVE)
    try:
        await send()
    finally:
        current_run_mode.reset(token)


async def _teach_a_flipped_grip_at_the_pad(bench: _Bench) -> None:
    arm = _arm(bench)
    taught = await arm.teachpoint_store.get("pad")
    assert taught is not None
    await bench.runtime.teachpoints.add(
        "arm", Teachpoint("pad_flipped", C(900, 200, 300, 0, 90, 180), orientation="right", gripper_at=PlateSide.COLUMN_LAST, site="pad"),
        confirm=True,
    )


async def _grip_of_the_plate(bench: _Bench) -> PlateOrientation:
    system = bench.runtime.system
    plate = next(labware for labware in system.labwares if labware.id == bench.labware_id)
    assert _arm(bench).labware is plate
    return system.labware_location_service.orientation_of(plate)


async def test_a_pick_that_names_the_position_goes_through_its_first_teachpoint() -> None:
    async with running_arm_bench() as bench:
        await _teach_a_flipped_grip_at_the_pad(bench)

        await _live(lambda: TransporterPickPlateOperation(devices=_operator(bench)).run(
            PickPlateRequest(device_id="arm", position_id="pad"),
        ))

        assert await _grip_of_the_plate(bench) == PlateOrientation.in_a_gripper(PlateSide.COLUMN_1)


async def test_a_pick_that_names_a_teachpoint_entry_goes_through_that_teachpoint() -> None:
    async with running_arm_bench() as bench:
        await _teach_a_flipped_grip_at_the_pad(bench)

        await _live(lambda: TransporterPickPlateOperation(devices=_operator(bench)).run(
            PickPlateRequest(device_id="arm", position_id="pad_flipped"),
        ))

        assert await _grip_of_the_plate(bench) == PlateOrientation.in_a_gripper(PlateSide.COLUMN_LAST)


async def test_picking_through_one_teachpoint_and_placing_through_the_other_turns_the_plate() -> None:
    """An operator's regrip by hand: the plate is back on the pad, turned."""
    async with running_arm_bench() as bench:
        await _teach_a_flipped_grip_at_the_pad(bench)
        runner = _operator(bench)
        await _live(lambda: TransporterPickPlateOperation(devices=runner).run(
            PickPlateRequest(device_id="arm", position_id="pad"),
        ))

        await _live(lambda: TransporterPlacePlateOperation(devices=runner).run(
            PlacePlateRequest(device_id="arm", position_id="pad_flipped"),
        ))

        snapshot = await bench.runtime.labware.get_by_id(bench.labware_id)
        assert (snapshot.current_location, snapshot.orientation) == ("pad", PlateOrientation(turned=True))


async def test_a_pick_with_no_plate_on_record_still_goes_through_the_teachpoint_named() -> None:
    async with running_arm_bench() as bench:
        await _teach_a_flipped_grip_at_the_pad(bench)
        await bench.runtime.labware.discharge_labware(bench.labware_id, force=True, confirm=True)
        arm = _arm(bench)
        reached: list[Teachpoint] = []
        pick = arm.driver.pick_at_coords

        async def noted_pick(request: PickAtCoordsRequest) -> None:
            reached.append(request.teachpoint)
            await pick(request)

        arm.driver.pick_at_coords = noted_pick

        await _live(lambda: TransporterPickPlateOperation(devices=_operator(bench)).run(
            PickPlateRequest(device_id="arm", position_id="pad_flipped"),
        ))

        assert [teachpoint.coordinates for teachpoint in reached] == [C(900, 200, 300, 0, 90, 180)]


async def _teach_a_row_side_grip_at_the_pad(bench: _Bench) -> list[PickAtCoordsRequest]:
    await bench.runtime.teachpoints.add(
        "arm", Teachpoint("pad_long_side", C(950, 200, 300, 0, 90, 180), orientation="right", gripper_at=PlateSide.ROW_A, site="pad"),
        confirm=True,
    )
    arm = _arm(bench)
    reached: list[PickAtCoordsRequest] = []
    pick = arm.driver.pick_at_coords

    async def noted_pick(request: PickAtCoordsRequest) -> None:
        reached.append(request)
        await pick(request)

    arm.driver.pick_at_coords = noted_pick
    return reached


async def test_a_pick_by_a_row_side_of_a_labware_with_no_length_is_refused_before_the_arm_moves() -> None:
    async with running_arm_bench() as bench:
        reached = await _teach_a_row_side_grip_at_the_pad(bench)

        with pytest.raises(OperationError) as refused:
            await _live(lambda: TransporterPickPlateOperation(devices=_operator(bench)).run(
                PickPlateRequest(device_id="arm", position_id="pad_long_side"),
            ))

        assert (refused.value.http_status, refused.value.surface_code()) == (422, "validation_error")
        assert "resource_length" in refused.value.message and "grip profile" in refused.value.message
        assert reached == []


async def test_a_pick_by_a_row_side_of_a_labware_whose_profile_sets_the_length_is_sent() -> None:
    async with running_arm_bench() as bench:
        reached = await _teach_a_row_side_grip_at_the_pad(bench)
        plate = next(labware for labware in bench.runtime.system.labwares if labware.id == bench.labware_id)
        await bench.runtime.labware.set_carry_override(
            plate.id, MoveParameterPatch(resource_length=118.0), confirm=True,
        )

        await _live(lambda: TransporterPickPlateOperation(devices=_operator(bench)).run(
            PickPlateRequest(device_id="arm", position_id="pad_long_side"),
        ))

        assert [request.handling.resource_length for request in reached] == [118.0]


async def test_the_jaw_widths_a_run_plans_with_have_a_row_side_grip_only_once_the_labware_has_a_length() -> None:
    async with running_arm_bench() as bench:
        await _teach_a_row_side_grip_at_the_pad(bench)
        system = bench.runtime.system
        plate = next(labware for labware in system.labwares if labware.id == bench.labware_id)

        before = await jaw_widths_of(plate, system.movers)
        await bench.runtime.labware.set_carry_override(plate.id, MoveParameterPatch(resource_length=118.0), confirm=True)
        after = await jaw_widths_of(plate, system.movers)

        assert (before.can_grip("arm", "pad", PlateSide.ROW_A), after.can_grip("arm", "pad", PlateSide.ROW_A)) == (False, True)
        assert before.can_grip("arm", "pad", PlateSide.COLUMN_1)


async def test_a_pick_through_a_side_the_arm_cannot_hold_is_refused_before_the_site_prepares(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The grip is checked at the side the operator named, not the site's first teachpoint."""
    async with running_arm_bench() as bench:
        await _teach_a_row_side_grip_at_the_pad(bench)
        devices = default_package_root() / "devices"
        devices.mkdir(parents=True, exist_ok=True)
        (devices / "arm.json").write_text(json.dumps({"grip_range": {"min_mm": 60.0, "max_mm": 130.0}}), encoding="utf-8")
        _arm(bench).bind_device_setups(package_stores().device_setups())
        await bench.runtime.labware.set_carry_override(
            bench.labware_id, MoveParameterPatch(resource_length=200.0), confirm=True,
        )
        pad = bench.runtime.system.system_map.get_location("pad")
        prepared: list[str] = []

        async def noted_prepare(labware: LabwareInstance | None, mover: IPlateMover) -> None:
            prepared.append("pad")

        monkeypatch.setattr(pad, "prepare_for_pick", noted_prepare)

        with pytest.raises(OperationError, match="gripped at 200 mm"):
            await _live(lambda: TransporterPickPlateOperation(devices=_operator(bench)).run(
                PickPlateRequest(device_id="arm", position_id="pad_long_side"),
            ))

        assert prepared == []
