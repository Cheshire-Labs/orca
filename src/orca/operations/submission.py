from orca.operations.submission_models import (
    GET_SUBMISSION_ROUTE,
    LIST_SUBMISSIONS_ROUTE,
    PLAN_STARTS_ROUTE,
    SUBMIT_EXECUTION_ROUTE,
    SUBMIT_METHOD_EXECUTION_ROUTE,
)
"""Submission Operations.

`SubmitExecutionOperation` owns the three-path submission dispatch.

`ListSubmissionsOperation` and `GetSubmissionOperation` serve the
`ISubmissionFacade` read methods.

The orchestration lives in `run()`: variable
coercion, run-mode + batch-mode parsing, LabwareGroup tuple
construction, one-shot-vs-multi-group routing, error mapping.

The Pydantic Request IS the wire shape -- binders
deserialize directly into the Request type, no per-surface
wire model in between.
"""

from orca.operations.binding import RestBinding
import dataclasses
import logging
from typing import ClassVar, Protocol, runtime_checkable
from pydantic import BaseModel, JsonValue
from orca.operations.protocol import OperationError
from orca.operations.error_mapping import operator_answer
from orca.modes.run_modes import WorkflowRunMode
from orca.runtime.runtime_interface import ISystemRuntime
from orca.runtime.errors import (
    NotEnoughSpotsError,
    StartLocationsOccupiedError,
)
from orca.workflow_models.start_candidates import StartSpotsTakenError
from orca.operations.state_models import UnsettledSubjectDTO
from orca.runtime.start_plan_lines import StartPlan
from orca.runtime.status_models import SubmissionSnapshot
from orca.workflow_models.submission_modes import BatchMode
from orca.operations.submission_models import (
    GetSubmissionRequest,
    GetSubmissionResponse,
    ListSubmissionsRequest,
    ListSubmissionsResponse,
    MethodExecutionRequest,
    MethodExecutionResponse,
    PlanStartsResponse,
    StartPlanLineDTO,
    SubmitExecutionRequest,
    SubmitExecutionResponse,
)
from orca.operations.wire_models import AcquisitionDTO, LabwareGroupDTO, SubmissionDTO
from orca.runtime.execution_record import ExecutionRecord
from orca.workflow_models.labware_group import (
    AcquisitionValidationError,
    Acquisition,
    BarcodeAcquisition,
    LabwareGroup,
    LabwareGroupMember,
    LocationAcquisition,
    PoolAcquisition,
)
from orca.state.unsettled import UnsettledSubject
from orca.variables.errors import OptionValue


logger = logging.getLogger("orca")


class _SubmissionFacadeProtocol(Protocol):
    async def submit_group(
        self, *,
        workflow_name: str,
        groups: tuple[LabwareGroup, ...] = (),
        variables: dict[str, OptionValue] | None = None,
        batch_mode: BatchMode = BatchMode.STANDALONE,
        operator_id: str | None = None,
        deployment_profile: str | None = None,
        mode: WorkflowRunMode | None = None,
        sim_speedup: float | None = None,
        confirm: bool = False,
    ) -> SubmissionSnapshot: ...

    def list_submissions(
        self, *, execution_id: str | None = None,
    ) -> list[SubmissionSnapshot]: ...

    def get_submission(self, submission_id: str) -> SubmissionSnapshot: ...

    async def plan(
        self, *,
        workflow_name: str,
        groups: tuple[LabwareGroup, ...] = (),
        variables: dict[str, OptionValue] | None = None,
        batch_mode: BatchMode = BatchMode.STANDALONE,
        deployment_profile: str | None = None,
        mode: WorkflowRunMode | None = None,
        sim_speedup: float | None = None,
    ) -> StartPlan: ...


@runtime_checkable
class _RuntimeWithSubmission(Protocol):
    """Narrow capability surface the operation actually uses.

    Same pattern as `system.GetSystemInfoOperation._RuntimeWithRegistry`:
    the Operation declares only what it touches.
    """

    @property
    def submissions(self) -> _SubmissionFacadeProtocol: ...

    async def unsettled_state(self) -> list[UnsettledSubject]: ...

    def get_execution(self, execution_id: str) -> ExecutionRecord: ...


class _SubmissionReadsProtocol(Protocol):
    def list_submissions(
        self, *, execution_id: str | None = None,
    ) -> list[SubmissionSnapshot]: ...

    def get_submission(self, submission_id: str) -> SubmissionSnapshot: ...


