"""A variable Operation answers a caller mistake only for a named refusal. A bug of ours escapes as the internal error."""

from collections.abc import Awaitable, Callable
from unittest.mock import AsyncMock, MagicMock

import pytest
from pydantic import BaseModel

from tests.operation_answers import answered
from orca.operations.error_mapping import answer_for
from orca.operations.variable_models import (
    GetVariableRequest,
    SetSubmissionVariableRequest,
    SetVariableRequest,
    UnsetSubmissionVariableRequest,
    UnsetVariableRequest,
)
from orca.operations.variables import (
    GetVariableOperation,
    SetSubmissionVariableOperation,
    SetVariableOperation,
    UnsetSubmissionVariableOperation,
    UnsetVariableOperation,
)
from orca.runtime.errors import ExecutionNotFoundError
from orca.variables.errors import VariableScopeNotFoundError

Call = Callable[[MagicMock], Awaitable[BaseModel]]


def _get(runtime: MagicMock) -> Awaitable[BaseModel]:
    return GetVariableOperation(runtime).run(GetVariableRequest(execution_id="e1", name="n"))


def _set(runtime: MagicMock) -> Awaitable[BaseModel]:
    return SetVariableOperation(runtime).run(SetVariableRequest(execution_id="e1", name="n", value=1))


def _unset(runtime: MagicMock) -> Awaitable[BaseModel]:
    return UnsetVariableOperation(runtime).run(UnsetVariableRequest(execution_id="e1", name="n"))


def _set_submission(runtime: MagicMock) -> Awaitable[BaseModel]:
    return SetSubmissionVariableOperation(runtime).run(
        SetSubmissionVariableRequest(execution_id="e1", submission_id="s1", name="n", value=1),
    )


def _unset_submission(runtime: MagicMock) -> Awaitable[BaseModel]:
    return UnsetSubmissionVariableOperation(runtime).run(
        UnsetSubmissionVariableRequest(execution_id="e1", submission_id="s1", name="n"),
    )


CALLS: dict[str, tuple[str, Call]] = {
    "get": ("explain", _get),
    "set": ("set", _set),
    "unset": ("unset", _unset),
    "set_submission": ("set_submission", _set_submission),
    "unset_submission": ("unset_submission", _unset_submission),
}


def _runtime_raising(name: str, error: Exception, *, recorded: bool = False) -> MagicMock:
    runtime = MagicMock()
    setattr(runtime.variables, name, MagicMock(side_effect=error))
    runtime.get_execution.side_effect = ExecutionNotFoundError("e1")
    runtime.execution_records.contains = AsyncMock(return_value=recorded)
    return runtime


@pytest.mark.parametrize("route", sorted(CALLS))
async def test_a_bug_in_a_variable_route_is_not_a_caller_mistake(route: str) -> None:
    name, call = CALLS[route]

    with pytest.raises(KeyError, match="our bug"):
        await call(_runtime_raising(name, KeyError("our bug")))


@pytest.mark.parametrize("route", sorted(CALLS))
async def test_an_execution_the_store_does_not_hold_is_not_found(route: str) -> None:
    name, call = CALLS[route]

    with answered() as caught:
        await call(_runtime_raising(name, VariableScopeNotFoundError("e1")))

    assert (caught.value.code.value, caught.value.extras) == ("execution_not_found", {"execution_id": "e1"})


@pytest.mark.parametrize("route", ["set", "unset", "set_submission", "unset_submission"])
async def test_a_write_to_an_ended_execution_is_refused_as_ended(route: str) -> None:
    name, call = CALLS[route]

    with answered() as caught:
        await call(_runtime_raising(name, VariableScopeNotFoundError("e1"), recorded=True))

    assert caught.value.code.value == "execution_terminal"


def test_a_run_the_variables_no_longer_hold_is_an_execution_not_found_in_plain_words() -> None:
    answer = answer_for(VariableScopeNotFoundError("exec-1"))
    assert answer is not None
    assert (answer.surface_code(), answer.message) == ("execution_not_found", "Execution 'exec-1' not found")
