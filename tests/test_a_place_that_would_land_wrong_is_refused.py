"""A place that would leave a plate turned where its position does not allow it is refused before the arm moves
for an operator's place and a run's move alike."""

from collections.abc import Awaitable, Callable
from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock, Mock

import pytest
from pydantic import BaseModel

from cheshire_drivers import CartesianCoordinates as C
from cheshire_drivers.plate_side import PlateSide
from cheshire_drivers.teachpoints import Teachpoint

from orca.operations.error_mapping import error_label
from orca.runtime.operator.commands import OperatorDeviceCommands
from orca.device_commands.snapshot import DeviceSnapshot
from orca.modes.run_modes import WorkflowRunMode, current_run_mode
from orca.operations.operator_device import TransporterPickPlateOperation, TransporterPlacePlateOperation
from orca.operations.operator_device_models import PickPlateRequest, PlacePlateRequest
from orca.operations.protocol import OperationError
from orca.resource_models.device_error import OrientationNotAllowedError
from orca.resource_models.labware import LabwareInstance
from orca.resource_models.transporter import Transporter
from orca.workflow_models.actions.move_action import MoveAction
from tests.gateway_parts import gateway_with
from tests.real_device_path import the_real_device_path
from tests.test_adhoc_commands_are_recorded import _Bench, running_arm_bench
from tests.test_helpers import no_source_hold

pytestmark = [pytest.mark.asyncio, pytest.mark.timeout(60)]

_DEVICE_SITE = "stacker/slot"


def _arm(bench: _Bench) -> Transporter:
    arm = next(m for m in bench.runtime.system.movers if m.name == "arm")
    assert isinstance(arm, Transporter)
    return arm


def _plate(bench: _Bench) -> LabwareInstance:
    return next(labware for labware in bench.runtime.system.labwares if labware.id == bench.labware_id)


def _commands_reaching_the_arm() -> list[str]:
    """Every pick and place the arm's driver runs from here on."""
    reached: list[str] = []
    driver = the_real_device_path().simulator("arm")
    for command in ("pick_at_coords", "place_at_coords"):
        real: Callable[..., Awaitable[object]] = getattr(driver, command)

        async def recorded(
            *, real: Callable[..., Awaitable[object]] = real, command: str = command, **request: BaseModel,
        ) -> object:
            reached.append(command)
            return await real(**request)

        setattr(driver, command, recorded)
    return reached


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


def _a_thread_context() -> Mock:
    context = Mock()
    context.execution_id, context.workflow_name = "exec_1", "wf"
    context.thread_id, context.thread_name, context.template_name = "thread_1", "thread1", "tmpl_1"
    context.group_id = None
    return context


async def _teach_a_flipped_grip_at_the_pad(bench: _Bench) -> None:
    await bench.runtime.teachpoints.add(
        "arm", Teachpoint("pad_flipped", C(900, 200, 300, 0, 90, 180), orientation="right", gripper_at=PlateSide.COLUMN_LAST, site="pad"),
        confirm=True,
    )


async def test_an_operators_place_that_would_land_wrong_answers_orientation_not_allowed_and_sends_nothing() -> None:
    async with running_arm_bench() as bench:
        await _teach_a_flipped_grip_at_the_pad(bench)
        runner = _operator(bench)
        await _live(lambda: TransporterPickPlateOperation(devices=runner).run(
            PickPlateRequest(device_id="arm", position_id="pad_flipped"),
        ))
        reached = _commands_reaching_the_arm()

        with pytest.raises(OperationError) as refused:
            await _live(lambda: TransporterPlacePlateOperation(devices=runner).run(
                PlacePlateRequest(device_id="arm", position_id=_DEVICE_SITE),
            ))

        assert (refused.value.http_status, refused.value.surface_code()) == (409, "orientation_not_allowed")
        assert reached == []
        assert _arm(bench).labware is _plate(bench), "the plate is still in the jaws"


async def test_a_runs_move_that_would_land_wrong_is_refused_before_the_pick() -> None:
    async with running_arm_bench() as bench:
        system = bench.runtime.system
        await bench.runtime.labware.edit_location(
            bench.labware_id, "pad", turned=True, reason="turned by hand", confirm=True,
        )
        reached = _commands_reaching_the_arm()
        move = MoveAction(
            _plate(bench), system.system_map.get_location("pad"), system.system_map.get_location(_DEVICE_SITE),
            _arm(bench),
        )

        with pytest.raises(OrientationNotAllowedError, match="would sit turned at stacker/slot"):
            await _live(lambda: move.executable(
                Mock(), _a_thread_context(), system.labware_location_service,
                system.command_pipeline, no_source_hold(),
            ).execute())

        assert reached == []
        assert system.system_map.get_location("pad").labware is _plate(bench), "the plate never left the pad"


async def test_an_operator_naming_a_teachpoint_that_is_not_the_one_the_arm_would_use_is_told_which_one_is() -> None:
    """Two teachpoints reach the pad with the same grip, on two elbow sides. Orca uses the first by name, and says so."""
    async with running_arm_bench() as bench:
        await bench.runtime.teachpoints.add(
            "arm", Teachpoint("pad_right_elbow", C(950, 200, 300, 0, 90, 180), orientation="left", site="pad"),
            confirm=True,
        )
        reached = _commands_reaching_the_arm()

        with pytest.raises(OperationError) as refused:
            await _live(lambda: TransporterPickPlateOperation(devices=_operator(bench)).run(
                PickPlateRequest(device_id="arm", position_id="pad_right_elbow"),
            ))

        assert "pad_right_elbow" in refused.value.message and "'pad'" in refused.value.message
        assert reached == []
