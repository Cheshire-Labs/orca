"""Custom exceptions for device controller."""

import asyncio
import time

from typing_extensions import Self

from cheshire_drivers.driver_errors import InstrumentOutcome, outcome_of
from pydantic import JsonValue

from orca.device_commands.device_fault import DeviceFault, DeviceFaultOutcome
from orca.operator_error import ErrorCode, OperatorError
from orca.resource_models.error_policy_overrides import PausesUnderAnyPolicyError


class DeviceError(OperatorError, abstract=True):
    """Base exception for device-related errors.

    ``device_fault`` is the fault this failure left on the device, when it left
    one. The controller sets it at the moment it latches, so a caller holding
    only the exception can say which fault its pause is about instead of
    matching on a device name and hoping.

    ``may_have_moved`` is true when the failure came after the device took the
    command and nothing says it moved nothing. The controller sets it where it
    decides the fault, and sets it even when an earlier fault already stands.
    """

    def __init__(self, *args: str) -> None:
        super().__init__(*args)
        self.device_fault: DeviceFault | None = None
        self.may_have_moved = False


class DeviceLockedError(DeviceError):
    """Device is currently locked by another operation.

    Raised when attempting to execute a command on a device that is
    already executing another command. The caller should either:
    - Try a different device (if looking for any device of type)
    - Wait and retry (if must use specific device)
    - Fail and report device busy
    """

    code = ErrorCode.DEVICE_LOCKED
    outcome = InstrumentOutcome.REFUSED


class DeviceOfflineError(DeviceError, PausesUnderAnyPolicyError):
    """Device is not currently connected.

    Raised when attempting to execute a command on a device that is
    not connected to the platform. The device may have disconnected
    or never connected in the first place. In a run it always pauses the
    thread for a decision, whatever the method's failure policy.
    """

    code = ErrorCode.DEVICE_OFFLINE
    outcome = InstrumentOutcome.REFUSED


class CommandLostError(DeviceOfflineError):
    """The device went offline after it took the command, so it may still be moving."""

    outcome = InstrumentOutcome.UNKNOWN


class DeviceUnknownError(DeviceError):
    """Device is neither declared in topology nor connected via the gateway.

    Distinct from :class:`DeviceOfflineError` (which means the device IS
    declared in topology but no connection has registered it). Callers map
    this to a not-found result; offline maps to service-unavailable.
    """

    code = ErrorCode.DEVICE_NOT_FOUND
    outcome = InstrumentOutcome.REJECTED


class CommandTimeoutError(DeviceError):
    """Command did not complete within timeout period.

    Raised when a command is sent to a device but no response is
    received within the specified timeout. This may indicate:
    - Device is unresponsive
    - Command is taking longer than expected
    - Network connectivity issues
    """

    code = ErrorCode.TIMEOUT
    outcome = InstrumentOutcome.UNKNOWN


class CommandOutcomeUnknownError(CommandTimeoutError):
    """No answer came within the command's time limit, so what it did is unknown. An incident says so."""

    def __init__(self, message: str, incident_id: str) -> None:
        super().__init__(f"{message} What it did is unknown; incident {incident_id} says so.")
        self.incident_id = incident_id

    def extras(self) -> dict[str, JsonValue]:
        return {"incident_id": self.incident_id}


class InvalidCommandError(DeviceError):
    """Device type does not support this command.

    Raised when attempting to execute a command that is not supported
    by the device's type. For example, trying to send a 'shake' command
    to a centrifuge.
    """

    code = ErrorCode.VALIDATION_ERROR
    outcome = InstrumentOutcome.REJECTED


class CommandNotSavedError(DeviceError):
    """The command ran on the device, and saving what it did to the record failed.

    Never resend it: the device has already done it. Check the device and state
    what is there.
    """

    code = ErrorCode.COMMAND_NOT_SAVED
    outcome = InstrumentOutcome.UNKNOWN

    @classmethod
    def of(cls, device_name: str, command: str, cause: Exception) -> Self:
        return cls(
            f"{command!r} ran on {device_name!r}, but saving it to the "
            f"record failed ({cause}); do not send it again. Check the device "
            f"and state what it holds."
        )


class MoveNotSavedError(CommandNotSavedError):
    """A pick or place ran, so the plate moved, and saving the command failed."""


