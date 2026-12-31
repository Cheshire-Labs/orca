"""Every exception class in orca is an OperatorError, so every surface answers it with its code, or is listed here with why not.

A new exception class fails this test until it picks one: carry a code, or join a list below with a reason.
"""

import importlib
import pkgutil

import pytest

import orca
from orca.operator_error import ERROR_KINDS, ErrorCode, NotFoundError, OperatorError

NOT_FAILURES: dict[str, str] = {
    "orca.operations.protocol.OperationError": "the answer itself, built from an OperatorError or by an Operation",
    "orca.resource_models.error_policy_overrides.PausesUnderAnyPolicyError": "marker base that sets the failure policy",
    "orca.resource_models.error_policy_overrides.OverrideWithPauseError": "marker base that sets the failure policy",
    "orca.workflow_models.actions.operation_recovery.OperationDecisionSignal": "carries an operator's decision out of an action",
    "orca.system.reservation_manager.errors.AcquisitionYieldRequested": "tells a deadlocked acquisition to yield",
    "orca.system.reservation_manager.errors.MoveAbandonedError": "the caller withdrew its own move request",
    "orca.workflow_models.method.SharedRendezvousResolved": "a shared method's owner published the slot",
    "orca.workflow_models.method.MethodResolutionAbortedError": "a shared method was aborted while a contributor waited",
    "orca.workflow_models.labware_threads.executing_labware_thread._SharedActionPausedError":
        "the last_error a contributor shows while the owner's action is paused",
    "orca.workflow_models.labware_threads.executing_labware_thread._ThreadAbortedSignal": "unwinds an aborted thread",
    "orca.workflow_models.labware_threads.executing_labware_thread._ThreadStopSignal": "unwinds a stopped thread",
    "orca.resource_models.labware_location_service.LabwareNotTrackedError":
        "a read of a run whose labware was cleared falls back to the run's stored record",
    "orca.cli.control_plane.ControlPlaneError": "raised in the CLI process, which prints it; no server sends it",
    "orca.cli.control_plane.BackendNotResolvedError": "raised in the CLI process, which prints it; no server sends it",
}

OUR_BUGS: dict[str, str] = {
    "orca.workflow_models.action_state_machine.InvalidActionTransition": "a transition the table does not allow",
    "orca.workflow_models.labware_threads.thread_state_machine.InvalidThreadTransition": "a transition the table does not allow",
    "orca.workflow_models.method_state_machine.InvalidMethodTransition": "a transition the table does not allow",
    "orca.workflow_models.actions.util.DoubleAssignmentError": "a labware slot bound twice",
    "orca.workflow_models.errors.SpawnContextUnavailableError": "a reuse-bind fired with no workflow attached",
    "orca.resource_models.labware.ContentsUnbound": "a labware read before the record bound it",
    "orca.state.placement.NotClaimed": "a placement transition from a state that cannot make it",
    "orca.state.mounted.MalformedTipRecord": "a stored record whose channels and positions do not pair",
    "orca.state.command_operations.ChannelFailureNotReadError": "a channel failure the pipeline turns into its own answer",
    "orca.state.command_operations.UnreadCommandError": "a command with no reader for what it did",
    "orca.driver_management.device_factory_context.NoDeviceFactoryError": "a device built outside a server",
    "orca.runtime.log_store_writer.RecordQueueFullError": "the log writer's queue was full; logged, never answered",
}

RUN_AND_BUILD_FAILURES: dict[str, str] = {
    name: "reaches the operator as a paused thread's or a failed build's error, never as a route's answer"
    for name in (
        "orca.resource_models.capacity.CapacityExceededError",
        "orca.resource_models.error_policy_overrides.WrongPartnerPlateError",
        "orca.resource_models.labware.TemplateCategoryMismatch",
        "orca.system.reservation_manager.errors.ActionReservationTimeoutError",
        "orca.system.reservation_manager.errors.UnresolvableDeadlockError",
        "orca.system.system_map.RouteGraphMissingTeachpointError",
        "orca.system.workflow_registration.LabwareTemplateConflictError",
        "orca.system.errors.DeviceInitializationError",
        "orca.runtime.stall_detector.SystemStallError",
        "orca.runtime.startup.RuntimeStartTimeoutError",
        "orca.runtime.package_import.PackageFileError",
        "orca.sdk.build.TrackedDeviceInterpreterError",
        "orca.events.event_name.InvalidEventNameError",
        "orca.devices.devices.DeckLabwareIdentityError",
        "orca.devices.devices.GantryWillNotParkError",
        "orca.gateway.remote_drivers.GantryParkingNotSupportedError",
        "orca.gateway.remote_drivers.GripperMotionNotSupportedError",
        "orca.gateway.remote_drivers.RunProtocolNotSupportedError",
        "orca.state.contents.ContentsUnknown",
        "orca.state.contents.NotEnoughTips",
        "orca.state.placement.PlacementConflict",
        "orca.variables.errors.VariableTypeError",
        "orca.variables.expression.ExpressionError",
        "orca.workflow_models.actions.device_call_dispatcher.NotAWorkflowCommandError",
        "orca.workflow_models.actions.move_action.LabwareNotAtSourceError",
        "orca.workflow_models.errors.AutoSpawnFailedError",
        "orca.workflow_models.errors.BackToStartNeedsASpotPerReceiverError",
        "orca.workflow_models.errors.CoLabwareLostError",
        "orca.workflow_models.errors.ImmovableThreadCannotBeEntryError",
        "orca.workflow_models.errors.SpawnDidNotPlaceError",
        "orca.workflow_models.errors.TransitLabwareMissingDeckSiteError",
        "orca.workflow_models.method_template.MethodTemplateNameCollisionError",
        "orca.workflow_models.thread_template.ThreadTemplateNameCollisionError",
        "orca.workflow_models.thread_template.DeckSiteEndRequiresLeaveInPlaceError",
    )
}

