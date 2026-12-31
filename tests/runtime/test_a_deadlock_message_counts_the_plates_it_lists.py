"""With two executions deadlocked at once, each execution's message counts the plates it lists, not all of them."""

import asyncio
from dataclasses import dataclass, field

import pytest

from orca.runtime.execution_phase import ExecutionPhase
from orca.runtime.stall_detector import StallReport
from orca.runtime.startup import STALL_REQUIRED_STABLE_TICKS
from orca.workflow_models.status_enums import LabwareThreadStatus
from tests.sdk_features.kit import build_world, close_world, new_lab
from tests.sdk_features.test_a_blocked_staging_plate_is_not_carried_back_and_forth import staging_knot_workflow

pytestmark = pytest.mark.asyncio

TWO_KNOTS = {"a1": {"a2"}, "a2": {"a1"}, "b1": {"b2"}, "b2": {"b1"}}


@dataclass(frozen=True)
class _Thread:
    id: str
    name: str
    status: LabwareThreadStatus = LabwareThreadStatus.AWAITING_ACTION_RESERVATION


@dataclass
class _Workflow:
    threads: list[_Thread]

    def peer_waits(self) -> dict[str, list[set[str]]]:
        return {}

    def stuck_with_no_yield(self, peer_waits: dict[str, list[set[str]]], waiting: set[str]) -> dict[str, set[str]]:
        return TWO_KNOTS


@dataclass
class _Execution:
    executing_workflow: _Workflow
    stall_event: asyncio.Event = field(default_factory=asyncio.Event)
    phase: ExecutionPhase = ExecutionPhase.ACCEPTING


def _execution(*thread_ids: str, phase: ExecutionPhase = ExecutionPhase.ACCEPTING) -> _Execution:
    return _Execution(_Workflow([_Thread(thread_id, f"plate_{thread_id}") for thread_id in thread_ids]), phase=phase)


async def test_each_execution_in_a_deadlock_counts_only_its_own_plates(monkeypatch: pytest.MonkeyPatch) -> None:
    lab = new_lab()
    world = await build_world(lab, staging_knot_workflow(lab))
    try:
        runtime = world.runtime
        messages: dict[str, str | None] = {}

        def record(execution_id: str, report: StallReport, message: str | None = None, *, fail_a_check_run: bool = False) -> None:
            messages[execution_id] = message

        with monkeypatch.context() as patch:
            patch.setattr(runtime, "_executions", {"A": _execution("a1", "a2"), "B": _execution("b1", "b2")})
            patch.setattr(runtime, "_handle_stall", record)
            for _ in range(STALL_REQUIRED_STABLE_TICKS):
                runtime._check_for_deadlocks()

        assert set(messages) == {"A", "B"}, messages
        for execution_id, message in messages.items():
            assert message is not None and message.startswith("Deadlock: 2 plates"), message
            assert f"plate_{execution_id.lower()}1" in message, message
    finally:
        await close_world(world)


async def test_an_execution_that_has_ended_is_not_reported(monkeypatch: pytest.MonkeyPatch) -> None:
    lab = new_lab()
    world = await build_world(lab, staging_knot_workflow(lab))
    try:
        runtime = world.runtime
        reported: list[str] = []

        def record(execution_id: str, report: StallReport, message: str | None = None, *, fail_a_check_run: bool = False) -> None:
            reported.append(execution_id)

        with monkeypatch.context() as patch:
            patch.setattr(runtime, "_executions", {"A": _execution("a1", "a2", phase=ExecutionPhase.FAILED)})
            patch.setattr(runtime, "_handle_stall", record)
            for _ in range(STALL_REQUIRED_STABLE_TICKS):
                runtime._check_for_deadlocks()

        assert reported == []
    finally:
        await close_world(world)
