"""A plate waiting on a handler's deck for its next partner is not in the partner's way.

Assay A stays on the deck between sample 1 and sample 2. Sample 2 waits for the handler, which is running a
long protocol on sample 3. That is a slow wait, not a deadlock: sample 2 gets the handler when the protocol ends.
"""

import asyncio
from collections.abc import AsyncGenerator

import pytest

import orca.orca as orca
from orca.devices.device_interfaces import IProtocolRunner
from orca.modes.run_modes import WorkflowRunMode
from orca.runtime.incident_store import IncidentCategory
from orca.runtime.startup import STALL_REQUIRED_STABLE_TICKS
from orca.runtime.system_runtime import SystemRuntime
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
    commands,
    labware_of,
    new_lab,
    plate_template,
    statuses,
    submit,
    wait_for_the_end,
)
from tests.test_helpers import wait_until

pytestmark = [pytest.mark.asyncio, pytest.mark.timeout(120)]

SAMPLE_ONE_DONE = "sample_1_done"
SAMPLE_THREE_RUNNING = "sample_3_running"


def _shared_assay_plate_workflow(lab: Lab) -> WorkflowTemplate:
    sample_1, sample_2, sample_3 = (plate_template(f"sample_{n}") for n in (1, 2, 3))
    assay_a = plate_template("assay_a")

    def transfer_from(sample: PlateTemplate, emits: str | None) -> MethodTemplate:
        @orca.action(device=lab.lh, inputs=[sample, assay_a], deck_positions={sample: PLATE_SITE, assay_a: SECOND_PLATE_SITE})
        async def transfer(ctx: ActionContext) -> None:
            await ctx.device(IProtocolRunner).run_protocol("Transfer.hsl", {})
            if emits is not None:
                await ctx.emit(emits)

        async def body(ctx: MethodContext) -> AsyncGenerator[ActionTemplate, None]:
            yield transfer

        return MethodTemplate(f"plate_{sample.name}", func=body)

    plate_1, plate_2 = transfer_from(sample_1, SAMPLE_ONE_DONE), transfer_from(sample_2, None)

    @orca.action(device=lab.lh, inputs=[sample_3], deck_positions={sample_3: PLATE_SITE})
    async def long_protocol(ctx: ActionContext) -> None:
        await ctx.emit(SAMPLE_THREE_RUNNING)
        await ctx.device(IProtocolRunner).run_protocol("Long.hsl", {})

    @orca.method
    async def process_sample_3(ctx: MethodContext):
        yield long_protocol

    @orca.thread(labware=sample_1, start=("stacker", DISPENSE), end="waste", uses=["assay_a"])
    async def sample_1_journey(ctx: ThreadContext):
        yield plate_1

    @orca.thread(labware=sample_2, start="hotel/shelf_2", end="waste", uses=["assay_a"])
    async def sample_2_journey(ctx: ThreadContext):
        yield orca.on(SAMPLE_THREE_RUNNING)
        yield plate_2

    @orca.thread(labware=sample_3, start="hotel/shelf_3", end="waste")
    async def sample_3_journey(ctx: ThreadContext):
        yield orca.on(SAMPLE_ONE_DONE)
        yield process_sample_3

    @orca.thread(labware=assay_a, start=("stacker", DISPENSE), end="waste")
    async def assay_a_journey(ctx: ThreadContext):
        while ctx.has_more_work():
            yield orca.join(allows=[plate_1, plate_2])

    @orca.workflow(name="shared_assay_plate")
    def workflow(wf: WorkflowContext) -> None:
        wf.start(sample_1_journey)
        wf.start(sample_2_journey)
        wf.start(sample_3_journey)
        wf.thread(assay_a_journey)

    return workflow


def _stall_ticks_while(monkeypatch: pytest.MonkeyPatch, waiting: asyncio.Event) -> list[int]:
    """Counts the stall watch's ticks since `waiting` was set, so the test waits for ticks and not for seconds."""
    real = SystemRuntime._check_for_stalls
    ticks = [0]

    def counted(self: SystemRuntime, knot: dict[str, str]) -> None:
        real(self, knot)
        if waiting.is_set():
            ticks[0] += 1

    monkeypatch.setattr(SystemRuntime, "_check_for_stalls", counted)
    return ticks


@pytest.mark.parametrize("mode", [WorkflowRunMode.SIM, WorkflowRunMode.CHECK_RUN])
async def test_a_sample_waits_out_a_long_protocol_while_its_assay_plate_stands_on_the_deck(
    monkeypatch: pytest.MonkeyPatch, mode: WorkflowRunMode,
) -> None:
    lab = new_lab(extra_teachpoints=[f"lh/{PLATE_SITE}"])
    sample_2_waits = asyncio.Event()
    ticks = _stall_ticks_while(monkeypatch, sample_2_waits)
    world = await build_world(lab, _shared_assay_plate_workflow(lab), stall_check_interval=0.1)
    try:
        execution_id = await submit(world, mode=mode)
        await wait_until(lambda: bool(commands(world, "lh", "run_protocol")), timeout=60)
        long_protocol = Hold()
        lab.log("lh").holds["run_protocol"] = long_protocol
        await asyncio.wait_for(long_protocol.started.wait(), timeout=60)

        def refused_the_handler() -> bool:
            return any(
                name.startswith("sample_2") and status == "AWAITING_ACTION_RESERVATION"
                for name, status in statuses(world, execution_id).items()
            )

        await wait_until(refused_the_handler, timeout=60)
        sample_2_waits.set()
        await wait_until(lambda: ticks[0] >= 5 * STALL_REQUIRED_STABLE_TICKS, timeout=60)

        assert [i.message for i in await world.runtime.incidents.list(category=IncidentCategory.SYSTEM_STALL)] == []
        assert len(labware_of(world, execution_id, "assay_a")) == 1

        del lab.log("lh").holds["run_protocol"]
        long_protocol.finish.set()
        ended = await wait_for_the_end(world, execution_id)
        assert set(ended.values()) == {"COMPLETED"}, ended
    finally:
        await close_world(world)
