"""A thread that finished its last action on a device must give the device up.

Bench 2026-09-02: the owner of a one-action shared method finished, left the
liquid handler, and kept the device mutex. The next group's plate polled for it
for over an hour and the run died.

The drain-gated release is armed in one place a running thread reaches: the
branch taken when the thread asks its method for another action and is told
there are none. That branch is never taken, because the action-completion
handler peeks the lane and sets ``completed`` first, so the thread's loop exits
on its own condition. The only other arming site runs after the move to the end
location.
"""

from orca.events.event_bus import EventBus
import asyncio

import pytest

import orca.orca as orca
from cheshire_drivers import DeckLayoutConfig, DeckResourceConfig, Teachpoint
from cheshire_drivers import CartesianCoordinates as C
from orca.devices.devices import LiquidHandler
from orca.resource_models.plate_pad import PlatePad
from orca.resource_models.transporter import Transporter
from orca.workflow_models.labware_group import LabwareGroup, LabwareGroupMember
from orca.modes.run_modes import WorkflowRunMode
from orca.runtime.system_runtime import SystemRuntime
from orca.runtime.system_build import Topology
from orca.sdk.labware import PlateTemplate
from orca.spawn import BACK_TO_START, LEAVE_IN_PLACE, REUSE_EXISTING
from orca.system.reservation_manager.location_reservation import LocationReservation
from orca.system.reservation_manager.reservation_manager import (
    ThreadReservationCoordinator,
)
from orca.workflow_models.action_context import ActionContext
from orca.workflow_models.method_context import MethodContext
from orca.workflow_models.thread_context import ThreadContext
from tests.test_helpers import run_to_quiescence, wait_for_runtime_condition
from tests.setup_package import package_stores, write_deck_layouts, write_teachpoints
from tests.setup_package import with_teachpoints, with_deck_layouts
from tests.memory_activity import memory_ops_store, memory_runtime


_DECK_CONFIG = DeckLayoutConfig(
    deck_type="STARlet",
    resources=[
        DeckResourceConfig(name="carrier-7", catalog_ref="PLT_CAR_L5AC_A00", rail=7),
        DeckResourceConfig(name="carrier-25", catalog_ref="Trough_CAR_4R200_A00", rail=25),
    ],
)
_RESERVOIR_SITE = "lh/carrier-25-0"
_SAMPLE_SITE = "lh/carrier-7-0"
# Long enough that the next plate is standing on the shared pad before the
# first plate asks for it back; without it the two race.
_ACTION_SECONDS = 2.0


async def _build():
    """Two pads, one deck-resident reagent, one action per plate.

    Each sample takes a pad and comes back to it; both use the one liquid
    handler. ``park`` gives the deadlock resolver somewhere to move a plate to.
    """
    stores = package_stores()
    sample = PlateTemplate("sample", labware_type="Cor_Falcon_96_wellplate_340ul_Fb_Black")
    reservoir = PlateTemplate("reservoir", labware_type="AGenBio_1_troughplate_190000uL_Fl")

    lh = with_deck_layouts(LiquidHandler(
        "lh",
        deck_layout="default",
    ), write_deck_layouts(stores, "lh", {"default": _DECK_CONFIG}))
    pad = PlatePad("pad")
    pad2 = PlatePad("pad2")
    park = PlatePad("park")
    arm = with_teachpoints(Transporter(
        "arm",
    ), write_teachpoints(stores, "arm", [
            Teachpoint("pad", C(0, 200, 300, 0, 90, 180), orientation="right"),
            Teachpoint("pad2", C(100, 200, 300, 0, 90, 180), orientation="right"),
            Teachpoint("park", C(200, 200, 300, 0, 90, 180), orientation="right"),
            Teachpoint(_SAMPLE_SITE, C(400, 200, 300, 0, 90, 180), orientation="right"),
        ]))

    @orca.action(device=lh, inputs=[sample, reservoir], deck_positions={sample: "carrier-7-0"})
    async def add_reagent(ctx: ActionContext) -> None:
        ctx.labware("reservoir")
        await asyncio.sleep(_ACTION_SECONDS)

    @orca.method
    async def add(ctx: MethodContext):
        yield add_reagent

    @orca.thread(labware=sample, start=["pad", "pad2"], end=BACK_TO_START)
    async def plate_journey(ctx: ThreadContext):
        yield add

    @orca.thread(
        labware=reservoir,
        start=(_RESERVOIR_SITE, REUSE_EXISTING),
        end=(_RESERVOIR_SITE, LEAVE_IN_PLACE),
    )
    async def reservoir_journey(ctx: ThreadContext):
        while ctx.has_more_work():
            yield orca.join(allows=[add])

    @orca.workflow(name="one_pad_wf")
    def workflow(wf):
        wf.start(plate_journey)
        wf.thread(reservoir_journey)

    topology = Topology(
        locations={"lh": lh, "pad": pad, "pad2": pad2, "park": park},
        transporters=[arm],
    )
    return await orca.build_system(
        name="One Pad", workflow=workflow, topology=topology, stores=stores, event_bus=EventBus(), ops_history_store=memory_ops_store())


async def _submit_two_groups(build, runtime: SystemRuntime):
    template = build.system.get_workflow_template("one_pad_wf")
    groups = [
        LabwareGroup(
            id=f"grp-{i}",
            members=(LabwareGroupMember(thread_template_name="plate_journey"),),
        )
        for i in range(2)
    ]
    return await runtime.submit(template, groups=groups, mode=WorkflowRunMode.CHECK_RUN)


@pytest.mark.slow
@pytest.mark.asyncio
@pytest.mark.timeout(240)
async def test_both_groups_finish_when_they_share_the_device() -> None:
    """Group 2 cannot use the liquid handler until group 1 gives it up after its last action."""
    build = await _build()
    runtime = await memory_runtime(build.system, event_bus=build.event_bus)
    await runtime.start()
    submission = await _submit_two_groups(build, runtime)
    statuses = await run_to_quiescence(runtime, submission.execution_id, timeout=150.0)
    await runtime.shutdown(confirm=True)

    assert statuses, "no threads reported"
    assert all(s == "COMPLETED" for s in statuses.values()), (
        f"both sample plates and the resident reagent must complete; got {statuses}"
    )
