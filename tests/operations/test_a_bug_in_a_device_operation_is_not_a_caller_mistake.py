"""A device Operation answers a caller mistake only for a named refusal. A bug of ours escapes as the internal error."""

from unittest.mock import AsyncMock, MagicMock

import pytest

from orca.modes.run_modes import WorkflowRunMode
from orca.operations.device import (
    ClearDeviceFaultOperation,
    CompareDeckOperation,
    ConfirmMountedTipsOperation,
    InitializeDeviceOperation,
    ReconcileDeckOperation,
    SetMountedTipsOperation,
)
from orca.operations.device_models import (
    ClearDeviceFaultRequest,
    CompareDeckRequest,
    ConfirmMountedTipsRequest,
    InitializeDeviceRequest,
    ReconcileDeckRequest,
    SetMountedTipsRequest,
)

BUGS = [ValueError("our bug"), KeyError("our bug")]


def _runtime() -> MagicMock:
    runtime = MagicMock()
    runtime.operator_base_mode.return_value = WorkflowRunMode.LIVE
    return runtime


def _held_devices() -> MagicMock:
    devices = MagicMock()
    held = MagicMock()
    held.__aenter__ = AsyncMock(return_value=held)
    held.__aexit__ = AsyncMock(return_value=None)
    devices.hold.return_value = held
    return devices


@pytest.mark.parametrize("bug", [RuntimeError("our bug"), KeyError("our bug")])
async def test_a_bug_in_a_lifecycle_verb_is_not_a_caller_mistake(bug: Exception) -> None:
    runtime = _runtime()
    runtime.devices.after_lifecycle = AsyncMock(side_effect=bug)
    devices = MagicMock()
    devices.run_named = AsyncMock()

    with pytest.raises(type(bug)):
        await InitializeDeviceOperation(runtime=runtime, devices=devices).run(
            InitializeDeviceRequest(device_id="shaker_1"),
        )


@pytest.mark.parametrize("bug", BUGS)
async def test_a_bug_in_a_reconcile_is_not_a_caller_mistake(bug: Exception) -> None:
    runtime = _runtime()
    runtime.devices.reconcile_deck = AsyncMock(side_effect=bug)

    with pytest.raises(type(bug)):
        await ReconcileDeckOperation(runtime=runtime, devices=_held_devices()).run(
            ReconcileDeckRequest(device_id="lh_1"),
        )


@pytest.mark.parametrize("bug", BUGS)
async def test_a_bug_in_a_deck_compare_is_not_a_caller_mistake(bug: Exception) -> None:
    runtime = _runtime()
    runtime.devices.compare_deck = AsyncMock(side_effect=bug)

    with pytest.raises(type(bug)):
        await CompareDeckOperation(runtime).run(CompareDeckRequest(device_id="lh_1"))


@pytest.mark.parametrize("bug", BUGS)
async def test_a_bug_in_a_mounted_tips_statement_is_not_a_caller_mistake(bug: Exception) -> None:
    runtime = _runtime()
    runtime.devices.set_mounted_tips = AsyncMock(side_effect=bug)

    with pytest.raises(type(bug)):
        await SetMountedTipsOperation(runtime).run(SetMountedTipsRequest(device_id="lh_1", mounted=[]))


@pytest.mark.parametrize("bug", BUGS)
async def test_a_bug_in_a_mounted_tips_confirm_is_not_a_caller_mistake(bug: Exception) -> None:
    runtime = _runtime()
    runtime.devices.confirm_mounted_tips = AsyncMock(side_effect=bug)

    with pytest.raises(type(bug)):
        await ConfirmMountedTipsOperation(runtime).run(ConfirmMountedTipsRequest(device_id="lh_1"))


async def test_a_key_error_in_a_fault_clear_is_not_a_missing_device() -> None:
    runtime = _runtime()
    runtime.devices.clear_fault = AsyncMock(side_effect=KeyError("our bug"))

    with pytest.raises(KeyError):
        await ClearDeviceFaultOperation(runtime).run(ClearDeviceFaultRequest(device_id="arm_1"))
