"""Every error written for an operator answers every surface with the code its class carries, through one function."""

from collections.abc import Mapping
from pathlib import Path

import pytest
from cheshire_drivers.move_parameters import NoJawWidthForThisGrip
from cheshire_drivers.plate_side import PlateOrientation, PlateSide
from pydantic import JsonValue

from orca.daemon.operation_catalog import DaemonOperationCatalog
from orca.device_commands.exceptions import (
    CommandExecutionError, CommandNotSavedError, CommandOutcomeUnknownError, CommandTimeoutError,
    ConfirmationRequiredError, DeviceLockedError, DeviceNotBroughtUpError, DeviceOfflineError,
    DeviceUnknownError, InvalidCommandError, ModeUnresolvableError, MoveNotSavedError,
)
from orca.device_commands.pipeline import PartialChannelFailureError
from orca.operations.error_mapping import answer_for
from orca.operator_error import ErrorCode, OperatorError, message_of
from orca.resource_models.device_error import (
    CommandTimeoutAbortedError, DeviceStateDivergenceError, DeviceUnderExternalControlError, GripOutOfRangeError,
    LabwareDischargedError, MoverAlreadyHoldingError, OrientationNotAllowedError, PlateDispenseError,
    ReagentRanOutError, SlotOccupiedError, TeachpointNotFoundError, TipsNotPresentError, HeadNotReadyError,
)
from orca.resource_models.grip_height import NoGripHeightForThisLabware
from orca.resource_models.labware_placement import PositionNotSavedError
from orca.resource_models.tube_on_a_deck import TubeOnADeckError
from orca.runtime.danger import ActionDescriptor, ConfirmationRequired, DangerLevel, ParamSpec
from orca.runtime.errors import (
    DeploymentProfileNotFoundError, EndSpotOccupiedError, EventHooksNotInTheWorkflowError,
    LabwareTemplateNotFoundError, LabwareTheMethodDoesNotTakeError, MethodNotFoundError,
    NoLabwareCanOwnTheMethodError, NotEnoughSpotsError, OccupiedSlot, OtherRunModeActiveError, RunModeMismatchError,
    RunModeRequiredError, SimSpeedupNotApplicableError, StartLocationsOccupiedError,
    SubmissionBlockedByOrphanedBacklogError, SubmissionToPausedExecutionError, TopologyCollisionError,
    UnknownLocationError,
)
from orca.runtime.operator.commands import SimulatedDeviceDisconnectError, UnreadableDriverAnswerError
from orca.runtime.setup_files import SetupFileError
from orca.runtime.status_models import WorkflowRunMode
from orca.state.confirm_refusals import ConfirmRefusedError, NothingToConfirmError, WorkLostError
from orca.system.errors import DeviceInitializationError, DevicesNotReadyError
from orca.variables.errors import SubmissionInputsRefusedError, VariableValidationError
from orca.workflow_models.errors import ReuseThreadCannotBeEntryError, SpawnIncompatibleError
from orca.workflow_models.labware_group import AcquisitionValidationError
from orca.workflow_models.start_candidates import StartSpotsTakenError

_SLOT = OccupiedSlot(
    position_id="pad_1", existing_labware_id="lw-1", existing_labware_name="plate 1", existing_template_name="costar",
)
_OCCUPIED: JsonValue = [{
    "position_id": "pad_1", "existing_labware_id": "lw-1", "existing_labware_name": "plate 1",
    "existing_template_name": "costar", "source": "unknown",
}]
_DESCRIPTOR = ActionDescriptor(
    name="labware.edit_location", danger_level=DangerLevel.PHYSICAL, message="move {labware_id}", requires_reason=True,
    parameters=(ParamSpec(name="labware_id", type_name="str", required=True, default=None, description="which"),),
)
_SETUP_PATH = Path("devices/lh.json")
_BLOCKING = {"blocking_execution_id": "ex-1", "blocking_workflow_name": "wf"}
_MODES = {**_BLOCKING, "existing_run_mode": "SIM", "submitted_run_mode": "LIVE"}

Extras = Mapping[str, JsonValue] | None

