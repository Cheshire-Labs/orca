from typing import Optional

from cheshire_drivers.driver_errors import InstrumentOutcome
from cheshire_drivers.plate_side import PlateOrientation, PlateSide
from pydantic import JsonValue

from orca.operator_error import ErrorCode, InvalidRequestError, NotFoundError, OperatorError, send_with
from orca.resource_models.error_policy_overrides import OverrideWithPauseError
from orca.state.orientation_wire import wire_orientation


class DeviceError(OperatorError, abstract=True):
    """Base class for all device-related errors."""
    def __init__(self, message: str, device_name: Optional[str] = None) -> None:
        self.device_name = device_name
        self.message = message if device_name is None else f"[{device_name}] {message}"
        super().__init__(self.message)


class TeachpointNotFoundError(NotFoundError, ValueError):
    """No teachpoint by that name on the device. Names the ones it has."""

    code = ErrorCode.TEACHPOINT_NOT_FOUND
    outcome = InstrumentOutcome.REJECTED

    def __init__(self, message: str, available_teachpoints: list[str]) -> None:
        super().__init__(message, available_teachpoints=list(available_teachpoints))
        self.available_teachpoints = available_teachpoints


class OrientationNotAllowedError(DeviceError):
    """A command would leave a labware a way round its position does not allow, or cannot set it down at all."""

    code = ErrorCode.ORIENTATION_NOT_ALLOWED
    outcome = InstrumentOutcome.REJECTED

    def __init__(
        self, labware_name: str, position_id: str, orientation: PlateOrientation, allows_turned: bool,
        gripper_at: PlateSide | None = None,
    ) -> None:
        self.labware_name = labware_name
        self.position_id = position_id
        self.orientation = orientation
        self.allows_turned = allows_turned
        self.gripper_at = gripper_at
        if gripper_at is not None:
            why = (
                f"{labware_name} is {orientation.described()}, and the teachpoint at {position_id} has the gripper "
                f"at {gripper_at.value}. A plate held by a long side cannot be set down by a short side, or the reverse"
            )
        else:
            why = f"{labware_name} would sit {orientation.described()} at {position_id}, which does not allow that"
        super().__init__(f"{why}. Turn the plate, or move it to a regrip pad, then state where it is and retry.")

    def extras(self) -> dict[str, JsonValue]:
        turned, held_by = wire_orientation(self.orientation)
        return {
            "position_id": self.position_id, "turned": turned, "held_by": None if held_by is None else held_by.value,
            "gripper_at": None if self.gripper_at is None else self.gripper_at.value,
            "allows_turned": self.allows_turned,
        }


class GripOutOfRangeError(InvalidRequestError, ValueError):
    """An arm was asked to hold labware its gripper cannot close on or open around."""

    code = ErrorCode.VALIDATION_ERROR
    outcome = InstrumentOutcome.REJECTED

    def __init__(self, arm_name: str, labware_type: str, width_mm: float, min_mm: float, max_mm: float) -> None:
        self.arm_name = arm_name
        self.labware_type = labware_type
        self.width_mm = width_mm
        self.min_mm = min_mm
        self.max_mm = max_mm
        super().__init__(
            f"Arm {arm_name!r} cannot hold {labware_type}: it is gripped at {width_mm:g} mm, and the gripper "
            f"holds {min_mm:g} to {max_mm:g} mm (grip_range in devices/{arm_name}.json). "
            f"If the width is wrong, set resource_width in the labware's grip profile.",
            device_id=arm_name, labware_type=labware_type, width_mm=width_mm, min_mm=min_mm, max_mm=max_mm,
        )


class DeviceBusyError(DeviceError, abstract=True):
    """Raised when a device is already in use or staged."""


