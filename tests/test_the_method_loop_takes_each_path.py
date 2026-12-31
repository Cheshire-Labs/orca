"""The thread's method loop and its co-labware wait: each early exit, retry and pause."""

import asyncio
from unittest.mock import AsyncMock, MagicMock

import pytest

from orca.resource_models.device_error import LabwareDischargedError
from orca.resource_models.labware import LabwareInstance
from orca.resource_models.location import Location
from orca.resource_models.plate_pad import PlatePad
from orca.system.reservation_manager.errors import (
    AcquisitionYieldRequested,
    UnresolvableDeadlockContext,
    UnresolvableDeadlockError,
)
from orca.workflow_models.labware_threads.co_labware_coordinator import (
    CoLabwareCoordinator,
    CoLabwareWaitOutcome,
)
from orca.workflow_models.labware_threads.executing_labware_thread import (
    ExecutingLabwareThread,
    _ThreadAbortedSignal,
    _ThreadStopSignal,
)
from orca.workflow_models.labware_threads.thread_state_machine import ThreadEvent
from orca.workflow_models.method import SharedRendezvousResolved
from orca.workflow_models.status_enums import FailurePolicy, MethodStatus, PauseSite, RecoveryDecision
from tests.thread_builder import a_labware_thread_instance, build_executing_thread

pytestmark = pytest.mark.asyncio


