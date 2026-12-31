"""Every error code Orca's REST API sends, and the base class of every error written for an operator."""

from enum import unique
from typing import ClassVar

from pydantic import BaseModel, ConfigDict, JsonValue
from typing_extensions import Self

from orca.str_enum import StrEnum


class WireErrorCode(StrEnum):
    """The base every error-code enum extends. A member is the code string and carries its HTTP status."""

    http_status: int

    def __new__(cls, code: str, http_status: int) -> Self:
        member = str.__new__(cls, code)
        member._value_ = code
        member.http_status = http_status
        return member


@unique
class ErrorCode(WireErrorCode):
    """The codes both servers send."""

    INTERNAL_ERROR = ("internal_error", 500)
    HTTP_ERROR = ("http_error", 400)
    AUTH_ERROR = ("auth_error", 401)
    FORBIDDEN = ("forbidden", 403)
    METHOD_NOT_ALLOWED = ("method_not_allowed", 405)
    SERVICE_NOT_READY = ("service_not_ready", 503)
    RUNTIME_NOT_READY = ("runtime_not_ready", 503)
    TIMEOUT = ("timeout", 504)
    SETUP_FILE_INVALID = ("setup_file_invalid", 500)
    CONFIRMATION_REQUIRED = ("confirmation_required", 400)

    VALIDATION_ERROR = ("validation_error", 422)
    RUN_MODE_REQUIRED = ("run_mode_required", 422)
    DEVICE_HAS_NO_REAL_DRIVER = ("device_has_no_real_driver", 422)
    SIM_SPEEDUP_NOT_APPLICABLE = ("sim_speedup_not_applicable", 422)
    NOTHING_TO_CONFIRM = ("nothing_to_confirm", 422)
    WORK_LOST = ("work_lost", 422)
    PACKAGE_LOAD_FAILED = ("package_load_failed", 400)
    REBUILD_FAILED = ("rebuild_failed", 400)

    ROUTE_NOT_FOUND = ("route_not_found", 404)
    TOPOLOGY_NOT_FOUND = ("topology_not_found", 404)
    WORKFLOW_NOT_FOUND = ("workflow_not_found", 404)
    METHOD_NOT_FOUND = ("method_not_found", 404)
    THREAD_TEMPLATE_NOT_FOUND = ("thread_template_not_found", 404)
    EXECUTION_NOT_FOUND = ("execution_not_found", 404)
    CHECK_RUN_NOT_FOUND = ("check_run_not_found", 404)
    THREAD_NOT_FOUND = ("thread_not_found", 404)
    SUBMISSION_NOT_FOUND = ("submission_not_found", 404)
    MANUAL_STEP_NOT_FOUND = ("manual_step_not_found", 404)
    VARIABLE_NOT_FOUND = ("variable_not_found", 404)
    RESERVATION_NOT_FOUND = ("reservation_not_found", 404)
    INCIDENT_NOT_FOUND = ("incident_not_found", 404)
    HELD_COMMAND_NOT_FOUND = ("held_command_not_found", 404)
    PROFILE_NOT_FOUND = ("profile_not_found", 404)
    LABWARE_NOT_FOUND = ("labware_not_found", 404)
    LABWARE_TYPE_NOT_FOUND = ("labware_type_not_found", 404)
    LABWARE_TEMPLATE_NOT_FOUND = ("labware_template_not_found", 404)
    LOCATION_NOT_FOUND = ("location_not_found", 404)
    DEVICE_NOT_FOUND = ("device_not_found", 404)
    TRANSPORTER_NOT_FOUND = ("transporter_not_found", 404)
    LIQUID_HANDLER_NOT_FOUND = ("liquid_handler_not_found", 404)
    TEACHPOINT_NOT_FOUND = ("teachpoint_not_found", 404)
    DECK_LAYOUT_NOT_FOUND = ("deck_layout_not_found", 404)
    ACCESS_CONFIG_NOT_FOUND = ("access_config_not_found", 404)
    GRIP_PROFILE_NOT_FOUND = ("grip_profile_not_found", 404)
    MOVE_DEFAULTS_NOT_FOUND = ("move_defaults_not_found", 404)
    MOVER_NOT_FOUND = ("mover_not_found", 404)

    CONFLICT = ("conflict", 409)
    ALREADY_EXISTS = ("already_exists", 409)
    RESOURCE_IN_USE = ("resource_in_use", 409)
    ACTIVE_EXECUTIONS_EXIST = ("active_executions_exist", 409)
    EXECUTION_TERMINAL = ("execution_terminal", 409)
    LOCATION_RESERVED = ("location_reserved", 409)
    SLOT_OCCUPIED = ("slot_occupied", 409)
    ORIENTATION_NOT_ALLOWED = ("orientation_not_allowed", 409)
    START_LOCATION_OCCUPIED = ("start_location_occupied", 409)
    BARCODE_IN_USE = ("barcode_in_use", 409)
    MOVER_HOLDS_NOTHING = ("mover_holds_nothing", 409)
    SEED_LABWARE_READ_ONLY = ("seed_labware_read_only", 409)
    SPAWN_INCOMPATIBLE = ("spawn_incompatible", 409)
    REUSE_THREAD_CANNOT_BE_ENTRY = ("reuse_thread_cannot_be_entry", 409)
    SUBMISSION_TO_PAUSED_EXECUTION = ("submission_to_paused_execution", 409)
    SUBMISSION_BLOCKED_BY_ORPHANED_BACKLOG = ("submission_blocked_by_orphaned_backlog", 409)
    RUN_MODE_MISMATCH = ("run_mode_mismatch", 409)
    OTHER_RUN_MODE_ACTIVE = ("other_run_mode_active", 409)
    DEVICES_NOT_READY = ("devices_not_ready", 409)
    DEVICE_INTERFACE_MISMATCH = ("device_interface_mismatch", 409)
    MODE_SWITCH_DURING_RUN = ("mode_switch_during_run", 409)
    CAPTURE_IN_SIM_REFUSED = ("capture_in_sim_refused", 409)
    DEVICE_UNDER_EXTERNAL_CONTROL = ("device_under_external_control", 409)
    DEVICE_LOCKED = ("device_locked", 409)
    NO_ROUTE = ("no_route", 409)
    DEVICE_FAULTED = ("device_faulted", 409)
    DEVICE_NOT_BROUGHT_UP = ("device_not_brought_up", 409)
    TIPS_NOT_PRESENT = ("tips_not_present", 409)
    HEAD_NOT_READY = ("head_not_ready", 409)
    REAGENT_RAN_OUT = ("reagent_ran_out", 409)
    DEVICE_STATE_DIVERGED = ("device_state_diverged", 409)
    LABWARE_DISCHARGED = ("labware_discharged", 409)
    COMMAND_ABORTED = ("command_aborted", 409)

    DEVICE_OFFLINE = ("device_offline", 503)
    COMMAND_ERROR = ("command_error", 502)
    COMMAND_NOT_SAVED = ("command_not_saved", 500)
    POSITION_NOT_SAVED = ("position_not_saved", 500)
    CHANNEL_FAILED = ("channel_failed", 502)
    DRIVER_FAILURE = ("driver_failure", 502)
    POSITION_ERROR = ("position_error", 502)
    MOVE_STOPPED = ("move_stopped", 502)
    BATCH_ERROR = ("batch_error", 502)
    PLATE_DISPENSE_FAILED = ("plate_dispense_failed", 502)


