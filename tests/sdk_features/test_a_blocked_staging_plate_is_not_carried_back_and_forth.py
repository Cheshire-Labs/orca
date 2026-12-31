"""A plate whose deck site is held by a plate waiting on the same liquid handler is carried to the deck once.

The arm places sample plates straight on the handler's first plate site. Assay plates go to the handler's entry
site and the handler's gripper carries them to its second plate site. Sample 1 and sample 2 share assay A, which
stays on the second plate site between them. Sample 3 holds the handler and waits for assay B, which needs that
site. Sample 2 waits for the handler. Nothing can finish, so the run pauses with a stall. Carrying assay B between
the entry site and a pad breaks nothing.
"""

import asyncio
from collections.abc import AsyncGenerator

import pytest

import orca.orca as orca
from orca.config import OrcaConfig, ReservationConfig
from orca.devices.device_interfaces import IProtocolRunner, IShaker
from orca.modes.run_modes import WorkflowRunMode
from orca.runtime.incident_store import IncidentCategory, SystemStallDetail
from orca.runtime.stall_detector import is_internally_blocked
from orca.resource_models.labware import LabwareInstance
from orca.sdk.labware import PlateTemplate
from orca.spawn import DISPENSE
from orca.workflow_models.action_context import ActionContext
from orca.workflow_models.action_template import ActionTemplate
from orca.workflow_models.group_execution_context import GroupExecutionContext
from orca.workflow_models.method import ExecutingMethod
from orca.workflow_models.method_context import MethodContext
from orca.workflow_models.method_template import MethodTemplate
from orca.workflow_models.thread_context import ThreadContext
from orca.workflow_models.workflow_context import WorkflowContext
from orca.workflow_models.workflow_templates import WorkflowTemplate
from orca.workflow_models.workflows.executing_workflow import ExecutingWorkflow
from tests.sdk_features.kit import (
    LH_ENTRY,
    PLATE_SITE,
    SECOND_PLATE_SITE,
    FeatureWorld,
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
    wait_for_a_pause,
)
from tests.test_helpers import wait_until

pytestmark = [pytest.mark.asyncio, pytest.mark.timeout(120)]

SAMPLE_ONE_DONE = "sample_1_done"
QUICK_STALL_TICK = 0.5


def _quick_vacate() -> OrcaConfig:
    return OrcaConfig(reservation=ReservationConfig(site_vacate_patience=0.5, retry_interval=0.05))


def _let_a_plate_take_the_handler_before_its_partner_can_come(monkeypatch: pytest.MonkeyPatch) -> None:
    """Turn off the check that keeps sample 3 off the handler, so the knot it prevents still forms."""
    def nothing_in_the_way(
        self: ExecutingWorkflow, device_position_id: str, other_inputs: list[tuple[str, str | None]],
        context: GroupExecutionContext | None, method: ExecutingMethod, owner_labware_id: str,
        owner_is_on_a_device: bool,
    ) -> list[LabwareInstance]:
        return []

    monkeypatch.setattr(ExecutingWorkflow, "plates_in_the_way", nothing_in_the_way)


def _transfer_method(lab: Lab, name: str, sample: PlateTemplate, assay: PlateTemplate, emits: str | None) -> MethodTemplate:
    @orca.action(device=lab.lh, inputs=[sample, assay], deck_positions={sample: PLATE_SITE, assay: SECOND_PLATE_SITE})
    async def transfer(ctx: ActionContext) -> None:
        await ctx.device(IProtocolRunner).run_protocol("Transfer.hsl", {})
        if emits is not None:
            await ctx.emit(emits)

    async def body(ctx: MethodContext) -> AsyncGenerator[ActionTemplate, None]:
        yield transfer

    return MethodTemplate(name, func=body)