# The code and fields each error answered with before one function decided them. They must not change.
ANSWERED_BEFORE: list[tuple[Exception, ErrorCode, Extras]] = [
    (DeviceUnknownError("no device 'x'"), ErrorCode.DEVICE_NOT_FOUND, None),
    (DeviceOfflineError("'x' is offline"), ErrorCode.DEVICE_OFFLINE, None),
    (DeviceLockedError("'x' is locked"), ErrorCode.DEVICE_LOCKED, None),
    (DeviceNotBroughtUpError("'x' was not brought up"), ErrorCode.DEVICE_NOT_BROUGHT_UP, None),
    (ConfirmationRequiredError("'x' needs confirm"), ErrorCode.CONFIRMATION_REQUIRED, None),
    (ModeUnresolvableError("no runtime"), ErrorCode.RUNTIME_NOT_READY, None),
    (InvalidCommandError("'x' has no 'shake'"), ErrorCode.VALIDATION_ERROR, None),
    (CommandTimeoutError("'x' timed out"), ErrorCode.TIMEOUT, None),
    (CommandOutcomeUnknownError("'x' timed out.", "inc-1"), ErrorCode.TIMEOUT, {"incident_id": "inc-1"}),
    (CommandExecutionError("no tip at A1", "NoTipError"), ErrorCode.COMMAND_ERROR, {"driver_error_type": "NoTipError"}),
    (CommandNotSavedError("'pick' ran, save failed"), ErrorCode.COMMAND_NOT_SAVED, None),
    (MoveNotSavedError("'pick' ran, save failed"), ErrorCode.COMMAND_NOT_SAVED, None),
    (
        OrientationNotAllowedError("plate 1", "pad_1", PlateOrientation(turned=True), allows_turned=False),
        ErrorCode.ORIENTATION_NOT_ALLOWED,
        {"position_id": "pad_1", "turned": True, "held_by": None, "gripper_at": None, "allows_turned": False},
    ),
    (
        OrientationNotAllowedError(
            "plate 1", "pad_1", PlateOrientation(held_by=PlateSide.ROW_A), False, PlateSide.COLUMN_1,
        ),
        ErrorCode.ORIENTATION_NOT_ALLOWED,
        {"position_id": "pad_1", "turned": None, "held_by": "ROW_A", "gripper_at": "COLUMN_1", "allows_turned": False},
    ),
    (
        SlotOccupiedError("pad_1", "plate 1", "costar"), ErrorCode.SLOT_OCCUPIED,
        {"position_id": "pad_1", "existing_labware_name": "plate 1", "existing_template_name": "costar"},
    ),
    (
        SlotOccupiedError("pad_1", "plate 1", "costar", on_the_way_to="pad_2"), ErrorCode.SLOT_OCCUPIED,
        {"position_id": "pad_1", "existing_labware_name": "plate 1", "existing_template_name": "costar"},
    ),
    (
        DeviceUnderExternalControlError("shaker"), ErrorCode.DEVICE_UNDER_EXTERNAL_CONTROL, {"device_name": "shaker"},
    ),
    (TeachpointNotFoundError("no teachpoint 'p9'", ["p1", "p2"]), ErrorCode.TEACHPOINT_NOT_FOUND,
     {"available_teachpoints": ["p1", "p2"]}),
    (
        GripOutOfRangeError("arm", "costar", 130.0, 70.0, 125.0), ErrorCode.VALIDATION_ERROR,
        {"device_id": "arm", "labware_type": "costar", "width_mm": 130.0, "min_mm": 70.0, "max_mm": 125.0},
    ),
    (PositionNotSavedError("plate 1 saved nowhere", "lw-1"), ErrorCode.POSITION_NOT_SAVED, {"labware_id": "lw-1"}),
    (PositionNotSavedError("nothing saved", None), ErrorCode.POSITION_NOT_SAVED, {"labware_id": None}),
    (TubeOnADeckError("tube 1", "tube_2ml", "deck_1"), ErrorCode.VALIDATION_ERROR, None),
    (NoGripHeightForThisLabware("costar has no resource_height"), ErrorCode.VALIDATION_ERROR, None),
    (NoJawWidthForThisGrip("costar has no resource_length"), ErrorCode.VALIDATION_ERROR, None),
    (TopologyCollisionError("lh", "lh advertises fewer interfaces"), ErrorCode.DEVICE_INTERFACE_MISMATCH,
     {"device_id": "lh"}),
    (
        SimSpeedupNotApplicableError("a LIVE run is not paced", "ex-1"), ErrorCode.SIM_SPEEDUP_NOT_APPLICABLE,
        {"reason": "a LIVE run is not paced", "execution_id": "ex-1"},
    ),
    (RunModeMismatchError("ex-1", "wf", WorkflowRunMode.SIM, WorkflowRunMode.LIVE), ErrorCode.RUN_MODE_MISMATCH,
     _MODES),
    (SubmissionToPausedExecutionError("ex-1", "wf"), ErrorCode.SUBMISSION_TO_PAUSED_EXECUTION, _BLOCKING),
    (SubmissionBlockedByOrphanedBacklogError("ex-1", "wf"), ErrorCode.SUBMISSION_BLOCKED_BY_ORPHANED_BACKLOG,
     _BLOCKING),
    (OtherRunModeActiveError("ex-1", "wf", WorkflowRunMode.SIM, WorkflowRunMode.LIVE),
     ErrorCode.OTHER_RUN_MODE_ACTIVE, _MODES),
    (StartLocationsOccupiedError([_SLOT]), ErrorCode.START_LOCATION_OCCUPIED, {"occupied": _OCCUPIED}),
    (EndSpotOccupiedError("t1", _SLOT), ErrorCode.START_LOCATION_OCCUPIED, {"occupied": _OCCUPIED}),
    (StartSpotsTakenError("t1", {"pad_1": "thread t0"}), ErrorCode.START_LOCATION_OCCUPIED,
     {"held_by": {"pad_1": "thread t0"}}),
    (
        NotEnoughSpotsError("t1", ["pad_1"], needed=2, fits=1, labware_name="costar"),
        ErrorCode.START_LOCATION_OCCUPIED, {"thread_name": "t1", "spots": ["pad_1"], "needed": 2, "fits": 1},
    ),
    (ReuseThreadCannotBeEntryError("t1"), ErrorCode.REUSE_THREAD_CANNOT_BE_ENTRY, {"thread_name": "t1"}),
    (RunModeRequiredError(), ErrorCode.RUN_MODE_REQUIRED, None),
    (
        SpawnIncompatibleError("pad_1", "costar", "greiner"), ErrorCode.SPAWN_INCOMPATIBLE,
        {"location": "pad_1", "expected_template": "costar", "actual_template": "greiner"},
    ),
    (DeploymentProfileNotFoundError("night"), ErrorCode.PROFILE_NOT_FOUND, None),
    (VariableValidationError("n", 3, "too big"), ErrorCode.VALIDATION_ERROR, None),
    (SubmissionInputsRefusedError(["n is required."]), ErrorCode.VALIDATION_ERROR, None),
    (AcquisitionValidationError("barcode b1 not found"), ErrorCode.VALIDATION_ERROR, None),
    (EventHooksNotInTheWorkflowError("wf", ["done"], ["start"]), ErrorCode.VALIDATION_ERROR, None),
    (LabwareTheMethodDoesNotTakeError("m", ["plate"], ["tips"]), ErrorCode.VALIDATION_ERROR,
     {"takes": ["plate"], "not_taken": ["tips"]}),
    (NoLabwareCanOwnTheMethodError("m", ["trough"]), ErrorCode.VALIDATION_ERROR, None),
    (MethodNotFoundError("method 'm' not found"), ErrorCode.METHOD_NOT_FOUND, None),
    (LabwareTemplateNotFoundError("template 'costar' not found"), ErrorCode.LABWARE_TEMPLATE_NOT_FOUND, None),
    (UnknownLocationError("pad_9"), ErrorCode.LOCATION_NOT_FOUND, {"location": "pad_9"}),
    (ConfirmRefusedError("cannot confirm"), ErrorCode.VALIDATION_ERROR, None),
    (NothingToConfirmError("nothing to confirm", settle_with="set-tip-state"), ErrorCode.NOTHING_TO_CONFIRM,
     {"settle_with": "set-tip-state"}),
    (WorkLostError("work lost"), ErrorCode.WORK_LOST, None),
    (SetupFileError(_SETUP_PATH, "not JSON"), ErrorCode.SETUP_FILE_INVALID,
     {"path": str(_SETUP_PATH), "reason": "not JSON"}),
    (
        ConfirmationRequired("labware.edit_location", _DESCRIPTOR, {"labware_id": "lw-1"}),
        ErrorCode.CONFIRMATION_REQUIRED,
        {
            "action_name": "labware.edit_location", "danger_level": "PHYSICAL", "prompt": "move {labware_id}",
            "requires_reason": True,
            "parameters": [
                {"name": "labware_id", "type_name": "str", "required": True, "default": None, "description": "which"},
            ],
            "call_args": {"labware_id": "lw-1"},
        },
    ),
]


