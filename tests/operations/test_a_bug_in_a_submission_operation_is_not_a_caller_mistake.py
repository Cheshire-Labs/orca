"""A submission Operation answers a caller mistake only for a named refusal. A bug of ours escapes as the internal error.

Each named refusal keeps the code and status the route used to give it.
"""

from collections.abc import Awaitable, Callable
from unittest.mock import AsyncMock, MagicMock

import pytest
from pydantic import BaseModel, JsonValue

from tests.operation_answers import answered
from orca.operations.error_mapping import answer_for
from orca.operations.submission import (
    GetSubmissionOperation,
    ListSubmissionsOperation,
    PlanStartsOperation,
    SubmitExecutionOperation,
    SubmitMethodExecutionOperation,
)
from orca.operations.submission_models import (
    GetSubmissionRequest,
    ListSubmissionsRequest,
    MethodExecutionRequest,
    SubmitExecutionRequest,
)
from orca.operations.wire_models import AcquisitionDTO, LabwareGroupDTO, LabwareGroupMemberDTO
from orca.runtime.errors import (
    DeckLayoutRequiredError,
    ExecutionNotFoundError,
    SubmissionNotFoundError,
    SubmissionRefusedError,
    SubmissionRequestRefusedError,
)
from orca.modes.run_modes import WorkflowRunMode
from orca.system.errors import WorkflowNotFoundError
from orca.workflow_models.labware_group import LabwareGroup, LabwareGroupMember, LabwareGroupRefusedError

BUGS = [ValueError("our bug"), KeyError("our bug"), RuntimeError("our bug"), TypeError("our bug")]

Call = Callable[[MagicMock], Awaitable[BaseModel]]

SUBMIT = SubmitExecutionRequest(workflow_name="wf", run_mode="SIM")
METHOD = MethodExecutionRequest(
    workflow_name="wf", method_name="m", labware_start={"p": "a"}, labware_end={"p": "b"}, run_mode="SIM",
)

CALLS: dict[str, tuple[str, Call]] = {
    "submit": ("submit_group", lambda r: SubmitExecutionOperation(r).run(SUBMIT)),
    "plan": ("plan", lambda r: PlanStartsOperation(r).run(SUBMIT)),
    "submit_method": ("submit_method", lambda r: SubmitMethodExecutionOperation(r).run(METHOD)),
    "list": ("list_submissions", lambda r: ListSubmissionsOperation(r).run(ListSubmissionsRequest(execution_id="e1"))),
    "get": ("get_submission", lambda r: GetSubmissionOperation(r).run(GetSubmissionRequest(submission_id="s1"))),
}


def _runtime_raising(facade_method: str, error: Exception) -> MagicMock:
    runtime = MagicMock()
    raising = AsyncMock(side_effect=error) if facade_method in ("submit_group", "plan", "submit_method") else MagicMock(side_effect=error)
    setattr(runtime.submissions, facade_method, raising)
    return runtime


@pytest.mark.parametrize("bug", BUGS, ids=lambda b: type(b).__name__)
@pytest.mark.parametrize("route", sorted(CALLS))
async def test_a_bug_in_a_submission_route_is_not_a_caller_mistake(route: str, bug: Exception) -> None:
    facade_method, call = CALLS[route]

    with pytest.raises(type(bug)):
        await call(_runtime_raising(facade_method, bug))


def _wire(exc: Exception) -> tuple[int, str, dict[str, JsonValue] | None]:
    answer = answer_for(exc)
    assert answer is not None, f"{type(exc).__name__} is answered as our bug"
    return answer.http_status, answer.surface_code(), answer.extras


def test_each_submission_refusal_keeps_the_code_the_route_gave_it() -> None:
    assert _wire(WorkflowNotFoundError("wf")) == (404, "workflow_not_found", {"workflow_name": "wf"})
    assert _wire(SubmissionNotFoundError("s1")) == (404, "submission_not_found", {"submission_id": "s1"})
    assert _wire(ExecutionNotFoundError("e1")) == (404, "execution_not_found", {"execution_id": "e1"})
    assert _wire(SubmissionRefusedError("Runtime is not running"))[:2] == (409, "conflict")
    assert _wire(SubmissionRequestRefusedError("names no labware"))[:2] == (422, "validation_error")
    assert _wire(LabwareGroupRefusedError("duplicate member"))[:2] == (422, "validation_error")
    assert _wire(DeckLayoutRequiredError(WorkflowRunMode.SIM, ["lh"], []))[:2] == (409, "conflict")


@pytest.mark.parametrize("group", [
    lambda: LabwareGroup(id="a:b", members=()),
    lambda: LabwareGroup(id="g", members=(LabwareGroupMember("p"), LabwareGroupMember("p"))),
], ids=["colon_in_id", "duplicate_member"])
def test_a_bad_group_is_a_named_refusal(group: Callable[[], LabwareGroup]) -> None:
    with pytest.raises(LabwareGroupRefusedError):
        group()


@pytest.mark.parametrize("acquisition", [
    AcquisitionDTO(kind="barcode"),
    AcquisitionDTO(kind="location"),
    AcquisitionDTO(kind="location", source_location="a", verify_barcode="bc"),
], ids=["barcode_without_barcode", "location_without_location", "verify_barcode"])
async def test_a_bad_acquisition_is_validation_error_before_the_engine_is_asked(acquisition: AcquisitionDTO) -> None:
    runtime = MagicMock()
    runtime.submissions.submit_group = AsyncMock()
    request = SubmitExecutionRequest(workflow_name="wf", run_mode="SIM", groups=[
        LabwareGroupDTO(id="g", members=[LabwareGroupMemberDTO(thread_template_name="p", acquisition=acquisition)]),
    ])

    with answered() as refused:
        await SubmitExecutionOperation(runtime).run(request)

    assert (refused.value.http_status, refused.value.surface_code()) == (422, "validation_error")
    runtime.submissions.submit_group.assert_not_awaited()
