"""Finishing does not move an execution to the store.

`ExecutionReader` asks the runtime first and only reads the persisted record
when the runtime no longer holds the execution. The detail read and the read of
one thread both answer through it. That matters to every
operator surface: the store keeps `pause_reason` and `last_error` per thread and
nothing else, so a surface that assumed a failed run answers from the store would
tell an operator there was no `pause_message` and no method when both are there.
"""

from collections.abc import Awaitable, Callable
from unittest.mock import MagicMock

import pytest

from tests.operation_answers import answered
from orca.runtime.errors import ExecutionNotFoundError
from orca.operations.execution import ExecutionReader, GetExecutionDetailOperation
from orca.operations.execution_models import GetExecutionDetailRequest
from orca.operations.runtime_read_models import GetThreadRequest
from orca.operations.runtime_reads import GetThreadOperation
from orca.runtime.status_models import ExecutionDetail, MethodSnapshot, ThreadSnapshot


def _live_detail() -> ExecutionDetail:
    thread = ThreadSnapshot(
        id="t1",
        name="plate_1-abcd",
        status="PAUSED",
        current_location="shaker_1",
        current_method=MethodSnapshot(
            id="m1",
            name="run_assay_step",
            status="IN_PROGRESS",
            current_action=None,
            completed_action_count=0,
        ),
        completed_method_count=0,
        last_error="RuntimeError: shaker_1 is not connected",
        pause_reason="error",
        completed_methods=(),
        paused_device_command="shake",
        pause_message="device call failed: shake",
    )
    return ExecutionDetail(
        id="exec-1", workflow_name="smc_assay", status="failed", error=None,
        threads=[thread], total_thread_count=1, completed_thread_count=0,
        active_thread_count=0,
    )


def _stored_detail() -> ExecutionDetail:
    """What the persisted record can rebuild: the status fields, and no more."""
    thread = ThreadSnapshot(
        id="t1",
        name="plate_1-abcd",
        status="PAUSED",
        current_location=None,
        current_method=None,
        completed_method_count=0,
        last_error="RuntimeError: shaker_1 is not connected",
        pause_reason="error",
        completed_methods=(),
    )
    return ExecutionDetail(
        id="exec-1", workflow_name="smc_assay", status="failed", error=None,
        threads=[thread], total_thread_count=1, completed_thread_count=0,
        active_thread_count=0,
    )


def _runtime_holding() -> MagicMock:
    runtime = MagicMock()
    runtime.get_execution_detail.return_value = _live_detail()
    return runtime


def _runtime_that_let_go() -> MagicMock:
    runtime = MagicMock()
    runtime.get_execution_detail.side_effect = ExecutionNotFoundError("exec-1")
    runtime.threads.get.side_effect = ExecutionNotFoundError("exec-1")
    return runtime


async def _no_check_runs() -> set[str]:
    return set()


def _reader(
    runtime: MagicMock,
    lookup: Callable[[str], Awaitable[ExecutionDetail | None]],
    check_run_executions: Callable[[], Awaitable[set[str]]] = _no_check_runs,
) -> ExecutionReader:
    return ExecutionReader(runtime, terminal_detail_lookup=lookup, check_run_executions=check_run_executions)


async def _stored(execution_id: str) -> ExecutionDetail | None:
    return _stored_detail()


async def _nowhere(execution_id: str) -> ExecutionDetail | None:
    return None


@pytest.mark.asyncio
async def test_a_finished_execution_the_runtime_still_holds_answers_live() -> None:
    store_reads: list[str] = []

    async def lookup(execution_id: str) -> ExecutionDetail | None:
        store_reads.append(execution_id)
        return _stored_detail()

    op = GetExecutionDetailOperation(_reader(_runtime_holding(), lookup))
    resp = await op.run(GetExecutionDetailRequest(execution_id="exec-1"))

    assert store_reads == [], "the store was read for an execution the runtime still holds"
    thread = resp.threads[0]
    assert thread.pause_message == "device call failed: shake"
    assert thread.paused_device_command == "shake"
    assert thread.current_method is not None


@pytest.mark.asyncio
async def test_only_an_execution_the_runtime_dropped_is_read_from_the_store() -> None:
    async def lookup(execution_id: str) -> ExecutionDetail | None:
        return _stored_detail()

    op = GetExecutionDetailOperation(_reader(_runtime_that_let_go(), lookup))
    resp = await op.run(GetExecutionDetailRequest(execution_id="exec-1"))

    thread = resp.threads[0]
    assert thread.pause_reason == "error"
    assert thread.last_error == "RuntimeError: shaker_1 is not connected"
    assert thread.pause_message is None
    assert thread.paused_device_command is None
    assert thread.current_method is None


@pytest.mark.asyncio
async def test_a_runs_thread_answers_from_the_store_after_a_restart() -> None:
    """A restart empties the live runtime; one thread reads the stored record, as the detail does."""
    runtime = _runtime_that_let_go()
    thread = await GetThreadOperation(runtime, _reader(runtime, _stored)).run(
        GetThreadRequest(execution_id="exec-1", thread_id="t1"),
    )

    assert thread.id == "t1"
    assert thread.last_error == "RuntimeError: shaker_1 is not connected"


@pytest.mark.asyncio
async def test_a_thread_the_runtime_holds_answers_live() -> None:
    runtime = _runtime_holding()
    runtime.threads.get.return_value = _live_detail().threads[0]

    thread = await GetThreadOperation(runtime, _reader(runtime, _nowhere)).run(
        GetThreadRequest(execution_id="exec-1", thread_id="t1"),
    )

    assert thread.pause_message == "device call failed: shake"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("lookup", "thread_id", "code", "extras"),
    [
        (_nowhere, "t1", "execution_not_found", {"execution_id": "exec-1"}),
        (_stored, "t9", "thread_not_found", {"execution_id": "exec-1", "thread_id": "t9"}),
    ],
    ids=["no_run", "no_thread"],
)
async def test_a_thread_read_names_the_run_or_the_thread_that_is_missing(
    lookup: Callable[[str], Awaitable[ExecutionDetail | None]], thread_id: str, code: str, extras: dict[str, str],
) -> None:
    runtime = _runtime_that_let_go()
    with answered() as refused:
        await GetThreadOperation(runtime, _reader(runtime, lookup)).run(
            GetThreadRequest(execution_id="exec-1", thread_id=thread_id),
        )

    assert (refused.value.surface_code(), refused.value.extras) == (code, extras)


@pytest.mark.asyncio
async def test_the_detail_says_whether_the_execution_was_a_check_run() -> None:
    async def one_check_run() -> set[str]:
        return {"exec-1"}

    check_run = await GetExecutionDetailOperation(_reader(_runtime_holding(), _stored, one_check_run)).run(
        GetExecutionDetailRequest(execution_id="exec-1"),
    )
    real = await GetExecutionDetailOperation(_reader(_runtime_holding(), _stored)).run(
        GetExecutionDetailRequest(execution_id="exec-1"),
    )

    assert check_run.check_run is True
    assert real.check_run is False