# What a caller reads in place of an error nobody wrote for an operator; the error itself is logged.
INTERNAL_MESSAGE = "internal server error"


class ErrorEnvelope(BaseModel):
    """What `detail` holds in every error response, and what a failed batch command carries."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    code: str
    message: str
    extras: dict[str, JsonValue] | None = None


def message_of(exc: BaseException) -> str:
    """The text an operator should read off a caught exception. `str()` of a KeyError is a repr, so it is unwrapped."""
    if isinstance(exc, KeyError) and exc.args and isinstance(exc.args[0], str):
        return exc.args[0]
    return str(exc)


def send_with(rest: str, cli: str | None) -> dict[str, JsonValue]:
    """The `send_with` extra: the route that does what the message asks, by its template, and the command line."""
    return {"send_with": {"rest": rest, "cli": cli}}


class OperatorError(Exception):
    """An error written for an operator. Its class names the code every surface sends, and its message is shown.

    A class with no code must be declared `abstract=True`; any other fails when its module is imported.
    """

    code: ClassVar[WireErrorCode]

    def __init_subclass__(cls, abstract: bool = False) -> None:
        super().__init_subclass__()
        if not abstract and getattr(cls, "code", None) is None:
            raise TypeError(f"{cls.__qualname__} is an OperatorError with no code; give it one or mark it abstract=True")

    def extras(self) -> dict[str, JsonValue]:
        """The fields a caller gets with the message."""
        return {}

    def operator_message(self) -> str:
        """The message a caller reads."""
        return message_of(self)


class _ErrorKind(OperatorError, abstract=True):
    """A kind of operator error. It holds the message and extras, and says which HTTP statuses its classes may send."""

    statuses: ClassVar[frozenset[int]]

    def __init_subclass__(cls, abstract: bool = False) -> None:
        super().__init_subclass__(abstract=abstract)
        mro = cls.__mro__
        if any(base.__module__ == "builtins" for base in mro[:mro.index(_ErrorKind)]):
            # A builtin first would take over __init__ and __str__, and the kind would hold no extras.
            raise TypeError(f"{cls.__qualname__} lists a builtin exception before its kind; list the kind first")
        if not abstract and cls.code.http_status not in cls.statuses:
            raise TypeError(
                f"{cls.__qualname__} sends {cls.code} ({cls.code.http_status}), which its kind does not allow:"
                f" {sorted(cls.statuses)}"
            )

    def __init__(self, message: str, **extras: JsonValue) -> None:
        super().__init__(message)
        self._extras = extras

    def __str__(self) -> str:
        return str(self.args[0]) if self.args else ""

    def extras(self) -> dict[str, JsonValue]:
        return dict(self._extras)


class NotFoundError(_ErrorKind, abstract=True):
    """The request names something Orca does not have."""

    statuses = frozenset({404})


class InvalidRequestError(_ErrorKind):
    """The request cannot be done as sent; the caller must change it."""

    code = ErrorCode.VALIDATION_ERROR
    statuses = frozenset({400, 422})


class RefusedError(_ErrorKind):
    """The request is valid, but the current state of the lab or run refuses it."""

    code = ErrorCode.CONFLICT
    statuses = frozenset({409})


class FaultError(_ErrorKind, abstract=True):
    """Orca, a device or a setup file failed; the caller did nothing wrong."""

    statuses = frozenset({500, 502, 503, 504})


ERROR_KINDS: tuple[type[_ErrorKind], ...] = (NotFoundError, InvalidRequestError, RefusedError, FaultError)
