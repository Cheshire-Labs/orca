"""Labware an operator places before its thread starts is the labware that thread runs on."""

import pytest

import orca.orca as orca
from orca.devices.device_interfaces import IProtocolRunner
from orca.resource_models.labware import CanContinueFn, LabwareInstance
from orca.state.records import DeclaredTracking
from orca.workflow_models.action_context import ActionContext
from orca.workflow_models.method_context import MethodContext
from orca.workflow_models.status_enums import RecoveryDecision
from orca.workflow_models.thread_context import ThreadContext
from orca.workflow_models.workflow_context import WorkflowContext
from orca.workflow_models.workflow_templates import WorkflowTemplate
from tests.sdk_features.kit import (
    PLATE_SITE, SECOND_PLATE_SITE, SHELVES, Lab, build_world, close_world, labware_of, new_lab, plate_template,
    recover, run_to_pause, submit, wait_for_the_end,
)

pytestmark = [pytest.mark.asyncio, pytest.mark.timeout(120)]


def _combine(
    lab: Lab, second_starts: str | list[str] = "pad_2", second_can_continue: CanContinueFn | None = None,
) -> WorkflowTemplate:
    first, second = plate_template("first"), plate_template("second", can_continue_fn=second_can_continue)

    @orca.action(device=lab.lh, inputs=[first, second], deck_positions={first: PLATE_SITE, second: SECOND_PLATE_SITE})
    async def combine(ctx: ActionContext) -> None:
        await ctx.device(IProtocolRunner).run_protocol("Combine.hsl", {})

    @orca.method
    async def combine_method(ctx: MethodContext):
        yield combine

    @orca.thread(labware=first, start="pad_1", end="pad_1")
    async def first_journey(ctx: ThreadContext):
        yield combine_method

    @orca.thread(labware=second, start=second_starts, end=second_starts)
    async def second_journey(ctx: ThreadContext):
        yield orca.join(allows=[combine_method])

    @orca.workflow(name="combine")
    def workflow(wf: WorkflowContext) -> None:
        wf.start(first_journey)
        wf.thread(second_journey)

    return workflow


@pytest.mark.slow
@pytest.mark.timeout(120)
async def test_a_joining_thread_runs_on_the_labware_placed_at_its_start_before_it_existed() -> None:
    lab = new_lab()
    world = await build_world(lab, _combine(lab))
    try:
        first = await world.runtime.labware.register("first", location="pad_1", confirm=True)
        second = await world.runtime.labware.register("second", location="pad_2", confirm=True)

        execution_id = await submit(world)
        ended = await wait_for_the_end(world, execution_id, timeout=30.0)

        assert set(ended.values()) == {"COMPLETED"}, ended
        assert labware_of(world, execution_id, "first") == [first.id]
        assert labware_of(world, execution_id, "second") == [second.id]
    finally:
        await close_world(world)


@pytest.mark.slow
@pytest.mark.timeout(120)
async def test_a_joining_thread_with_a_start_list_runs_on_the_labware_placed_at_one_of_its_spots() -> None:
    lab = new_lab()
    world = await build_world(lab, _combine(lab, second_starts=["pad_2", SHELVES[0]]))
    try:
        first = await world.runtime.labware.register("first", location="pad_1", confirm=True)
        second = await world.runtime.labware.register("second", location=SHELVES[0], confirm=True)

        execution_id = await submit(world)
        ended = await wait_for_the_end(world, execution_id, timeout=30.0)

        assert set(ended.values()) == {"COMPLETED"}, ended
        assert labware_of(world, execution_id, "first") == [first.id]
        assert labware_of(world, execution_id, "second") == [second.id]
    finally:
        await close_world(world)


async def _used_up(_labware: LabwareInstance, _demand: DeclaredTracking | None) -> bool:
    return False


async def test_a_refused_used_up_labware_gives_back_the_start_spot_it_was_claimed_on() -> None:
    """The operator swaps in fresh labware and retries; the spot must not still read taken by a thread never made."""
    lab = new_lab()
    world = await build_world(lab, _combine(lab, second_starts=["pad_2", SHELVES[0]], second_can_continue=_used_up))
    try:
        await world.runtime.labware.register("first", location="pad_1", confirm=True)
        await world.runtime.labware.register("second", location=SHELVES[0], confirm=True)

        _execution_id, paused = await run_to_pause(world)

        assert "already used up" in (paused.last_error or "") + (paused.pause_message or "")
        shelf = world.runtime.system.system_map.get_location(SHELVES[0])
        assert world.runtime.system.start_spots.held_by([shelf], bringing=shelf.labware) == {}
    finally:
        await close_world(world)


@pytest.mark.slow
@pytest.mark.timeout(120)
async def test_labware_refused_as_used_up_and_refilled_in_place_is_used_on_the_retry() -> None:
    """A refused spawn made no thread, so the labware it looked at is not used by a run."""
    refilled: list[bool] = []

    async def used_up_until_refilled(_labware: LabwareInstance, _demand: DeclaredTracking | None) -> bool:
        return bool(refilled)

    lab = new_lab()
    world = await build_world(lab, _combine(lab, second_starts=["pad_2", SHELVES[0]], second_can_continue=used_up_until_refilled))
    try:
        await world.runtime.labware.register("first", location="pad_1", confirm=True)
        second = await world.runtime.labware.register("second", location=SHELVES[0], confirm=True)
        execution_id, paused = await run_to_pause(world)

        refilled.append(True)
        await recover(world, execution_id, paused.id, RecoveryDecision.RETRY)
        ended = await wait_for_the_end(world, execution_id, timeout=30.0)

        assert set(ended.values()) == {"COMPLETED"}, ended
        assert labware_of(world, execution_id, "second") == [second.id]
    finally:
        await close_world(world)