@pytest.mark.parametrize("exc, code, extras", ANSWERED_BEFORE, ids=lambda v: type(v).__name__)
def test_an_error_answers_with_the_code_message_and_fields_it_always_sent(
    exc: Exception, code: ErrorCode, extras: Extras,
) -> None:
    answer = answer_for(exc)
    assert answer is not None
    assert (answer.code, answer.http_status, answer.message, answer.extras) == (
        code, code.http_status, message_of(exc), extras,
    )


@pytest.mark.parametrize("exc, message", [
    (
        PartialChannelFailureError([]),
        "liquid handler call had a failed channel and nothing says which channels worked, so no row was saved. "
        "Look at the device and state what it holds.",
    ),
    (UnreadableDriverAnswerError("shape mismatch"), "Driver return shape did not match the wire contract: shape mismatch"),
    (
        DevicesNotReadyError([DeviceInitializationError("lh", RuntimeError("no answer"))]),
        "The run was not started because these devices are not ready. lh: no answer",
    ),
], ids=lambda v: type(v).__name__)
def test_an_error_that_writes_its_own_operator_message_answers_with_it(exc: Exception, message: str) -> None:
    answer = answer_for(exc)
    assert answer is not None and answer.message == message


def test_a_mover_already_holding_answers_as_the_occupied_slot_it_is() -> None:
    answer = answer_for(MoverAlreadyHoldingError("arm", "lw-1", "plate 1", "costar"))
    assert answer is not None and answer.code is ErrorCode.SLOT_OCCUPIED
    assert answer.extras is not None and answer.extras["position_id"] == "arm/gripper"