@runtime_checkable
class _RuntimeWithSubmissionReads(Protocol):
    """Narrow capability surface for ``ListSubmissions`` / ``GetSubmission``.

    A runtime satisfies it, and so do the check runs, whose submissions outlive their runtimes.
    """

    @property
    def submissions(self) -> _SubmissionReadsProtocol: ...


def _acquisition_from_dto(dto: AcquisitionDTO) -> Acquisition:
    """Map AcquisitionDTO â†’ runtime Acquisition variant."""
    kind = dto.kind
    if kind == "pool":
        return PoolAcquisition()
    if kind == "barcode":
        if not dto.barcode:
            raise AcquisitionValidationError("barcode acquisition requires a 'barcode' field")
        return BarcodeAcquisition(barcode=dto.barcode)
    if kind == "location":
        if not dto.source_location:
            raise AcquisitionValidationError(
                "location acquisition requires a 'source_location' field",
            )
        if dto.verify_barcode is not None:
            raise AcquisitionValidationError(
                "verify_barcode is not supported: nothing reads a barcode when the labware is picked up, "
                "so it cannot be checked. To take a labware by its barcode, use kind 'barcode'.",
            )
        return LocationAcquisition(source_location=dto.source_location)
    raise ValueError(f"unknown acquisition kind: {kind!r}")


def _build_runtime_groups(
    groups: list[LabwareGroupDTO],
) -> tuple[LabwareGroup, ...]:
    """Convert wire groups â†’ runtime LabwareGroup tuple."""
    return tuple(
        LabwareGroup(
            id=g.id,
            members=tuple(
                LabwareGroupMember(
                    thread_template_name=m.thread_template_name,
                    acquisition=_acquisition_from_dto(m.acquisition),
                )
                for m in g.members
            ),
            name=g.name,
        )
        for g in groups
    )


SPOT_REFUSALS = (StartLocationsOccupiedError, StartSpotsTakenError, NotEnoughSpotsError)


def _groups_of(req: SubmitExecutionRequest) -> tuple[LabwareGroup, ...]:
    return _build_runtime_groups(req.groups or [])


async def _plan(submissions: _SubmissionFacadeProtocol, req: SubmitExecutionRequest) -> StartPlan:
    return await submissions.plan(
        workflow_name=req.workflow_name,
        groups=_groups_of(req),
        variables=req.variables,
        batch_mode=BatchMode[req.batch_mode],
        deployment_profile=req.deployment_profile,
        mode=WorkflowRunMode[req.run_mode],
        sim_speedup=req.sim_speedup,
    )


class PlanStartsOperation:
    """Where a submission's plates would start, what stands on each spot, and whether they fit.

    Same body as a submission. Nothing is started or claimed. Refuses as submit does for anything
    but the spots; a refusal over spots is the plan's `refusal`.
    """

    Request: ClassVar[type[BaseModel]] = PLAN_STARTS_ROUTE.request
    Response: ClassVar[type[BaseModel]] = PLAN_STARTS_ROUTE.response
    binding: ClassVar[RestBinding] = PLAN_STARTS_ROUTE.binding

    def __init__(self, runtime: _RuntimeWithSubmission) -> None:
        self._runtime = runtime

    async def run(self, req: SubmitExecutionRequest) -> PlanStartsResponse:
        plan = await _plan(self._runtime.submissions, req)
        return PlanStartsResponse.from_plan(plan)


