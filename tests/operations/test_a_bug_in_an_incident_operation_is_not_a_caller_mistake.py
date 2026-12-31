"""An incident Operation answers a caller mistake only for a named refusal. A bug of ours escapes as the internal error."""

from collections.abc import Awaitable, Callable
from unittest.mock import AsyncMock, MagicMock

import pytest
from pydantic import BaseModel

from orca.operations.error_mapping import answer_for
from orca.operations.incident_models import (
    AbortRecoverableTimeoutRequest,
    AcknowledgeIncidentRequest,
    ExtendRecoverableTimeoutRequest,
    GetIncidentRequest,
    MarkRecoverableTimeoutCompleteRequest,
)
from orca.operations.incidents import (
    AbortRecoverableTimeoutOperation,
    AcknowledgeIncidentOperation,
    ExtendRecoverableTimeoutOperation,
    GetIncidentOperation,
    MarkRecoverableTimeoutCompleteOperation,
)
from orca.runtime.errors import IncidentNotFoundError
from orca.runtime.recoverable_timeout import RecoverableTimeoutNotHeldError

BUGS = [ValueError("our bug"), KeyError("our bug"), RuntimeError("our bug")]

Call = Callable[[MagicMock], Awaitable[BaseModel]]
DECISION = {"operator_name": "op", "reason": "checked the device"}


def _get(runtime: MagicMock) -> Awaitable[BaseModel]:
    return GetIncidentOperation(runtime).run(GetIncidentRequest(incident_id="i1"))


def _acknowledge(runtime: MagicMock) -> Awaitable[BaseModel]:
    return AcknowledgeIncidentOperation(runtime).run(AcknowledgeIncidentRequest(incident_id="i1"))


def _extend(runtime: MagicMock) -> Awaitable[BaseModel]:
    return ExtendRecoverableTimeoutOperation(runtime).run(
        ExtendRecoverableTimeoutRequest(incident_id="i1", additional_seconds=5),
    )


def _abort(runtime: MagicMock) -> Awaitable[BaseModel]:
    return AbortRecoverableTimeoutOperation(runtime).run(AbortRecoverableTimeoutRequest(incident_id="i1", **DECISION))


def _mark_complete(runtime: MagicMock) -> Awaitable[BaseModel]:
    return MarkRecoverableTimeoutCompleteOperation(runtime).run(
        MarkRecoverableTimeoutCompleteRequest(incident_id="i1", **DECISION),
    )


CALLS: dict[str, tuple[str, Call]] = {
    "get": ("get", _get),
    "acknowledge": ("acknowledge", _acknowledge),
    "extend": ("recoverable_timeout_extend", _extend),
    "abort": ("recoverable_timeout_abort", _abort),
    "mark_complete": ("recoverable_timeout_mark_complete", _mark_complete),
}


def _runtime_raising(name: str, error: Exception) -> MagicMock:
    runtime = MagicMock()
    mock = MagicMock if name == "recoverable_timeout_extend" else AsyncMock
    setattr(runtime.incidents, name, mock(side_effect=error))
    return runtime


@pytest.mark.parametrize("bug", BUGS, ids=lambda b: type(b).__name__)
@pytest.mark.parametrize("route", sorted(CALLS))
async def test_a_bug_in_an_incident_route_is_not_a_caller_mistake(route: str, bug: Exception) -> None:
    name, call = CALLS[route]

    with pytest.raises(type(bug)):
        await call(_runtime_raising(name, bug))


def test_each_incident_refusal_keeps_the_code_the_route_gave_it() -> None:
    for refusal, wire in [
        (IncidentNotFoundError("i1"), (404, "incident_not_found", {"incident_id": "i1"})),
        (RecoverableTimeoutNotHeldError("i1", "no held command"), (404, "held_command_not_found", {"incident_id": "i1"})),
    ]:
        answer = answer_for(refusal)
        assert answer is not None
        assert (answer.http_status, answer.surface_code(), answer.extras) == wire