def staging_knot_workflow(lab: Lab, *, with_a_plate_waiting_for_an_event: bool = False) -> WorkflowTemplate:
    sample_1, sample_2, sample_3 = (plate_template(f"sample_{n}") for n in (1, 2, 3))
    assay_a, assay_b = plate_template("assay_a"), plate_template("assay_b")
    plate_1 = _transfer_method(lab, "plate_sample_1", sample_1, assay_a, SAMPLE_ONE_DONE)
    plate_2 = _transfer_method(lab, "plate_sample_2", sample_2, assay_a, None)
    plate_3 = _transfer_method(lab, "plate_sample_3", sample_3, assay_b, None)

    @orca.action(device=lab.shaker_1, inputs=[sample_2])
    async def shake(ctx: ActionContext) -> None:
        await ctx.device(IShaker).shake(duration=1, speed=200)

    @orca.method
    async def shake_sample_2(ctx: MethodContext):
        yield shake

    @orca.thread(labware=sample_1, start=("stacker", DISPENSE), end="waste", uses=["assay_a"])
    async def sample_1_journey(ctx: ThreadContext):
        yield plate_1

    @orca.thread(labware=sample_2, start=("stacker", DISPENSE), end="waste", uses=["assay_a"])
    async def sample_2_journey(ctx: ThreadContext):
        yield shake_sample_2
        yield plate_2

    # Off the stacker, so its wait for sample 1 does not hold the stacker's one slot.
    @orca.thread(labware=sample_3, start="hotel/shelf_3", end="waste", uses=["assay_b"])
    async def sample_3_journey(ctx: ThreadContext):
        yield orca.on(SAMPLE_ONE_DONE)
        yield plate_3

    @orca.thread(labware=assay_a, start=("stacker", DISPENSE), end="waste")
    async def assay_a_journey(ctx: ThreadContext):
        while ctx.has_more_work():
            yield orca.join(allows=[plate_1, plate_2])

    @orca.thread(labware=assay_b, start=("stacker", DISPENSE), end="waste")
    async def assay_b_journey(ctx: ThreadContext):
        while ctx.has_more_work():
            yield orca.join(allows=[plate_3])

    @orca.thread(labware=plate_template("bystander"), start="hotel/shelf_2", end="waste")
    async def bystander_journey(ctx: ThreadContext):
        yield orca.on("never_sent")

    @orca.workflow(name="staging_knot")
    def workflow(wf: WorkflowContext) -> None:
        if with_a_plate_waiting_for_an_event:
            wf.start(bystander_journey)
        wf.start(sample_1_journey)
        wf.start(sample_2_journey)
        wf.start(sample_3_journey)
        wf.thread(assay_a_journey)
        wf.thread(assay_b_journey)

    return workflow


async def _run_into_the_knot(
    world: FeatureWorld, lab: Lab, sample_2_shaking: Hold, mode: WorkflowRunMode = WorkflowRunMode.SIM,
) -> str:
    execution_id = await submit(world, mode=mode)
    await asyncio.wait_for(sample_2_shaking.started.wait(), timeout=60)

    async def sample_3_holds_the_handler() -> bool:
        [sample_3] = labware_of(world, execution_id, "sample_3") or [""]
        return bool(sample_3) and (await plate_record(world, sample_3)).location == f"lh/{PLATE_SITE}"

    await wait_until(sample_3_holds_the_handler, timeout=60)
    del lab.log("shaker_1").holds["shake"]
    sample_2_shaking.finish.set()
    return execution_id


async def test_the_knot_pauses_and_the_assay_plate_reaches_the_deck_once(monkeypatch: pytest.MonkeyPatch) -> None:
    lab = new_lab(extra_teachpoints=[f"lh/{PLATE_SITE}"])
    monkeypatch.setattr(lab.stores, "system_config", _quick_vacate)
    _let_a_plate_take_the_handler_before_its_partner_can_come(monkeypatch)
    sample_2_shaking = Hold()
    lab.log("shaker_1").holds["shake"] = sample_2_shaking
    world = await build_world(lab, staging_knot_workflow(lab), stall_check_interval=QUICK_STALL_TICK)
    try:
        execution_id = await _run_into_the_knot(world, lab, sample_2_shaking)
        await wait_for_a_pause(world, execution_id, timeout=60)
        stalls = await world.runtime.incidents.list(category=IncidentCategory.SYSTEM_STALL)
        assert [i.execution_id for i in stalls] == [execution_id], statuses(world, execution_id)
        [assay_b] = labware_of(world, execution_id, "assay_b")
        history = (await plate_record(world, assay_b)).history
        assert history.count(LH_ENTRY) == 1, history
    finally:
        await close_world(world)


async def test_the_knot_is_named_while_another_plate_waits_for_an_event(monkeypatch: pytest.MonkeyPatch) -> None:
    lab = new_lab(extra_teachpoints=[f"lh/{PLATE_SITE}"])
    monkeypatch.setattr(lab.stores, "system_config", _quick_vacate)
    _let_a_plate_take_the_handler_before_its_partner_can_come(monkeypatch)
    sample_2_shaking = Hold()
    lab.log("shaker_1").holds["shake"] = sample_2_shaking
    world = await build_world(
        lab, staging_knot_workflow(lab, with_a_plate_waiting_for_an_event=True), stall_check_interval=QUICK_STALL_TICK,
    )
    try:
        execution_id = await _run_into_the_knot(world, lab, sample_2_shaking)

        await wait_for_a_pause(world, execution_id, timeout=60)
        [stall] = await world.runtime.incidents.list(category=IncidentCategory.SYSTEM_STALL)
        assert stall.message.startswith("Deadlock: 4 plates"), stall.message
        in_the_knot = {t.id for t in world.runtime.list_threads(execution_id) if "bystander" not in t.name}
        assert isinstance(stall.detail, SystemStallDetail)
        assert set(stall.detail.stalled_thread_ids) == in_the_knot - _finished(world, execution_id), stall.message
    finally:
        await close_world(world)


