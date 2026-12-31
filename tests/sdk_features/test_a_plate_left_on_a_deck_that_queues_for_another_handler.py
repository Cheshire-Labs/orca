"""A plate its finished owner left on a deck still keeps that handler from the next plate.

`left` stands on `lh` and wants `lh_2`. `other` stands on `lh_2` and wants `lh`. The owner that shared `lh`
with `left` has ended, so the only thing keeping `lh` taken is `left`. One of the two has to step aside.
"""

import asyncio

import pytest

import orca.orca as orca
from orca.devices.device_interfaces import IProtocolRunner
from orca.devices.devices import LiquidHandler
from orca.modes.run_modes import WorkflowRunMode
from orca.runtime.incident_store import IncidentCategory
from orca.workflow_models.action_context import ActionContext
from orca.workflow_models.method_context import MethodContext
from orca.workflow_models.thread_context import ThreadContext
from orca.workflow_models.workflow_context import WorkflowContext
from orca.workflow_models.workflow_templates import WorkflowTemplate
from tests.sdk_features.kit import (
    PLATE_SITE,
    SECOND_PLATE_SITE,
    Hold,
    Lab,
    build_world,
    close_world,
    new_lab,
    plate_template,
    statuses,
    submit,
    wait_for_the_end,
)
from tests.test_helpers import wait_until

pytestmark = [pytest.mark.asyncio, pytest.mark.timeout(120)]


def _two_plates_that_want_each_others_handler(lab: Lab) -> WorkflowTemplate:
    owner, left, other = (plate_template(name) for name in ("owner", "left", "other"))
    lh_2 = lab.more_locations["lh_2"]
    assert isinstance(lh_2, LiquidHandler)

    @orca.action(device=lab.lh, inputs=[owner, left], deck_positions={owner: PLATE_SITE, left: SECOND_PLATE_SITE})
    async def shared_transfer(ctx: ActionContext) -> None:
        await ctx.device(IProtocolRunner).run_protocol("Shared.hsl", {})

    @orca.action(device=lh_2, inputs=[left], deck_positions={left: PLATE_SITE})
    async def left_on_lh_2(ctx: ActionContext) -> None:
        await ctx.device(IProtocolRunner).run_protocol("Left.hsl", {})

    @orca.action(device=lh_2, inputs=[other], deck_positions={other: PLATE_SITE})
    async def other_on_lh_2(ctx: ActionContext) -> None:
        await ctx.device(IProtocolRunner).run_protocol("Other.hsl", {})

    @orca.action(device=lab.lh, inputs=[other], deck_positions={other: PLATE_SITE})
    async def other_on_lh(ctx: ActionContext) -> None:
        await ctx.device(IProtocolRunner).run_protocol("OtherAgain.hsl", {})

    @orca.method
    async def share(ctx: MethodContext):
        yield shared_transfer

    @orca.method
    async def finish_left(ctx: MethodContext):
        yield left_on_lh_2

    @orca.method
    async def process_other(ctx: MethodContext):
        yield other_on_lh_2
        yield other_on_lh

    @orca.thread(labware=owner, start="hotel/shelf_1", end="waste", uses=["left"])
    async def owner_journey(ctx: ThreadContext):
        yield share

    @orca.thread(labware=left, start="hotel/shelf_2", end="waste")
    async def left_journey(ctx: ThreadContext):
        yield orca.join(allows=[share])
        yield finish_left

    @orca.thread(labware=other, start="hotel/shelf_3", end="waste")
    async def other_journey(ctx: ThreadContext):
        yield process_other

    @orca.workflow(name="two_plates_two_handlers")
    def workflow(wf: WorkflowContext) -> None:
        wf.start(owner_journey)
        wf.start(other_journey)
        wf.thread(left_journey)

    return workflow


async def test_a_deadlock_through_a_plate_its_ended_owner_left_behind_is_broken_by_a_yield() -> None:
    lab = new_lab(extra_teachpoints=[f"lh/{PLATE_SITE}"], second_handler=True)
    on_lh, on_lh_2 = Hold(), Hold()
    lab.log("lh").holds["run_protocol"] = on_lh
    lab.log("lh_2").holds["run_protocol"] = on_lh_2
    world = await build_world(lab, _two_plates_that_want_each_others_handler(lab), stall_check_interval=0.1)
    try:
        execution_id = await submit(world, mode=WorkflowRunMode.SIM)
        await asyncio.wait_for(asyncio.gather(on_lh.started.wait(), on_lh_2.started.wait()), timeout=60)
        lab.log("lh").holds.clear()
        lab.log("lh_2").holds.clear()

        on_lh.finish.set()
        await wait_until(
            lambda: any(
                name.startswith("owner") and status == "COMPLETED"
                for name, status in statuses(world, execution_id).items()
            ),
            timeout=60,
        )
        on_lh_2.finish.set()

        ended = await wait_for_the_end(world, execution_id, timeout=40)
        assert set(ended.values()) == {"COMPLETED"}, ended
        assert await world.runtime.incidents.list(category=IncidentCategory.SYSTEM_STALL) == []
    finally:
        await close_world(world)