class SlotOccupiedError(DeviceBusyError):
    """A placement target already holds different labware.

    Subclasses ``DeviceBusyError`` so the engine paths that retry a busy
    target keep catching it. It carries the occupant separately from the
    message so an operator surface can name what to clear instead of only
    reporting that something is in the way.
    """

    code = ErrorCode.SLOT_OCCUPIED
    outcome = InstrumentOutcome.REFUSED

    def __init__(
        self,
        position_id: str,
        existing_labware_name: str,
        existing_template_name: str,
        on_the_way_to: str | None = None,
    ) -> None:
        """`on_the_way_to` is the move's target when `position_id` is a stop before it."""
        self.position_id = position_id
        self.existing_labware_name = existing_labware_name
        self.existing_template_name = existing_template_name
        holds = f"{position_id} already holds {existing_labware_name} (template {existing_template_name})"
        if on_the_way_to is None:
            super().__init__(holds)
        else:
            super().__init__(
                f"The route to {on_the_way_to} stops at {position_id}, and {holds}. "
                f"Move {existing_labware_name} off {position_id}, then send the move again."
            )

    def extras(self) -> dict[str, JsonValue]:
        return {
            "position_id": self.position_id, "existing_labware_name": self.existing_labware_name,
            "existing_template_name": self.existing_template_name,
        }


class MoverAlreadyHoldingError(SlotOccupiedError, OverrideWithPauseError):
    """A mover was asked to pick while its jaws already hold something.

    Almost always a plate left in the jaws by an interrupted move, which the
    engine cannot clear on its own: whether it is still there is a fact only a
    human at the bench can supply. Overrides ``FailurePolicy.ABORT`` to a pause
    so the run stops for that answer instead of dying, and names the remedy,
    because the operator's next move is to say where the plate really is.
    """

    def __init__(
        self, mover_name: str, held_labware_id: str, held_labware_name: str, held_template_name: str,
    ) -> None:
        self.mover_name = mover_name
        self.cli = f"orca labware edit-location {held_labware_id} <position> --reason <reason>"
        super().__init__(
            position_id=f"{mover_name}/gripper",
            existing_labware_name=held_labware_name,
            existing_template_name=held_template_name,
        )
        self.args = (
            f"{mover_name} is already holding {held_labware_name} "
            f"(template {held_template_name}), so it cannot pick. If the jaws are "
            f"really empty, or the plate is somewhere else, say so with `{self.cli}`.",
        )

    def extras(self) -> dict[str, JsonValue]:
        return {**super().extras(), **send_with("POST /api/labware-instances/{labware_id}/edit-location", self.cli)}


class PlateDispenseError(DeviceError):
    """A plate source could not hand out a plate. An empty stacker reaches the operator this way."""

    code = ErrorCode.PLATE_DISPENSE_FAILED

    def __init__(self, source_name: str, cause: Exception) -> None:
        super().__init__(f"{source_name} could not dispense a plate: {cause}")
        self.source_name = source_name
        self.cause = cause

    def extras(self) -> dict[str, JsonValue]:
        return {"device_id": self.source_name}


class LabwareDischargedError(DeviceError, OverrideWithPauseError):
    """An operator forced a thread's labware off the record while the thread still needed it."""

    code = ErrorCode.LABWARE_DISCHARGED

    def __init__(self, labware_name: str) -> None:
        super().__init__(
            f"{labware_name} was discharged while this thread still needs it. "
            f"Abort this thread, or register the labware again and start a new run."
        )
        self.labware_name = labware_name


class CommandTimeoutAbortedError(DeviceError):
    """Raised when an operator aborts a recoverable-timeout-held device command.

    The command exceeded its advertised ``max_seconds`` and the operator chose
    ABORT over extend/mark-complete. Propagates as a normal action failure so
    the workflow's failure policy fires.
    """

    code = ErrorCode.COMMAND_ABORTED
    outcome = InstrumentOutcome.UNKNOWN


class DeviceUnderExternalControlError(DeviceError, OverrideWithPauseError):
    """Raised when an action tries to dispatch against a device that is
    currently under external (gateway / operator) control.

    A hosted device-integration gateway is the higher-priority surface by
    design: it is the troubleshooting path operators (or AI agents) use
    when Orca is stuck or hardware needs hands-on attention. Orca
    workflows back off while gateway control is held so production
    samples don't race against an operator's recovery commands.

    Inherits ``OverrideWithPauseError`` so the action-error handler routes
    to PAUSE regardless of the method's declared ``FailurePolicy``. An
    ``ABORT`` declaration expresses what to do when *the method itself*
    fails; an external hold on the device is not a method failure, so
    the operator (not the workflow author) decides recovery.

    Audit / "why" lives in operations history + the pause UI; this error
    only carries the device name so the operator-facing envelope can
    point at the right resource.
    """

    code = ErrorCode.DEVICE_UNDER_EXTERNAL_CONTROL
    outcome = InstrumentOutcome.REFUSED

    def __init__(self, device_name: str) -> None:
        super().__init__(
            "device is under external (gateway) control",
            device_name=device_name,
        )

    def extras(self) -> dict[str, JsonValue]:
        return {"device_name": self.device_name}


