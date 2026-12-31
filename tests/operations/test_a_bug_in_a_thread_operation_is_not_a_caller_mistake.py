"""A thread Operation answers a caller mistake only for a named refusal. A bug of ours escapes as the internal error.

Each named refusal keeps the code and fields the route used to build by hand.
"""

from collections.abc import AsyncIterator, Awaitable, Callable
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from pydantic import BaseModel, JsonValue

from orca.operations.error_mapping import answer_for
from orca.operations.scope import ExecutionScope, ThreadScope
from orca.operations.thread import (
    PauseOperation,
    RecoverThreadOperation,
    ResumeOperation,
    SkipActionOperation,
    SkipMethodOperation,
    SpawnThreadOperation,
)
from orca.operations.thread_models import (
    PauseRequest,
    RecoverThreadRequest,
    ResumeRequest,
    SkipActionRequest,
    SkipMethodRequest,
    SpawnThreadRequest,
)
from orca.runtime.errors import ExecutionNotFoundError, ThreadNotFoundError, ThreadTemplateNotFoundError
from orca.system.mutation.errors import MutationRefusedError
from orca.system.mutation.coordinator import MutationCoordinator
from orca.workflow_models.action_template import ActionTemplate
from orca.workflow_models.errors import RecoveryRefusedError
from orca.workflow_models.labware_threads.executing_labware_thread import ExecutingLabwareThread
from orca.workflow_models.method_context import MethodContext
from orca.workflow_models.status_enums import LabwareThreadStatus

BUGS = [ValueError("our bug"), KeyError("our bug"), RuntimeError("our bug")]

Call = Callable[[MagicMock], Awaitable[BaseModel]]

CALLS: dict[str, tuple[str, Call]] = {
    "pause_thread": ("pause", lambda r: PauseOperation(r).run(
        PauseRequest(scope=ThreadScope(execution_id="e1", thread_id="t1")))),
    "pause_execution": ("pause_all", lambda r: PauseOperation(r).run(
        PauseRequest(scope=ExecutionScope(execution_id="e1")))),
    "resume_thread": ("resume", lambda r: ResumeOperation(r).run(
        ResumeRequest(scope=ThreadScope(execution_id="e1", thread_id="t1")))),
    "spawn": ("spawn_thread", lambda r: SpawnThreadOperation(r).run(
        SpawnThreadRequest(execution_id="e1", template_name="tips", reason="r"))),
    "recover": ("recover", lambda r: RecoverThreadOperation(r).run(
        RecoverThreadRequest(execution_id="e1", thread_id="t1", decision="retry", reason="r"))),
    "skip_method": ("skip_method", lambda r: SkipMethodOperation(r).run(
        SkipMethodRequest(execution_id="e1", thread_id="t1", method_name="m", reason="r"))),
    "skip_action": ("skip_action", lambda r: SkipActionOperation(r).run(
        SkipActionRequest(execution_id="e1", thread_id="t1", action_id="a1", reason="r"))),
}


def _runtime_raising(facade_method: str, error: Exception) -> MagicMock:
    runtime = MagicMock()
    runtime.threads.get.return_value = SimpleNamespace(pause_reason="error")
    setattr(runtime.threads, facade_method, AsyncMock(side_effect=error))
    return runtime


@pytest.mark.parametrize("bug", BUGS, ids=lambda b: type(b).__name__)
@pytest.mark.parametrize("route", sorted(CALLS))
async def test_a_bug_in_a_thread_route_is_not_a_caller_mistake(route: str, bug: Exception) -> None:
    facade_method, call = CALLS[route]

    with pytest.raises(type(bug)):
        await call(_runtime_raising(facade_method, bug))


def _wire(exc: Exception) -> tuple[str, dict[str, JsonValue] | None]:
    answer = answer_for(exc)
    assert answer is not None, f"{type(exc).__name__} is answered as our bug"
    return answer.surface_code(), answer.extras


def test_each_thread_refusal_names_its_own_code_and_fields() -> None:
    assert _wire(ExecutionNotFoundError("e1")) == ("execution_not_found", {"execution_id": "e1"})
    assert _wire(ThreadNotFoundError("e1", "t1")) == ("thread_not_found", {"execution_id": "e1", "thread_id": "t1"})
    assert _wire(ThreadTemplateNotFoundError("tips", "wf", ["plate"])) == (
        "thread_template_not_found", {"template_name": "tips"})
    assert _wire(MutationRefusedError("no method to abort"))[0] == "validation_error"
    assert _wire(RecoveryRefusedError("not paused"))[0] == "validation_error"


async def test_an_unknown_thread_is_a_thread_not_found() -> None:
    runtime = _runtime_raising("pause", ThreadNotFoundError("e1", "t1"))

    with pytest.raises(Exception) as refused:
        await CALLS["pause_thread"][1](runtime)

    answer = answer_for(refused.value)
    assert answer is not None and answer.surface_code() == "thread_not_found"


def test_resuming_a_thread_paused_by_an_error_is_a_conflict_that_points_at_recover() -> None:
    thread = MagicMock(name="plate_1", status=LabwareThreadStatus.PAUSED, _last_error=RuntimeError("shaker jammed"))
    with pytest.raises(Exception) as raised:
        ExecutingLabwareThread.resume_from_manual_pause(thread)
    answer = answer_for(raised.value)
    assert answer is not None
    assert (answer.http_status, answer.surface_code()) == (409, "conflict")
    assert "recover_thread" in answer.message


async def test_a_method_body_that_raises_while_its_actions_are_read_keeps_its_text() -> None:
    async def body(ctx: MethodContext) -> AsyncIterator[ActionTemplate]:
        raise KeyError("plate_1")
        yield

    template = MagicMock(func=body)
    template.name = "wash"
    with pytest.raises(Exception) as raised:
        await MutationCoordinator._collect_actions_from_template(MagicMock(), template)
    answer = answer_for(raised.value)
    assert answer is not None
    assert (answer.http_status, answer.surface_code()) == (422, "validation_error")
    assert "wash" in answer.message and "plate_1" in answer.message
