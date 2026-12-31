"""An execution Operation answers a caller mistake only for a named refusal. A bug of ours escapes as the internal error."""

from collections.abc import Awaitable, Callable
from unittest.mock import AsyncMock, MagicMock

import pytest
from pydantic import BaseModel

from orca.operations.error_mapping import answer_for
from orca.operations.execution import (
    CloseExecutionOperation,
    ExecutionReader,
    ListExecutionsOperation,
    RemoveExecutionOperation,
    SetExecutionSimSpeedupOperation,
    StopExecutionOperation,
)
from orca.operations.execution_models import (
    CloseExecutionRequest,
    ListExecutionsRequest,
    RemoveExecutionRequest,
    SetExecutionSimSpeedupRequest,
    StopExecutionRequest,
)
from orca.resource_models.labware_location_service import LabwareNotTrackedError
from orca.runtime.errors import ExecutionNotFoundError, ExecutionStateRefusedError

BUGS = [ValueError("our bug"), KeyError("our bug"), RuntimeError("our bug")]

Call = Callable[[MagicMock], Awaitable[BaseModel]]


def _close(runtime: MagicMock) -> Awaitable[BaseModel]:
    return CloseExecutionOperation(runtime).run(CloseExecutionRequest(execution_id="e1"))


def _stop(runtime: MagicMock) -> Awaitable[BaseModel]:
    return StopExecutionOperation(runtime).run(StopExecutionRequest(execution_id="e1"))


def _speedup(runtime: MagicMock) -> Awaitable[BaseModel]:
    return SetExecutionSimSpeedupOperation(runtime).run(SetExecutionSimSpeedupRequest(execution_id="e1", sim_speedup=2.0))


def _remove(runtime: MagicMock) -> Awaitable[BaseModel]:
    return RemoveExecutionOperation(runtime).run(RemoveExecutionRequest(execution_id="e1"))


CALLS: dict[str, tuple[str, Call]] = {
    "close": ("submissions.close_execution", _close),
    "stop": ("submissions.stop_execution", _stop),
    "sim_speedup": ("set_execution_sim_speedup", _speedup),
    "remove": ("submissions.remove_execution", _remove),
}


def _runtime_raising(path: str, error: Exception) -> MagicMock:
    runtime = MagicMock()
    owner = runtime.submissions if path.startswith("submissions.") else runtime
    name = path.removeprefix("submissions.")
    setattr(owner, name, (AsyncMock if name == "stop_execution" else MagicMock)(side_effect=error))
    return runtime


@pytest.mark.parametrize("bug", BUGS, ids=lambda b: type(b).__name__)
@pytest.mark.parametrize("route", sorted(CALLS))
async def test_a_bug_in_an_execution_route_is_not_a_caller_mistake(route: str, bug: Exception) -> None:
    path, call = CALLS[route]

    with pytest.raises(type(bug)):
        await call(_runtime_raising(path, bug))


def test_each_execution_refusal_keeps_the_code_the_route_gave_it() -> None:
    for refusal, wire in [
        (ExecutionNotFoundError("e1"), (404, "execution_not_found", {"execution_id": "e1"})),
        (ExecutionStateRefusedError("e1", "Execution 'e1' is RUNNING"), (409, "conflict", {"execution_id": "e1"})),
    ]:
        answer = answer_for(refusal)
        assert answer is not None
        assert (answer.http_status, answer.surface_code(), answer.extras) == wire


def _runtime_with_one_live_run(detail_error: Exception) -> MagicMock:
    runtime = MagicMock()
    runtime.iter_executions.return_value = [MagicMock(id="e1")]
    runtime.get_execution_detail.side_effect = detail_error
    return runtime


async def test_a_live_run_whose_labware_was_cleared_is_listed_from_its_record() -> None:
    listed = await ListExecutionsOperation(
        _runtime_with_one_live_run(LabwareNotTrackedError("No position tracked for labware 'p1'")), AsyncMock(return_value=[]), AsyncMock(return_value=set()),
    ).run(ListExecutionsRequest())

    assert listed.executions == []


async def test_a_bug_reading_a_live_run_is_not_hidden_by_the_list() -> None:
    with pytest.raises(KeyError, match="our bug"):
        await ListExecutionsOperation(
            _runtime_with_one_live_run(KeyError("our bug")), AsyncMock(return_value=[]), AsyncMock(return_value=set()),
        ).run(ListExecutionsRequest())


async def test_a_bug_reading_a_live_run_is_not_hidden_by_the_detail() -> None:
    reader = ExecutionReader(_runtime_with_one_live_run(KeyError("our bug")), AsyncMock(return_value=None), AsyncMock(return_value=set()))

    with pytest.raises(KeyError, match="our bug"):
        await reader.detail("e1")