class _Run:
    """A thread on mocks whose pauses answer with the decisions given, recording what it does."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, *decisions: RecoveryDecision) -> None:
        self.deck = Location("deck", resource=PlatePad("deck"))
        location_service = MagicMock()
        location_service.get.return_value = self.deck
        self.thread: ExecutingLabwareThread = build_executing_thread(
            thread=a_labware_thread_instance(labware=LabwareInstance("plate_96", "96_well")),
            event_bus=MagicMock(),
            move_handler=MagicMock(),
            status_manager=MagicMock(),
            actions_resolver=MagicMock(),
            labware_location_service=location_service,
        )
        self.fired: list[ThreadEvent] = []
        self.pauses: list[tuple[PauseSite, ThreadEvent]] = []
        self.manual_pauses = 0
        self.completed = False
        self._decisions = list(decisions)
        monkeypatch.setattr(self.thread, "_fire", self.fired.append)
        monkeypatch.setattr(self.thread, "_pause_for_error", self._pause_for_error)
        monkeypatch.setattr(self.thread, "_handle_manual_pause", self._handle_manual_pause)
        monkeypatch.setattr(self.thread, "_handle_thread_completion", self._handle_thread_completion)
        monkeypatch.setattr(self.thread, "_name_my_partners_or_pause", AsyncMock())
        monkeypatch.setattr(self.thread, "_publish_owner_slot_outcome_on_exit", MagicMock())

    async def _pause_for_error(
        self, error: Exception, message: str, site: PauseSite,
        event: ThreadEvent = ThreadEvent.ERROR_PAUSE,
    ) -> RecoveryDecision:
        del error, message
        self.pauses.append((site, event))
        return self._decisions.pop(0)

    async def _handle_manual_pause(self) -> None:
        self.manual_pauses += 1

    async def _handle_thread_completion(self) -> None:
        self.completed = True

    def lane(self, *steps: MagicMock | BaseException, skip: bool = False) -> MagicMock:
        lane = MagicMock()
        lane.should_skip.return_value = skip
        lane.next = AsyncMock(side_effect=[*steps, StopAsyncIteration()])
        self.thread._method_lane = lane
        return lane

    def owned_action(self, owner_id: str | None = None) -> MagicMock:
        action = MagicMock()
        action.action.location = self.deck
        action.action.reservation.thread_id = owner_id or self.thread.id
        action.action.missing_input_report.return_value = []
        action.execute = AsyncMock()
        self.thread._assigned_action = action
        return action


def _a_method(*actions: MagicMock | BaseException) -> MagicMock:
    """A method whose lookups return ``actions`` and then report it has none left."""
    method = MagicMock()
    method.is_wait_step = False
    method.was_skipped = False
    method.was_aborted = False
    method.status = MethodStatus.COMPLETED
    method.completed.is_set.return_value = False
    method.shared_coord.is_contributor.return_value = False
    method.consume_next_unresolved_action = AsyncMock(side_effect=[*actions, None])
    method.exit_signal = asyncio.Event()
    return method


def _a_deadlock() -> UnresolvableDeadlockError:
    return UnresolvableDeadlockError(UnresolvableDeadlockContext(
        requesting_thread_id="t", requesting_labware_id="lw", blocking_position_id="lh",
        blocking_thread_id="b", blocking_labware_id="blw", reason="r", hint="h",
    ))


async def test_a_thread_step_error_under_the_abort_policy_is_raised_without_a_pause(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    run = _Run(monkeypatch)
    monkeypatch.setattr(run.thread, "_effective_failure_policy", lambda: FailurePolicy.ABORT)
    run.lane(RuntimeError("body failed"))

    with pytest.raises(RuntimeError, match="body failed"):
        await run.thread._run_method_loop()

    assert run.pauses == []
    assert run.thread._failed_under_abort_policy


async def test_a_retried_thread_step_asks_the_lane_again(monkeypatch: pytest.MonkeyPatch) -> None:
    run = _Run(monkeypatch, RecoveryDecision.RETRY)
    lane = run.lane(RuntimeError("body failed"))

    await run.thread._run_method_loop()

    assert run.pauses == [(PauseSite.THREAD_STEP, ThreadEvent.ERROR_PAUSE)]
    assert lane.next.await_count == 2
    assert run.completed


@pytest.mark.parametrize(("decision", "raised"), [
    (RecoveryDecision.ABORT_METHOD, RuntimeError),
    (RecoveryDecision.ABORT_THREAD, _ThreadAbortedSignal),
])
async def test_a_thread_step_error_the_operator_does_not_retry_ends_the_loop(
    monkeypatch: pytest.MonkeyPatch, decision: RecoveryDecision, raised: type[Exception],
) -> None:
    run = _Run(monkeypatch, decision)
    run.lane(RuntimeError("body failed"))

    with pytest.raises(raised):
        await run.thread._run_method_loop()

    assert not run.completed


async def test_a_method_that_cannot_be_marked_skipped_runs(monkeypatch: pytest.MonkeyPatch) -> None:
    run = _Run(monkeypatch)
    method = _a_method()
    method.mark_skipped.side_effect = ValueError("already in progress")
    run.lane(method, skip=True)

    await run.thread._run_method_loop()

    method.consume_next_unresolved_action.assert_awaited_once()
    assert run.thread.completed_methods == [method]


async def test_a_pause_asked_for_during_a_skipped_method_is_taken_before_the_next(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    run = _Run(monkeypatch)
    method = _a_method()
    method.was_skipped = True
    method.status = MethodStatus.SKIPPED
    run.lane(method)
    run.thread._pause_request_event.set()

    await run.thread._run_method_loop()

    method.consume_next_unresolved_action.assert_not_awaited()
    assert run.manual_pauses == 1
    assert run.thread.methods_done_with == [method]


async def test_only_a_method_that_ran_to_the_end_is_listed_as_completed(monkeypatch: pytest.MonkeyPatch) -> None:
    run = _Run(monkeypatch)
    ran = _a_method()
    skipped = _a_method()
    skipped.was_skipped = True
    skipped.status = MethodStatus.SKIPPED
    cut_short = _a_method()
    cut_short.status = MethodStatus.PARTIAL_COMPLETE
    run.lane(ran, skipped, cut_short)

    await run.thread._run_method_loop()

    assert run.thread.completed_methods == [ran]
    assert run.thread.methods_done_with == [ran, skipped, cut_short]


async def test_reading_methods_done_with_cannot_mutate_the_threads_list(monkeypatch: pytest.MonkeyPatch) -> None:
    run = _Run(monkeypatch)
    ran = _a_method()
    skipped = _a_method()
    skipped.was_skipped = True
    skipped.status = MethodStatus.SKIPPED
    run.lane(ran, skipped)

    await run.thread._run_method_loop()

    run.thread.methods_done_with.clear()
    assert run.thread.methods_done_with == [ran, skipped]


async def test_a_pause_asked_for_during_a_method_is_taken_once_it_completes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    run = _Run(monkeypatch)
    method = _a_method()
    run.lane(method)
    run.thread._pause_request_event.set()

    await run.thread._run_method_loop()

    assert run.manual_pauses == 1
    assert run.thread.assigned_method is None


async def test_a_failed_action_lookup_the_operator_retries_looks_again(monkeypatch: pytest.MonkeyPatch) -> None:
    run = _Run(monkeypatch, RecoveryDecision.RETRY)
    method = _a_method(RuntimeError("lookup failed"))
    run.lane(method)

    await run.thread._run_method_loop()

    assert run.pauses == [(PauseSite.ACTION_RESOLUTION, ThreadEvent.ERROR_PAUSE)]
    assert ThreadEvent.RECOVERY_RETRY in run.fired
    assert method.consume_next_unresolved_action.await_count == 2
    assert run.completed


async def test_a_failed_action_lookup_the_operator_continues_past_is_raised(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    run = _Run(monkeypatch, RecoveryDecision.CONTINUE)
    run.lane(_a_method(RuntimeError("lookup failed")))

    with pytest.raises(RuntimeError, match="lookup failed"):
        await run.thread._run_method_loop()


@pytest.mark.parametrize("decision", [RecoveryDecision.ABORT_ACTION, RecoveryDecision.ABORT_METHOD])
async def test_a_narrow_abort_of_a_failed_action_lookup_ends_the_thread(
    monkeypatch: pytest.MonkeyPatch, decision: RecoveryDecision,
) -> None:
    run = _Run(monkeypatch, decision)
    method = _a_method(RuntimeError("lookup failed"))
    run.lane(method)

    with pytest.raises(_ThreadAbortedSignal):
        await run.thread._run_method_loop()

    method.consume_next_unresolved_action.assert_awaited_once()
    assert not run.completed


async def test_an_outcome_the_owner_published_before_binding_is_followed_without_a_pause(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    run = _Run(monkeypatch)
    outcome = MagicMock()
    followed = MagicMock()
    monkeypatch.setattr(run.thread, "_react_to_shared_outcome", followed)
    method = _a_method(MagicMock())
    method.resolve_current_action = AsyncMock(side_effect=SharedRendezvousResolved(outcome))
    run.lane(method)

    await run.thread._run_method_loop()

    followed.assert_called_once_with(outcome)
    assert run.pauses == []
    assert method.consume_next_unresolved_action.await_count == 2


async def test_an_acquisition_yield_vacates_the_site_then_looks_again(monkeypatch: pytest.MonkeyPatch) -> None:
    run = _Run(monkeypatch)
    vacate = AsyncMock()
    monkeypatch.setattr(run.thread, "_vacate_for_acquisition_yield", vacate)
    method = _a_method(MagicMock())
    method.resolve_current_action = AsyncMock(side_effect=AcquisitionYieldRequested("yield"))
    run.lane(method)

    await run.thread._run_method_loop()

    vacate.assert_awaited_once()
    assert method.consume_next_unresolved_action.await_count == 2


async def test_a_retried_deadlock_is_recorded_and_looks_again(monkeypatch: pytest.MonkeyPatch) -> None:
    run = _Run(monkeypatch, RecoveryDecision.RETRY)
    recorded = MagicMock()
    monkeypatch.setattr(run.thread, "_record_unresolvable_deadlock", recorded)
    method = _a_method(MagicMock())
    method.resolve_current_action = AsyncMock(side_effect=_a_deadlock())
    run.lane(method)

    await run.thread._run_method_loop()

    recorded.assert_called_once()
    assert run.pauses == [(PauseSite.DEADLOCK, ThreadEvent.UNRESOLVABLE_DEADLOCK)]
    assert ThreadEvent.RECOVERY_RETRY in run.fired
    assert method.consume_next_unresolved_action.await_count == 2


async def test_a_stop_while_reserving_the_device_ends_the_loop_without_a_pause(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    run = _Run(monkeypatch)
    method = _a_method(MagicMock())
    method.resolve_current_action = AsyncMock(side_effect=_ThreadStopSignal())
    run.lane(method)

    with pytest.raises(_ThreadStopSignal):
        await run.thread._run_method_loop()

    assert run.pauses == []


def _co_labware_outcomes(
    monkeypatch: pytest.MonkeyPatch, *outcomes: CoLabwareWaitOutcome,
) -> list[CoLabwareWaitOutcome]:
    remaining = list(outcomes)
    waited: list[CoLabwareWaitOutcome] = []

    async def wait(**_: asyncio.Event | float | None) -> CoLabwareWaitOutcome:
        waited.append(remaining.pop(0))
        return waited[-1]

    monkeypatch.setattr(CoLabwareCoordinator, "wait", staticmethod(wait))
    return waited


def _abort_once_the_co_labware_arrives(monkeypatch: pytest.MonkeyPatch, method: MagicMock) -> None:
    async def arrived_then_aborted(**_: asyncio.Event | float | None) -> CoLabwareWaitOutcome:
        method.exit_signal.set()
        return CoLabwareWaitOutcome.CO_LABWARE_PRESENT

    monkeypatch.setattr(CoLabwareCoordinator, "wait", staticmethod(arrived_then_aborted))


async def test_an_abort_after_the_co_labware_arrives_leaves_the_action_unrun_and_gives_back_the_device(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    run = _Run(monkeypatch)
    action = run.owned_action()
    method = _a_method()
    run.thread._assigned_method = method
    _abort_once_the_co_labware_arrives(monkeypatch, method)

    await run.thread._handle_thread_at_assigned_action_location()

    action.execute.assert_not_awaited()
    action.action.release_reservation.assert_called_once()
    assert run.thread.assigned_action is None


async def test_an_abort_after_the_co_labware_arrives_keeps_a_device_this_thread_does_not_hold(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    run = _Run(monkeypatch)
    action = run.owned_action(owner_id="another-thread")
    method = _a_method()
    run.thread._assigned_method = method
    _abort_once_the_co_labware_arrives(monkeypatch, method)

    await run.thread._handle_thread_at_assigned_action_location()

    action.execute.assert_not_awaited()
    action.action.release_reservation.assert_not_called()
    assert run.thread.assigned_action is action


async def test_a_pause_while_awaiting_co_labware_is_taken_and_the_wait_resumes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    run = _Run(monkeypatch)
    run.owned_action()
    run.thread._assigned_method = _a_method()
    run.thread._pause_request_event.set()
    waited = _co_labware_outcomes(
        monkeypatch, CoLabwareWaitOutcome.PAUSE_REQUESTED, CoLabwareWaitOutcome.METHOD_EXIT,
    )

    await run.thread._handle_thread_at_assigned_action_location()

    assert run.manual_pauses == 1
    assert len(waited) == 2


async def test_a_pause_cancelled_before_it_is_taken_waits_again_without_pausing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    run = _Run(monkeypatch)
    run.owned_action()
    run.thread._assigned_method = _a_method()
    waited = _co_labware_outcomes(
        monkeypatch, CoLabwareWaitOutcome.PAUSE_REQUESTED, CoLabwareWaitOutcome.METHOD_EXIT,
    )

    await run.thread._handle_thread_at_assigned_action_location()

    assert run.manual_pauses == 0
    assert len(waited) == 2


@pytest.mark.parametrize(("owner_is_this_thread", "released"), [(True, 1), (False, 0)])
async def test_a_stop_while_awaiting_co_labware_ends_the_thread_and_gives_back_only_its_own_device(
    monkeypatch: pytest.MonkeyPatch, owner_is_this_thread: bool, released: int,
) -> None:
    run = _Run(monkeypatch)
    action = run.owned_action(owner_id=None if owner_is_this_thread else "another-thread")
    run.thread._assigned_method = _a_method()
    _co_labware_outcomes(monkeypatch, CoLabwareWaitOutcome.STOP_REQUESTED)

    with pytest.raises(_ThreadStopSignal):
        await run.thread._handle_thread_at_assigned_action_location()

    assert action.action.release_reservation.call_count == released
    assert run.thread.assigned_action is None


async def test_a_lost_signal_for_labware_this_action_does_not_need_waits_again(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    run = _Run(monkeypatch)
    run.owned_action()
    method = _a_method()
    method.shared_coord.take_lost_labware.return_value = []
    run.thread._assigned_method = method
    lost = AsyncMock()
    monkeypatch.setattr(run.thread, "_pause_for_labware_that_will_not_come", lost)
    waited = _co_labware_outcomes(
        monkeypatch, CoLabwareWaitOutcome.CO_LABWARE_LOST, CoLabwareWaitOutcome.METHOD_EXIT,
    )

    await run.thread._handle_thread_at_assigned_action_location()

    lost.assert_not_awaited()
    assert len(waited) == 2


async def test_a_discharged_plate_fails_the_action_without_running_it(monkeypatch: pytest.MonkeyPatch) -> None:
    run = _Run(monkeypatch)
    action = run.owned_action()
    run.thread._assigned_method = _a_method()
    run.thread._labware_discharged = True
    errors: list[Exception] = []

    async def handle_action_error(error: Exception) -> None:
        errors.append(error)

    monkeypatch.setattr(run.thread, "_handle_action_error", handle_action_error)
    _co_labware_outcomes(monkeypatch, CoLabwareWaitOutcome.CO_LABWARE_PRESENT)

    await run.thread._handle_thread_at_assigned_action_location()

    action.execute.assert_not_awaited()
    assert [type(error) for error in errors] == [LabwareDischargedError]


async def test_lost_co_labware_the_operator_skips_leaves_the_action_unrun_without_waiting_again(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    run = _Run(monkeypatch)
    action = run.owned_action()
    method = _a_method()
    method.shared_coord.take_lost_labware.return_value = ["partner_plate"]
    run.thread._assigned_method = method
    lost = AsyncMock()
    monkeypatch.setattr(run.thread, "_pause_for_labware_that_will_not_come", lost)
    waited = _co_labware_outcomes(monkeypatch, CoLabwareWaitOutcome.CO_LABWARE_LOST)

    await run.thread._handle_thread_at_assigned_action_location()

    lost.assert_awaited_once()
    action.execute.assert_not_awaited()
    assert len(waited) == 1