@pytest.mark.parametrize("exc, code", [
    (HeadNotReadyError("lh", "nothing says what the head holds"), ErrorCode.HEAD_NOT_READY),
    (ReagentRanOutError("trough 1", "lw-9", 12.5), ErrorCode.REAGENT_RAN_OUT),
    (PlateDispenseError("stacker", RuntimeError("empty")), ErrorCode.PLATE_DISPENSE_FAILED),
    (DeviceStateDivergenceError("a seated tip the driver does not track"), ErrorCode.DEVICE_STATE_DIVERGED),
    (LabwareDischargedError("plate 1"), ErrorCode.LABWARE_DISCHARGED),
    (CommandTimeoutAbortedError("operator aborted 'shake'"), ErrorCode.COMMAND_ABORTED),
], ids=lambda v: type(v).__name__)
def test_an_engine_error_no_list_named_answers_with_its_own_code_and_full_message(
    exc: Exception, code: ErrorCode,
) -> None:
    answer = answer_for(exc)
    assert answer is not None
    assert (answer.code, answer.message) == (code, message_of(exc))
    assert answer.http_status < 500 or code is ErrorCode.PLATE_DISPENSE_FAILED


def test_a_route_that_knows_the_device_names_it_unless_the_error_already_does() -> None:
    offline = answer_for(DeviceOfflineError("'x' is offline"), device_id="lh")
    grip = answer_for(GripOutOfRangeError("arm", "costar", 130.0, 70.0, 125.0), device_id="lh")
    assert offline is not None and offline.extras == {"device_id": "lh"}
    assert grip is not None and grip.extras is not None and grip.extras["device_id"] == "arm"


def test_an_error_nobody_wrote_for_an_operator_has_no_answer() -> None:
    assert answer_for(ValueError("internal detail")) is None
    assert answer_for(KeyError("x")) is None


def test_an_operator_error_without_a_code_fails_when_its_class_is_written() -> None:
    with pytest.raises(TypeError, match="no code"):
        class _Forgot(OperatorError):
            pass

    class _Base(OperatorError, abstract=True):
        pass

    class _Coded(_Base):
        code = ErrorCode.CONFLICT

    assert answer_for(_Coded("x")) is not None


def _served_routes() -> set[str]:
    return {
        f"{entry.op_class.binding.method} {entry.op_class.binding.url}"
        for entry in DaemonOperationCatalog().entries()
    }


@pytest.mark.parametrize("exc, rest, cli", [
    (MoverAlreadyHoldingError("arm", "lw-1", "plate 1", "costar"),
     "POST /api/labware-instances/{labware_id}/edit-location",
     "orca labware edit-location lw-1 <position> --reason <reason>"),
    (TipsNotPresentError("rack 1", "lw-2", ["A1"], 0),
     "PUT /api/labware-instances/{labware_id}/tips",
     "orca labware set-tips lw-2 --position ... --reason ..."),
    (HeadNotReadyError("lh", "nothing says what the head holds"),
     "PUT /api/liquid-handlers/{device_id}/mounted-tips",
     "orca device set-mounted-tips lh"),
    (SimulatedDeviceDisconnectError("shaker1"),
     "PUT /api/devices/{device_id}/mode",
     "orca device mode shaker1 LIVE"),
], ids=lambda v: type(v).__name__ if isinstance(v, Exception) else "")
def test_advice_names_a_route_that_is_served_and_the_command_line(exc: Exception, rest: str, cli: str) -> None:
    answer = answer_for(exc)
    assert answer is not None and answer.extras is not None
    assert answer.extras["send_with"] == {"rest": rest, "cli": cli}
    assert rest in _served_routes()
    assert f"`{cli}`" in answer.message
