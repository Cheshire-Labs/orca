"""Each error Orca raises for a device command says what it left the instrument in.

A refusal raised before the command is sent touched nothing: `refused` when the lab's current state stops the
same request, `rejected` when the request does not fit the system as set up. Only a command that was sent can
read `unknown`.
"""

import importlib
import pkgutil

import orca
import pytest
from cheshire_drivers.driver_errors import InstrumentOutcome

from orca.device_commands import exceptions as device_commands
from orca.device_commands.exceptions import CommandExecutionError, instrument_outcome_of
from orca.devices.driver_refusal import is_busy_refusal
from orca.operations.device_commands import ClaimedCommandByNameError, LifecycleCommandByNameError
from orca.resource_models import device_error as resource_models
from orca.resource_models.grip_height import NoGripHeightForThisLabware
from orca.resource_models.tube_on_a_deck import TubeOnADeckError
from orca.runtime.errors import TopologyCollisionError
from orca.runtime.operator.commands import (
    EngineOnlyCommandError,
    NotATransporterError,
    ReachInAtNoKnownSiteError,
    SimulatedDeviceDisconnectError,
)

REFUSED = InstrumentOutcome.REFUSED
REJECTED = InstrumentOutcome.REJECTED
UNKNOWN = InstrumentOutcome.UNKNOWN
FAILED = InstrumentOutcome.FAILED

OUTCOMES: dict[type[Exception], InstrumentOutcome] = {
    device_commands.DeviceLockedError: REFUSED,
    device_commands.DeviceOfflineError: REFUSED,
    device_commands.DeviceFaultedError: REFUSED,
    device_commands.DeviceNotBroughtUpError: REFUSED,
    device_commands.ModeUnresolvableError: REFUSED,
    resource_models.SlotOccupiedError: REFUSED,
    resource_models.MoverAlreadyHoldingError: REFUSED,
    resource_models.DeviceUnderExternalControlError: REFUSED,
    resource_models.DeviceStateDivergenceError: REFUSED,
    resource_models.ReagentRanOutError: REFUSED,
    resource_models.TipsNotPresentError: REFUSED,
    resource_models.HeadNotReadyError: REFUSED,
    device_commands.DeviceUnknownError: REJECTED,
    device_commands.ConfirmationRequiredError: REJECTED,
    device_commands.InvalidCommandError: REJECTED,
    LifecycleCommandByNameError: REJECTED,
    ClaimedCommandByNameError: REJECTED,
    EngineOnlyCommandError: REJECTED,
    SimulatedDeviceDisconnectError: REJECTED,
    ReachInAtNoKnownSiteError: REJECTED,
    NotATransporterError: REJECTED,
    resource_models.OrientationNotAllowedError: REJECTED,
    resource_models.TeachpointNotFoundError: REJECTED,
    resource_models.GripOutOfRangeError: REJECTED,
    TubeOnADeckError: REJECTED,
    NoGripHeightForThisLabware: REJECTED,
    TopologyCollisionError: REJECTED,
    device_commands.CommandLostError: UNKNOWN,
    device_commands.CommandTimeoutError: UNKNOWN,
    device_commands.CommandOutcomeUnknownError: UNKNOWN,
    device_commands.CommandNotSavedError: UNKNOWN,
    device_commands.MoveNotSavedError: UNKNOWN,
    resource_models.CommandTimeoutAbortedError: UNKNOWN,
    resource_models.PlateDispenseError: FAILED,
    resource_models.LabwareDischargedError: FAILED,
}


def _every_device_error() -> set[type[Exception]]:
    for module in pkgutil.walk_packages(orca.__path__, "orca."):
        importlib.import_module(module.name)
    found: set[type[Exception]] = set()
    pending: list[type[Exception]] = [device_commands.DeviceError, resource_models.DeviceError]
    while pending:
        for sub in pending.pop().__subclasses__():
            if sub not in found:
                found.add(sub)
                pending.append(sub)
    # A bridge failure reports what the driver said; DeviceBusyError is abstract.
    return found - {CommandExecutionError, resource_models.DeviceBusyError}


@pytest.mark.parametrize("cls", list(OUTCOMES), ids=lambda cls: cls.__name__)
def test_each_device_error_says_what_it_left_the_instrument_in(cls: type[Exception]) -> None:
    assert instrument_outcome_of(cls.__new__(cls)) is OUTCOMES[cls]


def test_every_device_error_is_listed() -> None:
    assert _every_device_error() - set(OUTCOMES) == set()


def test_orcas_own_refusal_is_not_a_handler_saying_not_now() -> None:
    """Only a driver's refusal makes a park wait; Orca's own refusal waits on an operator."""
    assert not is_busy_refusal(device_commands.DeviceLockedError("held"))
    assert is_busy_refusal(CommandExecutionError("tips on", error_type="Busy", instrument_outcome=REFUSED))
