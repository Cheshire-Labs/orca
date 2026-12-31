"""Disconnect is refused for a simulated device and still reaches a live one."""

from collections.abc import Mapping

import pytest
from pydantic import JsonValue

from orca.modes.run_modes import WorkflowRunMode
from orca.runtime.operator.commands import OperatorControl, SimulatedDeviceDisconnectError
from tests.gateway._control_scope import StatesNothing, empty_runtime
from tests.gateway.test_an_operator_command_is_saved_when_it_completes import _answering_controller
from tests.gateway.test_an_operator_sim_command_waits_at_the_operator_speedup import _shaker


class _SavesAnything(StatesNothing):
    async def save_completed(
        self,
        device_id: str,
        command: str,
        params: Mapping[str, JsonValue],
        result: JsonValue,
        interfaces: frozenset[str],
    ) -> None:
        return None


@pytest.mark.asyncio
async def test_a_simulated_device_refuses_disconnect_and_sends_nothing() -> None:
    controller, connections = _answering_controller()

    async with empty_runtime() as runtime:
        control = OperatorControl(runtime, "shaker_1", _shaker(), None, WorkflowRunMode.SIM, _SavesAnything(), controller)
        with pytest.raises(SimulatedDeviceDisconnectError, match="no run is active"):
            await control.run("disconnect", timeout_seconds=5)

    assert connections.send_to_client.await_count == 0


@pytest.mark.asyncio
async def test_a_live_device_disconnects() -> None:
    controller, connections = _answering_controller()

    async with empty_runtime() as runtime:
        control = OperatorControl(runtime, "shaker_1", _shaker(), None, WorkflowRunMode.LIVE, _SavesAnything(), controller)
        await control.run("disconnect", timeout_seconds=5)

    assert connections.send_to_client.await_count == 1
