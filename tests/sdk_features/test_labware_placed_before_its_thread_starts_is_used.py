"""Labware an operator places before its thread starts is the labware that thread runs on."""

import pytest

import orca.orca as orca
from orca.devices.device_interfaces import IProtocolRunner
from orca.workflow_models.action_context import ActionContext
from orca.workflow_models.method_context import MethodContext
from orca.workflow_models.thread_context import ThreadContext
from orca.workflow_models.workflow_context import WorkflowContext
from orca.workflow_models.workflow_templates import WorkflowTemplate
from tests.sdk_features.kit import (
    PLATE_SITE, SECOND_PLATE_SITE, Lab, build_world, close_world, labware_of, new_lab, plate_template, submit,
    wait_for_the_end,
)

pytestmark = [pytest.mark.asyncio, pytest.mark.timeout(120)]


def _combine(lab: Lab) -> WorkflowTemplate:
    first, second = plate_template("first"), plate_template("second")

    @orca.action(device=lab.lh, inputs=[first, second], deck_positions={first: PLATE_SITE, second: SECOND_PLATE_SITE})
    async def combine(ctx: ActionContext) -> None:
        await ctx.device(IProtocolRunner).run_protocol("Combine.hsl", {})

    @orca.method
    async def combine_method(ctx: MethodContext):
        yield combine

    @orca.thread(labware=first, start="pad_1", end="pad_1")
    async def first_journey(ctx: ThreadContext):
        yield combine_method

    @orca.thread(labware=second, start="pad_2", end="pad_2")
    async def second_journey(ctx: ThreadContext):
        yield orca.join(allows=[combine_method])

    @orca.workflow(name="combine")
    def workflow(wf: WorkflowContext) -> None:
        wf.start(first_journey)
        wf.thread(second_journey)

    return workflow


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
