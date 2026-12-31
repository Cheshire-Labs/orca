"""A plate takes its liquid handler only when the action's other plates can come too.

Sample 3 needs assay B on the handler's second plate site. Assay A stands there, waiting for sample 2. So sample 3
waits off the handler, sample 2 finishes assay A, assay A leaves, and then sample 3 and assay B go in.

A plate also waits off the handler while the assay plate it needs is busy in another method on another handler.
"""

import asyncio
from collections.abc import AsyncGenerator

import pytest

import orca.orca as orca
from orca.devices.device_interfaces import IProtocolRunner
from orca.devices.devices import LiquidHandler
from orca.runtime.incident_store import IncidentCategory
from orca.runtime.startup import STALL_REQUIRED_STABLE_TICKS
from orca.sdk.labware import PlateTemplate
from orca.spawn import DISPENSE
from orca.workflow_models.action_context import ActionContext
from orca.workflow_models.action_template import ActionTemplate
from orca.workflow_models.method_context import MethodContext
from orca.workflow_models.method_template import MethodTemplate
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
    labware_of,
    new_lab,
    plate_record,
    plate_template,
    statuses,
    submit,
    wait_for_the_end,
)
from tests.sdk_features.test_a_blocked_staging_plate_is_not_carried_back_and_forth import (
    QUICK_STALL_TICK,
    staging_knot_workflow,
)
from tests.test_helpers import wait_until

pytestmark = [pytest.mark.asyncio, pytest.mark.timeout(120), pytest.mark.slow]

LONGER_THAN_A_DEADLOCK_VERDICT = (STALL_REQUIRED_STABLE_TICKS + 1) * QUICK_STALL_TICK
ASSAY_IS_BUSY = "assay_is_busy"
SAMPLE_2_SHELF = "hotel/shelf_3"


def _waits_for_the_handler(world_statuses: dict[str, str], template: str) -> bool:
    return any(
        name.startswith(template) and status == "AWAITING_ACTION_RESERVATION"
        for name, status in world_statuses.items()
    )


async def test_a_sample_waits_off_the_handler_until_the_other_assay_plate_has_left_its_partners_site() -> None:
    lab = new_lab(extra_teachpoints=[f"lh/{PLATE_SITE}"])
    sample_2_shaking = Hold()
    lab.log("shaker_1").holds["shake"] = sample_2_shaking
    world = await build_world(lab, staging_knot_workflow(lab), stall_check_interval=QUICK_STALL_TICK)
    try:
        execution_id = await submit(world)
        await asyncio.wait_for(sample_2_shaking.started.wait(), timeout=60)

        def sample_3_is_refused_the_handler() -> bool:
            return _waits_for_the_handler(statuses(world, execution_id), "sample_3")

        await wait_until(sample_3_is_refused_the_handler, timeout=60)
        [sample_3_wait] = [
            t.waiting_for for t in world.runtime.list_threads(execution_id) if t.labware_template_name == "sample_3"
        ]
        assert sample_3_wait is not None and "assay_a" in sample_3_wait, sample_3_wait
        await asyncio.sleep(LONGER_THAN_A_DEADLOCK_VERDICT)
        assert sample_3_is_refused_the_handler(), "a wait that will end on its own is left alone"
        assert await world.runtime.incidents.list(category=IncidentCategory.SYSTEM_STALL) == []
        del lab.log("shaker_1").holds["shake"]
        sample_2_shaking.finish.set()

        ended = await wait_for_the_end(world, execution_id, timeout=120)
        assert set(ended.values()) == {"COMPLETED"}, ended
        assert await world.runtime.incidents.list(category=IncidentCategory.SYSTEM_STALL) == []
    finally:
        await close_world(world)


def _transfer(handler: LiquidHandler, name: str, sample: PlateTemplate, assay: PlateTemplate, emits: str | None) -> MethodTemplate:
    @orca.action(device=handler, inputs=[sample, assay], deck_positions={sample: PLATE_SITE, assay: SECOND_PLATE_SITE})
    async def transfer(ctx: ActionContext) -> None:
        if emits is not None:
            await ctx.emit(emits)
        await ctx.device(IProtocolRunner).run_protocol("Transfer.hsl", {})

    async def body(ctx: MethodContext) -> AsyncGenerator[ActionTemplate, None]:
        yield transfer

    return MethodTemplate(name, func=body)


def _one_assay_plate_on_two_handlers(lab: Lab) -> WorkflowTemplate:
    lh_2 = lab.more_locations["lh_2"]
    assert isinstance(lh_2, LiquidHandler)
    sample_1, sample_2, assay = plate_template("sample_1"), plate_template("sample_2"), plate_template("assay")
    on_lh_2 = _transfer(lh_2, "sample_1_on_lh_2", sample_1, assay, ASSAY_IS_BUSY)
    on_lh = _transfer(lab.lh, "sample_2_on_lh", sample_2, assay, None)

    @orca.thread(labware=sample_1, start=("stacker", DISPENSE), end="waste", uses=["assay"])
    async def sample_1_journey(ctx: ThreadContext):
        yield on_lh_2

    @orca.thread(labware=sample_2, start=SAMPLE_2_SHELF, end="waste", uses=["assay"])
    async def sample_2_journey(ctx: ThreadContext):
        yield orca.on(ASSAY_IS_BUSY)
        yield on_lh

    @orca.thread(labware=assay, start=("stacker", DISPENSE), end="waste")
    async def assay_journey(ctx: ThreadContext):
        while ctx.has_more_work():
            yield orca.join(allows=[on_lh_2, on_lh])

    @orca.workflow(name="one_assay_plate_on_two_handlers")
    def workflow(wf: WorkflowContext) -> None:
        wf.start(sample_1_journey)
        wf.start(sample_2_journey)
        wf.thread(assay_journey)

    return workflow


async def test_a_sample_on_a_hotel_shelf_waits_there_while_its_assay_plate_is_busy_on_the_other_handler() -> None:
    lab = new_lab(extra_teachpoints=[f"lh/{PLATE_SITE}", f"lh_2/{PLATE_SITE}"], second_handler=True)
    assay_on_lh_2 = Hold()
    lab.log("lh_2").holds["run_protocol"] = assay_on_lh_2
    world = await build_world(lab, _one_assay_plate_on_two_handlers(lab), stall_check_interval=QUICK_STALL_TICK)
    try:
        execution_id = await submit(world)
        await asyncio.wait_for(assay_on_lh_2.started.wait(), timeout=60)

        await wait_until(lambda: _waits_for_the_handler(statuses(world, execution_id), "sample_2"), timeout=60)
        [sample_2_wait] = [
            t.waiting_for for t in world.runtime.list_threads(execution_id) if t.labware_template_name == "sample_2"
        ]
        assert sample_2_wait is not None and "assay" in sample_2_wait, sample_2_wait
        [sample_2] = labware_of(world, execution_id, "sample_2")
        assert (await plate_record(world, sample_2)).location == SAMPLE_2_SHELF

        del lab.log("lh_2").holds["run_protocol"]
        assay_on_lh_2.finish.set()
        ended = await wait_for_the_end(world, execution_id, timeout=60)
        assert set(ended.values()) == {"COMPLETED"}, ended
    finally:
        await close_world(world)
