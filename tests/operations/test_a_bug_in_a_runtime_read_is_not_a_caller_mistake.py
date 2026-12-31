"""A thread read and the reservation routes answer a caller mistake only for a named refusal. A bug escapes."""

from unittest.mock import AsyncMock, MagicMock

import pytest

from tests.operation_answers import answered
from orca.operations.runtime_read_models import CancelReservationRequest, GetThreadRequest, ListReservationsRequest
from orca.operations.runtime_reads import CancelReservationOperation, GetThreadOperation, ListReservationsOperation
from orca.runtime.errors import ExecutionNotFoundError
from orca.system.reservation_manager.errors import ReservationNotFoundError

BUGS = [KeyError("our bug"), ValueError("our bug")]


@pytest.mark.parametrize("bug", BUGS, ids=lambda b: type(b).__name__)
async def test_a_bug_reading_a_live_thread_is_not_hidden_by_the_stored_record(bug: Exception) -> None:
    runtime = MagicMock()
    runtime.threads.get.side_effect = bug
    reader = MagicMock()
    reader.detail = AsyncMock(return_value=None)

    with pytest.raises(type(bug)):
        await GetThreadOperation(runtime, reader).run(GetThreadRequest(execution_id="e1", thread_id="t1"))


@pytest.mark.parametrize("bug", BUGS, ids=lambda b: type(b).__name__)
async def test_a_bug_listing_reservations_is_not_a_caller_mistake(bug: Exception) -> None:
    runtime = MagicMock()
    runtime.iter_executions.return_value = [MagicMock(id="e1")]
    runtime.registry.list_reservations.side_effect = bug

    for request in (ListReservationsRequest(), ListReservationsRequest(execution_id="e1")):
        with pytest.raises(type(bug)):
            await ListReservationsOperation(runtime).run(request)


async def test_a_run_removed_while_the_reservations_are_listed_is_skipped() -> None:
    runtime = MagicMock()
    runtime.iter_executions.return_value = [MagicMock(id="e1")]
    runtime.registry.list_reservations.side_effect = ExecutionNotFoundError("e1")
    runtime.reservations_of_no_run.return_value = []

    listed = await ListReservationsOperation(runtime).run(ListReservationsRequest())

    assert listed.root == []


@pytest.mark.parametrize("bug", BUGS, ids=lambda b: type(b).__name__)
async def test_a_bug_cancelling_a_reservation_is_not_a_caller_mistake(bug: Exception) -> None:
    runtime = MagicMock()
    runtime.registry.cancel_reservation = AsyncMock(side_effect=bug)

    with pytest.raises(type(bug)):
        await CancelReservationOperation(runtime).run(
            CancelReservationRequest(execution_id="e1", reservation_id="r1", reason="stuck"),
        )


@pytest.mark.parametrize(("refusal", "code"), [
    (ExecutionNotFoundError("e1"), "execution_not_found"),
    (ReservationNotFoundError("r1", "Reservation 'r1' not found"), "reservation_not_found"),
])
async def test_each_cancel_refusal_keeps_its_code(refusal: Exception, code: str) -> None:
    runtime = MagicMock()
    runtime.registry.cancel_reservation = AsyncMock(side_effect=refusal)

    with answered() as caught:
        await CancelReservationOperation(runtime).run(
            CancelReservationRequest(execution_id="e1", reservation_id="r1", reason="stuck"),
        )

    assert caught.value.surface_code() == code