class ConfirmationRequiredError(DeviceError):
    """A dangerous vendor command was sent without an explicit confirm.

    The driver's catalog flags every vendor extra it did not declare
    read-safe (`MethodInfo.requires_confirm`); dispatching one requires the
    caller to acknowledge it with ``confirm=True``. Raised before any wire
    send. Callers surface the refusal so a human decides, then re-send with
    the acknowledgement; nothing about the device state changes it.
    """

    code = ErrorCode.CONFIRMATION_REQUIRED
    outcome = InstrumentOutcome.REJECTED


class DeviceNotBroughtUpError(DeviceError):
    """A switch between sim and live could not bring the device up, so an operator command would reach a
    device nobody brought up. Refused until an initialize or a run's start brings it up."""

    code = ErrorCode.DEVICE_NOT_BROUGHT_UP
    outcome = InstrumentOutcome.REFUSED


class DeviceFaultedError(DeviceError):
    """A previous command on this device did not come back clean.

    Raised before any wire send, on engine-dispatched commands only. An
    operator's own commands still reach the device, because looking at it and
    putting it right is what clears the fault.

    Carries the fault so a caller can tell "the driver reported a failure"
    from "no answer came back and the instrument may still be moving".
    """

    code = ErrorCode.DEVICE_FAULTED
    outcome = InstrumentOutcome.REFUSED

    def __init__(self, message: str, fault: DeviceFault) -> None:
        super().__init__(message)
        self.fault = fault
        self.device_fault = fault


class CommandExecutionError(DeviceError):
    """Error returned from the device bridge during command execution.

    These errors originate from device drivers (e.g., PyLabRobot) and are
    safe to expose to API callers. Examples:
    - "Deprecated. Use Cor_96_wellplate_360ul_Fb instead."
    - "Resource 'tips_01' not found on deck"
    - "Cannot pick up tips: no tips at position A1"

    The error_type field contains the exception class name from the device bridge.

    ``instrument_outcome`` is what the driver said the failure left the machine
    in. None means the driver did not say, which the wire contract defines as
    failed.
    """

    code = ErrorCode.COMMAND_ERROR

    def __init__(
        self,
        message: str,
        error_type: str = "CommandError",
        instrument_outcome: InstrumentOutcome | None = None,
    ):
        super().__init__(message)
        self.error_type = error_type
        self.instrument_outcome = instrument_outcome

    def extras(self) -> dict[str, JsonValue]:
        return {"driver_error_type": self.error_type}


def instrument_outcome_of(error: BaseException) -> InstrumentOutcome:
    """What this failure left the instrument in.

    A command the device bridge answered carries what its driver said, and
    ``None`` there is the wire contract for "did not classify". Every other
    error declares it on its class: a driver's own, and each of Orca's, where a
    refusal before the send touched nothing. A cancel may have left it moving.

    One place, read by the controller to decide whether to fault the device and
    by the park to decide whether to wait.
    """
    if isinstance(error, CommandExecutionError):
        if error.instrument_outcome is None:
            return InstrumentOutcome.FAILED
        return error.instrument_outcome
    if isinstance(error, asyncio.CancelledError):
        return InstrumentOutcome.UNKNOWN
    return outcome_of(error)


def error_type_of(error: BaseException) -> str:
    """The class name every record stores for a failure: the driver's own class for a failure the driver raised."""
    if isinstance(error, CommandExecutionError):
        return error.error_type
    return type(error).__name__


def fault_from_error(
    *,
    device_id: str,
    command: str,
    command_id: str,
    error: BaseException,
    outcome: DeviceFaultOutcome,
    execution_id: str | None,
) -> DeviceFault:
    """Build the record from the error that ended the command."""
    return DeviceFault(
        device_id=device_id,
        command=command,
        command_id=command_id,
        outcome=outcome,
        error=str(error) or type(error).__name__,
        error_type=error_type_of(error),
        at=time.time(),
        execution_id=execution_id,
    )


class ModeUnresolvableError(DeviceError):
    """Which world a device is in cannot be determined right now.

    Raised when there is no live system to read the device's topology
    declaration from: the runtime is not built, or a rebuild failed and left
    it torn down. The declaration is what keeps a command off real hardware,
    so a command sent while it is unreadable is refused rather than guessed
    at. Distinct from a device the system simply does not declare, which is
    answerable. Callers map this to service-unavailable; it clears when the
    runtime builds.
    """

    code = ErrorCode.RUNTIME_NOT_READY
    outcome = InstrumentOutcome.REFUSED