class SubmitExecutionOperation:
    """Submit a workflow through `submissions.submit_group`. No groups is one default group.

    An error written for an operator answers with its own code; anything else is our bug.
    """

    Request: ClassVar[type[BaseModel]] = SUBMIT_EXECUTION_ROUTE.request
    Response: ClassVar[type[BaseModel]] = SUBMIT_EXECUTION_ROUTE.response
    binding: ClassVar[RestBinding] = SUBMIT_EXECUTION_ROUTE.binding

    def __init__(self, runtime: _RuntimeWithSubmission):
        self._runtime = runtime

    async def _with_the_plan(self, error: OperationError, req: SubmitExecutionRequest) -> OperationError:
        """A refusal over spots carries the plan's lines and how many plates fit, read right after it."""
        try:
            plan = await _plan(self._runtime.submissions, req)
        except Exception:
            logger.warning("could not read the start plan for a refused submission", exc_info=True)
            return error
        lines: list[JsonValue] = [StartPlanLineDTO.from_line(line).model_dump(mode="json") for line in plan.lines]
        return OperationError(error.code, error.message, {"lines": lines, "fits": plan.fits, **(error.extras or {})})

    async def _unsettled_now(self) -> list[UnsettledSubjectDTO]:
        """What a person still owes the system, read once per submission.

        Never raises into the submission: the run was accepted, and failing it
        here would refuse work over a report about work. A read that cannot be
        made is logged and the list comes back empty.
        """
        try:
            return [
                UnsettledSubjectDTO.from_subject(subject)
                for subject in await self._runtime.unsettled_state()
            ]
        except Exception:
            logger.warning(
                "could not read what is unsettled for this submission; the "
                "run was accepted and the list is reported empty",
                exc_info=True,
            )
            return []

    async def run(self, req: SubmitExecutionRequest) -> SubmitExecutionResponse:
        runtime_groups = _groups_of(req)
        try:
            snap = await self._runtime.submissions.submit_group(
                workflow_name=req.workflow_name,
                groups=runtime_groups,
                variables=req.variables,
                batch_mode=BatchMode[req.batch_mode],
                operator_id=req.operator_id,
                deployment_profile=req.deployment_profile,
                mode=WorkflowRunMode[req.run_mode],
                sim_speedup=req.sim_speedup,
                confirm=True,
            )
        except SPOT_REFUSALS as exc:
            raise await self._with_the_plan(operator_answer(exc), req) from exc

        return SubmitExecutionResponse.from_snapshot(
            snap, await self._unsettled_now(),
            self._runtime.get_execution(snap.execution_id).sim_speedup,
        )

# -- ListSubmissionsOperation -----------------------------------------------


def _submission_to_dto(snap: SubmissionSnapshot) -> SubmissionDTO:
    return SubmissionDTO.model_validate(dataclasses.asdict(snap))


class ListSubmissionsOperation:
    Request: ClassVar[type[BaseModel]] = LIST_SUBMISSIONS_ROUTE.request
    Response: ClassVar[type[BaseModel]] = LIST_SUBMISSIONS_ROUTE.response
    binding: ClassVar[RestBinding] = LIST_SUBMISSIONS_ROUTE.binding

    def __init__(self, runtime: _RuntimeWithSubmissionReads):
        self._runtime = runtime

    async def run(
        self, req: ListSubmissionsRequest,
    ) -> ListSubmissionsResponse:
        snaps = self._runtime.submissions.list_submissions(
            execution_id=req.execution_id,
        )
        return ListSubmissionsResponse(
            submissions=[_submission_to_dto(s) for s in snaps],
        )


# -- GetSubmissionOperation -------------------------------------------------


class GetSubmissionOperation:
    Request: ClassVar[type[BaseModel]] = GET_SUBMISSION_ROUTE.request
    Response: ClassVar[type[BaseModel]] = GET_SUBMISSION_ROUTE.response
    binding: ClassVar[RestBinding] = GET_SUBMISSION_ROUTE.binding

    def __init__(self, runtime: _RuntimeWithSubmissionReads):
        self._runtime = runtime

    async def run(
        self, req: GetSubmissionRequest,
    ) -> GetSubmissionResponse:
        snap = self._runtime.submissions.get_submission(req.submission_id)
        return GetSubmissionResponse(submission=_submission_to_dto(snap))


class SubmitMethodExecutionOperation:
    """Run one method standalone, as a synthesized one-method workflow."""

    Request: ClassVar[type[BaseModel]] = SUBMIT_METHOD_EXECUTION_ROUTE.request
    Response: ClassVar[type[BaseModel]] = SUBMIT_METHOD_EXECUTION_ROUTE.response
    binding: ClassVar[RestBinding] = SUBMIT_METHOD_EXECUTION_ROUTE.binding

    def __init__(self, runtime: ISystemRuntime) -> None:
        self._runtime = runtime

    async def run(self, req: MethodExecutionRequest) -> MethodExecutionResponse:
        record = await self._runtime.submissions.submit_method(
            workflow_name=req.workflow_name,
            method_name=req.method_name,
            labware_start=req.labware_start,
            labware_end=req.labware_end,
            variables=req.variables,
            deployment_profile=req.deployment_profile,
            mode=WorkflowRunMode[req.run_mode],
            event_hooks=req.event_hooks,
            sim_speedup=req.sim_speedup,
            confirm=True,
        )
        return MethodExecutionResponse(
            execution_id=record.id,
            workflow_name=record.workflow_name,
            status=record.status.value,
        )