def _finished(world: FeatureWorld, execution_id: str) -> set[str]:
    return {t.id for t in world.runtime.list_threads(execution_id) if t.status == "COMPLETED"}


async def test_a_check_run_that_deadlocks_ends_as_failed_and_says_who_waits_for_whom(monkeypatch: pytest.MonkeyPatch) -> None:
    lab = new_lab(extra_teachpoints=[f"lh/{PLATE_SITE}"])
    monkeypatch.setattr(lab.stores, "system_config", _quick_vacate)
    _let_a_plate_take_the_handler_before_its_partner_can_come(monkeypatch)
    sample_2_shaking = Hold()
    lab.log("shaker_1").holds["shake"] = sample_2_shaking
    world = await build_world(lab, staging_knot_workflow(lab), stall_check_interval=QUICK_STALL_TICK)
    try:
        execution_id = await _run_into_the_knot(world, lab, sample_2_shaking, WorkflowRunMode.CHECK_RUN)

        await wait_until(lambda: world.runtime.get_execution_status(execution_id).status == "failed", timeout=60)
        error = world.runtime.get_execution_status(execution_id).error
        assert error is not None and error.startswith("Deadlock: 4 plates"), error
        for plate in ("sample_2", "sample_3", "assay_a", "assay_b"):
            assert f"{plate}-" in error, error
    finally:
        await close_world(world)


async def test_the_knot_is_named_when_no_thread_declares_what_it_feeds(monkeypatch: pytest.MonkeyPatch) -> None:
    lab = new_lab(extra_teachpoints=[f"lh/{PLATE_SITE}"])
    monkeypatch.setattr(lab.stores, "system_config", _quick_vacate)
    _let_a_plate_take_the_handler_before_its_partner_can_come(monkeypatch)
    monkeypatch.setattr(WorkflowTemplate, "transitive_feeders_for", lambda self, receiver: frozenset[str]())
    sample_2_shaking = Hold()
    lab.log("shaker_1").holds["shake"] = sample_2_shaking
    world = await build_world(lab, staging_knot_workflow(lab), stall_check_interval=QUICK_STALL_TICK)
    try:
        execution_id = await _run_into_the_knot(world, lab, sample_2_shaking)

        await wait_for_a_pause(world, execution_id, timeout=60)
        [stall] = await world.runtime.incidents.list(category=IncidentCategory.SYSTEM_STALL)
        assert stall.message.startswith("Deadlock: 4 plates"), stall.message
    finally:
        await close_world(world)


def _the_knot_shows_one_tick_late(monkeypatch: pytest.MonkeyPatch) -> None:
    """The reservation layer sees the knot one stall tick after every thread's status has settled into a wait."""
    real = ExecutingWorkflow.stuck_with_no_yield
    hidden_once = False

    def one_tick_late(
        self: ExecutingWorkflow, peer_waits: dict[str, list[set[str]]], waiting: set[str],
    ) -> dict[str, set[str]]:
        nonlocal hidden_once
        stuck = real(self, peer_waits, waiting)
        settled = all(is_internally_blocked(t.status) for t in self.threads if not t.status.is_terminal())
        if stuck and settled and not hidden_once:
            hidden_once = True
            return {}
        return stuck

    monkeypatch.setattr(ExecutingWorkflow, "stuck_with_no_yield", one_tick_late)


@pytest.mark.parametrize("mode", [WorkflowRunMode.SIM, WorkflowRunMode.CHECK_RUN])
async def test_the_knot_is_named_when_the_reservation_layer_sees_it_a_tick_late(
    monkeypatch: pytest.MonkeyPatch, mode: WorkflowRunMode,
) -> None:
    lab = new_lab(extra_teachpoints=[f"lh/{PLATE_SITE}"])
    monkeypatch.setattr(lab.stores, "system_config", _quick_vacate)
    _let_a_plate_take_the_handler_before_its_partner_can_come(monkeypatch)
    _the_knot_shows_one_tick_late(monkeypatch)
    sample_2_shaking = Hold()
    lab.log("shaker_1").holds["shake"] = sample_2_shaking
    world = await build_world(lab, staging_knot_workflow(lab), stall_check_interval=QUICK_STALL_TICK)
    try:
        execution_id = await _run_into_the_knot(world, lab, sample_2_shaking, mode)

        async def a_stall_is_recorded() -> bool:
            return bool(await world.runtime.incidents.list(category=IncidentCategory.SYSTEM_STALL))

        await wait_until(a_stall_is_recorded, timeout=60)
        [stall] = await world.runtime.incidents.list(category=IncidentCategory.SYSTEM_STALL)
        assert stall.message.startswith("Deadlock: 4 plates"), stall.message
        if mode is WorkflowRunMode.CHECK_RUN:
            await wait_until(lambda: world.runtime.get_execution_status(execution_id).status == "failed", timeout=60)
    finally:
        await close_world(world)