ANSWERED_BY_HAND: dict[str, str] = {
    name: "a route answers it through an except that picks the code by hand; it is to become an OperatorError"
    for name in (
        "orca.operations.teachpoint_transfer.NamesTaken",
        "orca.operations.teachpoint_transfer.RowRefused",
        "orca.operations.teachpoint_transfer.RowsRefused",
        "orca.resource_models.labware_catalog_protocol.LabwareNotFound",
        "orca.runtime.access_config_store.AccessConfigInUseError",
        "orca.runtime.code_injection.CodeInjectionError",
        "orca.runtime.code_injection.CodeValidationError",
        "orca.runtime.labware_catalog_service.LabwareCatalogConflict",
        "orca.runtime.labware_catalog_service.LabwareGeometryInvalid",
        "orca.runtime.labware_catalog_service.SeedLabwareReadOnly",
        "orca.runtime.package_import.PackageLoadError",
        "orca.runtime.runtime_holder.RuntimeBusyError",
        "orca.runtime.runtime_holder.RuntimeNotReadyError",
        "orca.runtime.setup_files.SetupEntryExistsError",
        "orca.runtime.setup_files.SetupEntryMissingError",
        "orca.runtime.teachpoint_resolver.InvalidPositionError",
        "orca.system.reservation_manager.errors.NoRouteError",
        "orca.variables.errors.UndefinedVariableError",
    )
}

LISTS = (NOT_FAILURES, OUR_BUGS, RUN_AND_BUILD_FAILURES, ANSWERED_BY_HAND)


def _orca_exception_classes() -> set[type[BaseException]]:
    for module in pkgutil.walk_packages(orca.__path__, "orca."):
        if not module.name.endswith("__main__"):
            importlib.import_module(module.name)
    found: set[type[BaseException]] = set()
    pending: list[type[BaseException]] = [BaseException]
    while pending:
        for sub in pending.pop().__subclasses__():
            if sub not in found:
                found.add(sub)
                pending.append(sub)
    return {cls for cls in found if cls.__module__.startswith("orca.")}


def _name(cls: type[BaseException]) -> str:
    return f"{cls.__module__}.{cls.__qualname__}"


def test_every_orca_exception_is_an_operator_error_or_listed_with_its_reason() -> None:
    not_operator_errors = {_name(c) for c in _orca_exception_classes() if not issubclass(c, OperatorError)}
    listed = {name for entries in LISTS for name in entries}
    assert sorted(not_operator_errors - listed) == [], "give each a code, or list it here with a reason"
    assert sorted(listed - not_operator_errors) == [], "listed, but gone or now an OperatorError: delete the entry"


def test_no_class_is_in_two_lists() -> None:
    names = [name for entries in LISTS for name in entries]
    assert len(names) == len(set(names))


DEVICE_FAMILIES = ("orca.device_commands.exceptions.DeviceError", "orca.resource_models.device_error.DeviceError")


def test_every_operator_error_is_of_one_kind_or_a_device_error() -> None:
    device_bases = tuple(c for c in _orca_exception_classes() if _name(c) in DEVICE_FAMILIES)
    operator_errors = [c for c in _orca_exception_classes() if issubclass(c, OperatorError) and c is not OperatorError and c not in ERROR_KINDS and _name(c) != "orca.operator_error._ErrorKind"]
    no_kind = sorted(
        _name(c) for c in operator_errors
        if not issubclass(c, device_bases) and sum(issubclass(c, kind) for kind in ERROR_KINDS) != 1
    )
    assert no_kind == [], "put each under one of NotFoundError, InvalidRequestError, RefusedError, FaultError"


def test_a_kind_refuses_a_class_whose_code_it_does_not_allow() -> None:
    with pytest.raises(TypeError, match="does not allow"):
        class _WrongStatus(NotFoundError):
            code = ErrorCode.CONFLICT


def test_a_kind_keeps_a_builtin_base_listed_after_it() -> None:
    class _Missing(NotFoundError, KeyError):
        code = ErrorCode.THREAD_NOT_FOUND

    error = _Missing("thread 't1' not found", thread_id="t1")
    assert isinstance(error, KeyError)
    assert str(error) == "thread 't1' not found"
    assert error.extras() == {"thread_id": "t1"}


def test_a_kind_refuses_a_builtin_base_listed_before_it() -> None:
    with pytest.raises(TypeError, match="list the kind first"):
        class _KindAfterBuiltin(KeyError, NotFoundError):
            code = ErrorCode.THREAD_NOT_FOUND
