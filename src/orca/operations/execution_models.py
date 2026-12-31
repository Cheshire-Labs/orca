"""Wire models for the execution operations.

Apart from `execution.py` because the Operation classes there take
`ISystemRuntime`, and the CLI reads these models over HTTP without
ever wanting the engine.
"""

from orca.operations.binding import RestBinding, Route
from orca.operations.route_tags import RouteTag
from orca.operations.sim_speedup_field import SimSpeedup
import dataclasses
from typing import Literal
from typing_extensions import Self
from pydantic import BaseModel, ConfigDict, Field
from orca.operations.wire_models import ThreadSnapshotResponse
from orca.runtime.execution_phase import ExecutionPhase
from orca.runtime.execution_record import ExecutionRecord
from orca.runtime.status_models import ExecutionDetail, ThreadSnapshot


class CloseExecutionRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    execution_id: str
    reason: str | None = None


class CloseExecutionResponse(BaseModel):
    """Returned by close_execution; mirrors `SubmissionCloseResult`."""
    model_config = ConfigDict(frozen=True, extra="forbid")
    execution_id: str
    phase: str


class ExecutionRecordModel(BaseModel):
    """Wire shape for a single execution record.

    ``paused`` is separate from ``status`` on purpose: the pause latch is
    orthogonal to the phase, so a stopped run still reports `accepting` or
    `draining`. A surface that reads only the phase shows a run the operator
    stopped as still running, which is what "stop did nothing" looked like.
    """
    model_config = ConfigDict(frozen=True, extra="forbid")
    id: str
    workflow_name: str
    status: str
    error: str | None = None
    paused: bool = False
    pause_reason: str | None = None
    """Who set the latch: `manual` for an operator's stop, `system` when the
    runtime paused itself (a stall, an unresolvable deadlock). A thread that
    stops on an error or a timed-out wait pauses without the latch, so it reads
    not-paused here and is counted in `error_paused_thread_count`."""
    abort_armed: bool = False
    """Whether a second confirmed stop would abort. Set by the first stop
    call, cleared by resume."""
    simulated: bool = False
    """Whether the run is a sim run, so its speed-up can be set.
    False for a LIVE run, a check run and a finished run read back from the store."""
    sim_speedup: float | None = None
    """The sim speed-up in force: 1 is real time. None when a sim run does not wait at all,
    for a LIVE run or a check run, and for a finished run read back from the store, which does not keep it."""
    check_run: bool = False
    """Whether this was a check run, which worked on a copy of the record; read its labware with get-check-run-labware."""
    error_paused_thread_count: int = 0
    """Threads stopped on an error or a timed-out wait, waiting for an operator's
    recovery decision. They leave the run's pause latch unset, so `paused` alone reads False."""

    @classmethod
    def from_record(cls, rec: ExecutionRecord) -> Self:
        return cls(
            id=rec.id,
            workflow_name=rec.workflow_name,
            status=rec.status.value if hasattr(rec.status, "value") else str(rec.status),
            error=rec.error,
            paused=rec.paused,
            pause_reason=rec.pause_reason,
            abort_armed=rec.abort_armed,
            simulated=rec.simulated,
            sim_speedup=rec.sim_speedup,
            check_run=rec.check_run,
        )


class ListExecutionsRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class ListExecutionsResponse(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    executions: list[ExecutionRecordModel]


class GetExecutionDetailRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    execution_id: str


class GetExecutionDetailResponse(BaseModel):
    """Mirrors `ExecutionDetail`. Thread snapshots are surfaced as dicts.
    Counters mirror the dataclass and let polling clients show
    progress without walking the full thread list.
    """
    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str
    workflow_name: str
    status: str
    error: str | None = None
    threads: list[ThreadSnapshotResponse] = []
    total_thread_count: int = 0
    completed_thread_count: int = 0
    active_thread_count: int = 0
    paused: bool = False
    pause_reason: str | None = None
    abort_armed: bool = False
    simulated: bool = False
    sim_speedup: float | None = None
    check_run: bool = False
    """Whether this was a check run, which worked on a copy of the record; read its labware with get-check-run-labware."""

    @classmethod
    def from_detail(cls, detail: ExecutionDetail, *, check_run: bool = False) -> Self:
        # ``detail.status`` may be an ``ExecutionPhase`` enum (when produced
        # by the live runtime, despite the dataclass's ``str`` annotation)
        # or a raw string from the sink-rehydrate path (already mapped
        # through ``ExecutionState.value``). isinstance narrows to the enum
        # so the ``.value`` access is type-safe.
        status_raw = detail.status
        status_value = (
            status_raw.value
            if isinstance(status_raw, ExecutionPhase)
            else str(status_raw)
        )
        return cls(
            id=detail.id,
            workflow_name=detail.workflow_name,
            status=status_value,
            error=detail.error,
            threads=[_thread_snapshot_to_dto(t) for t in detail.threads],
            total_thread_count=detail.total_thread_count,
            completed_thread_count=detail.completed_thread_count,
            active_thread_count=detail.active_thread_count,
            paused=detail.paused,
            pause_reason=detail.pause_reason,
            abort_armed=detail.abort_armed,
            simulated=detail.simulated,
            sim_speedup=detail.sim_speedup,
            check_run=check_run,
        )

    def error_paused_threads(self) -> list[ThreadSnapshotResponse]:
        """Threads stopped on an error or a timed-out wait, as opposed to paused by a person or the system."""
        return [t for t in self.threads if t.pause_reason == "error"]

    def record(self) -> ExecutionRecordModel:
        """The summary row the execution list shows for this execution."""
        return ExecutionRecordModel.model_validate({
            **self.model_dump(include=set(ExecutionRecordModel.model_fields)),
            "error_paused_thread_count": len(self.error_paused_threads()),
        })


class StopExecutionRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    execution_id: str
    confirm: bool = False
    reason: str | None = None


class StopExecutionResponse(BaseModel):
    """Returned by stop_execution -- a two-call confirmed abort.

    ``status`` is ``"armed"`` after the first call (or any call that finds the
    execution not-yet-armed): the execution is paused immediately and abort is
    armed, but NOT aborted -- re-call with ``confirm=true`` to abort, or resume
    to disarm. ``status`` is ``"aborted"`` once a confirmed call on an armed,
    still-paused execution runs the abort.

    ``status`` is ``"already_terminal"`` if the execution had already finished
    (COMPLETED/FAILED/ABORTED) when the stop arrived -- nothing was armed or
    aborted, the call is a no-op.

    ``phase`` carries the ExecutionPhase after the request: a non-terminal
    value (the execution is paused but still ACCEPTING/DRAINING) when armed, the
    accurate terminal ``"aborted"`` when aborted, or the pre-existing terminal
    value for ``already_terminal``. The runtime drains the done-callback before
    returning, so ``phase`` never reports a stale ``"stopping"`` on the abort
    path. Operator surfaces render the message from ``status``.
    """
    model_config = ConfigDict(frozen=True, extra="forbid")
    status: Literal["armed", "aborted", "already_terminal"]
    execution_id: str
    phase: str
    message: str


class SetExecutionSimSpeedupRequest(BaseModel):
    """Change a simulated run's speed-up while it runs. Applies from the next
    instrument command; the one in progress keeps its pace. Refused for a LIVE
    execution, which the hardware paces."""
    model_config = ConfigDict(frozen=True, extra="forbid")
    execution_id: str
    sim_speedup: SimSpeedup = Field(
        ...,
        description="How many times faster than real time, 0.1 to 1000: 1 is real time, 100 a hundred times faster.",
    )


class SetExecutionSimSpeedupResponse(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    execution_id: str
    sim_speedup: float
    message: str


class RemoveExecutionRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    execution_id: str
    reason: str | None = None


class RemoveExecutionResponse(BaseModel):
    """Returned by remove_execution. Status is the literal ``"removed"``."""
    model_config = ConfigDict(frozen=True, extra="forbid")
    status: Literal["removed"] = "removed"
    execution_id: str


def _thread_snapshot_to_dto(snap: ThreadSnapshot) -> ThreadSnapshotResponse:
    """Convert a ThreadSnapshot dataclass to its wire DTO mirror.

    ``ThreadSnapshotResponse`` (orca.operations.wire_models) mirrors ThreadSnapshot
    field-for-field; ``dataclasses.asdict`` recursively flattens
    nested dataclasses (``current_method: MethodSnapshot | None``) so
    ``model_validate`` constructs the full typed DTO without per-field
    extraction.
    """
    return ThreadSnapshotResponse.model_validate(dataclasses.asdict(snap))


CLOSE_EXECUTION_ROUTE = Route(
    CloseExecutionRequest,
    CloseExecutionResponse,
    RestBinding(
        method="POST", path="/executions/{execution_id}/close", tag=RouteTag.EXECUTIONS,
    ),
)


LIST_EXECUTIONS_ROUTE = Route(
    ListExecutionsRequest,
    ListExecutionsResponse,
    RestBinding(
        method="GET", path="/executions", tag=RouteTag.EXECUTIONS,
    ),
)


GET_EXECUTION_DETAIL_ROUTE = Route(
    GetExecutionDetailRequest,
    GetExecutionDetailResponse,
    RestBinding(
        method="GET", path="/executions/{execution_id}", tag=RouteTag.EXECUTIONS,
    ),
)


STOP_EXECUTION_ROUTE = Route(
    StopExecutionRequest,
    StopExecutionResponse,
    RestBinding(
        method="POST", path="/executions/{execution_id}/stop", tag=RouteTag.EXECUTIONS,
        carries_blockers=True,
    ),
)


SET_EXECUTION_SIM_SPEEDUP_ROUTE = Route(
    SetExecutionSimSpeedupRequest,
    SetExecutionSimSpeedupResponse,
    RestBinding(
        method="PUT", path="/executions/{execution_id}/sim-speedup", tag=RouteTag.EXECUTIONS,
    ),
)


REMOVE_EXECUTION_ROUTE = Route(
    RemoveExecutionRequest,
    RemoveExecutionResponse,
    RestBinding(
        method="DELETE", path="/executions/{execution_id}", tag=RouteTag.EXECUTIONS,
    ),
)