class DeviceStateDivergenceError(DeviceError, OverrideWithPauseError):
    """Raised when a hardware-state reconcile finds a divergence no automatic
    repair can resolve (e.g. a physically seated tip the driver does not track).

    Inherits ``OverrideWithPauseError`` for the same reason external control
    does: the divergence is not a failure of the method being retried, so the
    operator (not the workflow author's FailurePolicy) decides recovery --
    typically ``discard_stranded_tips`` or hands-on resolution at the
    instrument, then resume.
    """

    code = ErrorCode.DEVICE_STATE_DIVERGED
    outcome = InstrumentOutcome.REFUSED


class ReagentRanOutError(DeviceError):
    """The record says a trough cannot supply an aspirate, checked before the device call runs."""

    code = ErrorCode.REAGENT_RAN_OUT
    outcome = InstrumentOutcome.REFUSED

    def __init__(self, labware_name: str, labware_id: str, short_by: float) -> None:
        super().__init__(
            f"{labware_name} is {short_by:g} uL short for this aspirate. "
            f"Refill it, state its volume (orca labware set-volume, or PUT /api/labware-instances/{labware_id}/well-volumes), then RETRY."
        )
        self.labware_name = labware_name
        self.labware_id = labware_id
        self.short_by = short_by

    def extras(self) -> dict[str, JsonValue]:
        return {"labware_id": self.labware_id, "short_by": self.short_by}


class TipsNotPresentError(DeviceError):
    """Raised when a pick's requested positions read empty in the ledger,
    checked before the device call runs.

    On hardware with no tip-detection sensor a pick against an empty
    position would otherwise just fail into thin air with nothing to catch
    it -- this reports the same way a driver's own "no tip detected" failure
    already does, through the normal operation-recovery seam, so the
    operator's fix is identical either way: load tips, correct the ledger
    with ``orca labware set-tips``, then RETRY. Deliberately NOT an
    ``OverrideWithPauseError``: that marker skips the retry seam entirely
    (caught and re-raised before the recovery handler ever sees it), which
    would make RETRY of the call unavailable here.
    """

    code = ErrorCode.TIPS_NOT_PRESENT
    outcome = InstrumentOutcome.REFUSED

    def __init__(
        self, rack_name: str, rack_id: str, missing_positions: list[str], remaining_count: int,
    ) -> None:
        self.rack_name = rack_name
        self.rack_id = rack_id
        self.missing_positions = missing_positions
        self.remaining_count = remaining_count
        self.cli = f"orca labware set-tips {rack_id} --position ... --reason ..."
        positions = ", ".join(missing_positions)
        tip_word = "tip" if remaining_count == 1 else "tips"
        super().__init__(
            f"{rack_name}: positions {positions} read empty in the ledger "
            f"({remaining_count} {tip_word} remain). Load tips and correct it "
            f"with `{self.cli}`, then retry."
        )

    def extras(self) -> dict[str, JsonValue]:
        return {
            "labware_id": self.rack_id, "positions": list(self.missing_positions),
            **send_with("PUT /api/labware-instances/{labware_id}/tips", self.cli),
        }


class HeadNotReadyError(DeviceError):
    """A vendor method was stopped before it was sent: the record does not know the head is empty.
    A DeviceError, so RETRY is on offer once the head is stated. A check run has to be started again."""

    code = ErrorCode.HEAD_NOT_READY
    outcome = InstrumentOutcome.REFUSED

    def __init__(self, device_name: str, why: str, *, in_a_check_run: bool = False) -> None:
        self.cli = f"orca device set-mounted-tips {device_name}"
        then = (
            "then abort that run and start it again, since a check run reads the copy of the record made when "
            "it started" if in_a_check_run else "then retry"
        )
        super().__init__(
            f"a vendor method runs only on a head known to be empty, and {why}. Take any tips off, "
            f"state the head empty with `{self.cli}`, {then}.",
            device_name,
        )

    def extras(self) -> dict[str, JsonValue]:
        return send_with("PUT /api/liquid-handlers/{device_id}/mounted-tips", self.cli)
