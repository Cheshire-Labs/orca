"""The start plan shows what stands on every spot a submission reads, and submit refuses what the plan refuses."""

import asyncio

import pytest

import orca.orca as orca
from orca.devices.device_interfaces import IProtocolRunner
from orca.modes.run_modes import WorkflowRunMode
from orca.resource_models.capacity import CapacityPolicy, OverflowAction
from orca.resource_models.labware import LabwareInstance
from orca.resource_models.sharing import GroupSharing
from orca.runtime.errors import EndSpotOccupiedError, NotEnoughSpotsError
from orca.runtime.start_plan_lines import NotUsableReason, SpotVerdict, StartPlan, StartPlanLine
from orca.spawn import BACK_TO_START, DISPENSE, LEAVE_IN_PLACE
from orca.workflow_models.action_context import ActionContext
from orca.workflow_models.labware_group import BarcodeAcquisition, LabwareGroup, LabwareGroupMember
from orca.workflow_models.method_context import MethodContext
from orca.workflow_models.start_candidates import StartSpotsTakenError
from orca.workflow_models.submission_modes import BatchMode
from orca.workflow_models.thread_context import ThreadContext
from orca.workflow_models.thread_template import EndArg, StartArg
from orca.workflow_models.workflow_context import WorkflowContext
from orca.workflow_models.workflow_templates import WorkflowTemplate
from tests.sdk_features.device_world import shake_once, shake_then_take
from tests.sdk_features.kit import (
    PLATE_SITE,
    PLATE_TYPE,
    SECOND_PLATE_SITE,
    SHELVES,
    TIPS_START,
    FeatureWorld,
    Hold,
    Lab,
    build_world,
    close_world,
    labware_of,
    new_lab,
    plate_template,
    submit,
    wait_for_the_end,
)

pytestmark = [pytest.mark.timeout(150), pytest.mark.slow]

SIM = WorkflowRunMode.SIM
HOME_AGAIN = (BACK_TO_START, LEAVE_IN_PLACE)
OTHER_TYPE = "Cor_96_wellplate_360ul_Fb"


def _groups(count: int, thread: str = "plate_journey", *, first: int = 1) -> list[LabwareGroup]:
    return [LabwareGroup(id=f"g{n}", members=(LabwareGroupMember(thread),)) for n in range(first, first + count)]


async def _plan(world: FeatureWorld, groups: list[LabwareGroup], batch_mode: BatchMode = BatchMode.STANDALONE) -> StartPlan:
    return await world.runtime.plan_starts(world.workflow, groups=groups, batch_mode=batch_mode, mode=SIM)


def _at(plan: StartPlan, position_id: str) -> StartPlanLine:
    return next(line for line in plan.lines if line.position_id == position_id)


async def _load(world: FeatureWorld, location: str, template: str = "plate") -> LabwareInstance:
    snapshot = await world.runtime.labware.register(template, location=location, confirm=True)
    return next(lw for lw in world.runtime.system.labwares if lw.id == snapshot.id)


def _samples_into_assay_plates(
    lab: Lab, sample_start: StartArg | None = None, sample_end: EndArg = HOME_AGAIN,
) -> WorkflowTemplate:
    """Each sample on a pad makes its own assay plate, which goes back to the shelf it was made on."""
    sample = plate_template("sample")
    assay = plate_template("assay", 0.0, group_sharing=GroupSharing.SHARED_ACROSS_GROUPS)

    @orca.action(device=lab.lh, inputs=[sample, assay], deck_positions={sample: PLATE_SITE, assay: SECOND_PLATE_SITE})
    async def transfer(ctx: ActionContext) -> None:
        await ctx.device(IProtocolRunner).run_protocol("Transfer.hsl", {})

    @orca.method
    async def transfer_method(ctx: MethodContext):
        yield transfer

    @orca.thread(labware=sample, start=sample_start or ["pad_1", "pad_2"], end=sample_end, uses=["assay"])
    async def sample_journey(ctx: ThreadContext):
        yield transfer_method

    @orca.thread(labware=assay, start=list(SHELVES), end=HOME_AGAIN)
    async def assay_journey(ctx: ThreadContext):
        yield orca.join(allows=[transfer_method])

    @orca.workflow(name="assay")
    def workflow(wf: WorkflowContext) -> None:
        wf.start(sample_journey)
        wf.thread(assay_journey, capacity=CapacityPolicy(max_uses=1, overflow_action=OverflowAction.NEW))

    return workflow


async def test_a_start_list_of_three_plans_two_plates_and_refuses_four_saying_three_fit() -> None:
    lab = new_lab()
    world = await build_world(lab, shake_once(lab, list(SHELVES), HOME_AGAIN))
    try:
        two = await _plan(world, _groups(2))
        assert two.refusal is None
        assert sorted(line.group_id for line in two.lines if line.group_id) == ["g1", "g2"]

        four = await _plan(world, _groups(4))
        assert four.refusal is not None and four.fits == 3
        with pytest.raises(NotEnoughSpotsError) as refused:
            await submit(world, groups=_groups(4), mode=SIM)
        assert (refused.value.needed, refused.value.fits) == (4, 3)
    finally:
        await close_world(world)


async def test_a_used_plate_is_passed_over_and_the_run_takes_the_unused_one_the_plan_showed() -> None:
    lab = new_lab()
    world = await build_world(lab, shake_once(lab, list(SHELVES[:2]), HOME_AGAIN))
    try:
        used = await _load(world, SHELVES[0])
        await world.runtime.system.labware_service.mark_used_by(used, "an-earlier-run")
        unused = await _load(world, SHELVES[1])

        plan = await _plan(world, _groups(1))
        assert (_at(plan, SHELVES[0]).verdict, _at(plan, SHELVES[0]).reason) == (
            SpotVerdict.NOT_USABLE, NotUsableReason.USED_BY_A_RUN,
        )
        assert (_at(plan, SHELVES[1]).verdict, _at(plan, SHELVES[1]).group_id) == (SpotVerdict.USABLE, "g1")

        execution_id = await submit(world, groups=_groups(1), mode=SIM)
        assert set((await wait_for_the_end(world, execution_id)).values()) == {"COMPLETED"}
        assert labware_of(world, execution_id, "plate") == [unused.id]
    finally:
        await close_world(world)


async def test_another_labware_on_a_start_spot_is_shown_as_the_wrong_labware() -> None:
    lab = new_lab()
    world = await build_world(lab, shake_once(lab, list(SHELVES), HOME_AGAIN))
    try:
        snapshot = await world.runtime.labware.register(labware_type=OTHER_TYPE, location=SHELVES[0], confirm=True)
        line = _at(await _plan(world, _groups(1)), SHELVES[0])
        assert (line.verdict, line.reason, line.labware and line.labware.id) == (
            SpotVerdict.NOT_USABLE, NotUsableReason.WRONG_LABWARE, snapshot.id,
        )
    finally:
        await close_world(world)


async def test_a_plate_left_on_a_device_is_shown_as_no_run_will_move_it() -> None:
    lab = new_lab()
    world = await build_world(lab, shake_once(lab, list(SHELVES), HOME_AGAIN))
    try:
        await _load(world, "shaker_2")
        plan = await _plan(world, _groups(1))
        line = _at(plan, "shaker_2/slot")
        assert (line.verdict, line.reason, line.thread_template_name) == (
            SpotVerdict.NOT_USABLE, NotUsableReason.NO_RUN_WILL_MOVE_IT, None,
        )
        assert plan.refusal is None
    finally:
        await close_world(world)


async def test_joining_a_run_plans_the_spots_it_leaves_and_refuses_more() -> None:
    lab = new_lab()
    shaking = Hold()
    lab.log("shaker_1").holds["shake"] = shaking
    world = await build_world(lab, shake_once(lab, list(SHELVES), HOME_AGAIN))
    try:
        first = await submit(world, groups=_groups(2), mode=SIM)
        await asyncio.wait_for(shaking.started.wait(), timeout=60)

        one_more = await _plan(world, _groups(1, first=3), BatchMode.JOIN_EXISTING)
        assert one_more.refusal is None
        two_more = await _plan(world, _groups(2, first=3), BatchMode.JOIN_EXISTING)
        assert two_more.refusal is not None and two_more.fits == 1

        del lab.log("shaker_1").holds["shake"]
        shaking.finish.set()
        assert set((await wait_for_the_end(world, first)).values()) == {"COMPLETED"}
    finally:
        await close_world(world)


async def test_samples_are_refused_when_their_assay_plates_have_too_few_shelves() -> None:
    lab = new_lab()
    world = await build_world(lab, _samples_into_assay_plates(lab))
    groups = _groups(2, "sample_journey")
    try:
        for shelf in SHELVES[1:]:
            await world.runtime.labware.register(labware_type=OTHER_TYPE, location=shelf, confirm=True)

        plan = await _plan(world, groups)
        assert plan.refusal is not None and plan.fits == 1
        with pytest.raises(NotEnoughSpotsError, match="thread 'assay'"):
            await submit(world, groups=groups, mode=SIM)
    finally:
        await close_world(world)


async def test_an_unused_assay_plate_on_a_shelf_counts_toward_the_assay_plates_needed() -> None:
    lab = new_lab()
    world = await build_world(lab, _samples_into_assay_plates(lab))
    groups = _groups(2, "sample_journey")
    try:
        await world.runtime.labware.register(labware_type=OTHER_TYPE, location=SHELVES[1], confirm=True)
        await _load(world, SHELVES[2], "assay")

        assert (await _plan(world, groups)).refusal is None
        execution_id = await submit(world, groups=groups, mode=SIM)
        assert set((await wait_for_the_end(world, execution_id)).values()) == {"COMPLETED"}
    finally:
        await close_world(world)


async def test_an_end_list_with_fewer_free_spots_than_plates_left_there_is_refused() -> None:
    lab = new_lab()
    world = await build_world(lab, shake_once(lab, ("stacker", DISPENSE), (list(SHELVES), LEAVE_IN_PLACE)))
    try:
        assert (await _plan(world, _groups(3))).refusal is None
        with pytest.raises(NotEnoughSpotsError, match="end spots"):
            await submit(world, groups=_groups(4), mode=SIM)
    finally:
        await close_world(world)


async def test_an_end_spot_holding_a_plate_no_run_will_move_is_refused() -> None:
    lab = new_lab()
    world = await build_world(lab, shake_once(lab, ("stacker", DISPENSE), "pad_1"))
    try:
        stray = await _load(world, "pad_1")
        line = _at(await _plan(world, _groups(1)), "pad_1")
        assert (line.verdict, line.labware and line.labware.id) == (SpotVerdict.NOT_USABLE, stray.id)
        with pytest.raises(EndSpotOccupiedError, match="pad_1"):
            await submit(world, groups=_groups(1), mode=SIM)
    finally:
        await close_world(world)


async def test_a_submission_with_no_groups_still_needs_a_spot_for_the_plate_it_makes() -> None:
    lab = new_lab()
    world = await build_world(lab, _samples_into_assay_plates(lab, sample_start="pad_1", sample_end="pad_2"))
    try:
        for shelf in SHELVES:
            await world.runtime.labware.register(labware_type=OTHER_TYPE, location=shelf, confirm=True)
        assert (await _plan(world, [])).refusal is not None
        with pytest.raises(NotEnoughSpotsError, match="thread 'assay'"):
            await submit(world, groups=[], mode=SIM)
    finally:
        await close_world(world)


async def test_the_wrong_labware_on_a_spot_for_labware_that_stays_is_shown_as_wrong() -> None:
    lab = new_lab()
    world = await build_world(lab, shake_then_take(lab))
    try:
        await world.runtime.labware.register(labware_type=OTHER_TYPE, location=TIPS_START, confirm=True)
        line = _at(await _plan(world, []), TIPS_START)
        assert (line.verdict, line.reason) == (SpotVerdict.NOT_USABLE, NotUsableReason.WRONG_LABWARE)
    finally:
        await close_world(world)


async def test_a_used_rack_on_a_spot_for_labware_that_stays_is_bound_and_keeps_its_record() -> None:
    lab = new_lab()
    world = await build_world(lab, shake_then_take(lab))
    try:
        rack = await _load(world, TIPS_START, "tips")
        await world.runtime.system.labware_service.mark_used_by(rack, "an-earlier-run")
        assert _at(await _plan(world, []), TIPS_START).verdict is SpotVerdict.STAYS

        execution_id = await submit(world, mode=SIM)
        assert set((await wait_for_the_end(world, execution_id)).values()) == {"COMPLETED"}
        assert labware_of(world, execution_id, "tips") == [rack.id]
        assert rack.used_by_execution_id == "an-earlier-run"
    finally:
        await close_world(world)


async def test_a_used_plate_of_a_spawned_threads_labware_on_an_end_spot_is_refused() -> None:
    lab = new_lab()
    world = await build_world(lab, _samples_into_assay_plates(lab, sample_start="pad_1", sample_end="pad_2"))
    try:
        stray = await _load(world, "pad_2", "assay")
        await world.runtime.system.labware_service.mark_used_by(stray, "an-earlier-run")
        line = _at(await _plan(world, _groups(1, "sample_journey")), "pad_2")
        assert (line.verdict, line.reason) == (SpotVerdict.NOT_USABLE, NotUsableReason.NO_RUN_WILL_MOVE_IT)
        with pytest.raises(EndSpotOccupiedError, match="pad_2.*name its barcode in the submission"):
            await submit(world, groups=_groups(1, "sample_journey"), mode=SIM)
    finally:
        await close_world(world)


async def test_a_plate_the_submission_names_on_its_own_end_spot_is_not_shown_as_blocking_it() -> None:
    lab = new_lab()
    world = await build_world(lab, shake_once(lab, list(SHELVES), "pad_1"))
    try:
        await world.runtime.labware.register("plate", barcode="BC-1", location="pad_1", confirm=True)
        groups = [LabwareGroup(id="g1", members=(LabwareGroupMember("plate_journey", BarcodeAcquisition("BC-1")),))]
        plan = await _plan(world, groups)
        assert plan.refusal is None
        assert all(line.reason is not NotUsableReason.NO_RUN_WILL_MOVE_IT for line in plan.lines), plan.lines
        execution_id = await submit(world, groups=groups, mode=SIM)
        assert set((await wait_for_the_end(world, execution_id)).values()) == {"COMPLETED"}
    finally:
        await close_world(world)


async def test_a_used_plate_the_submission_names_by_barcode_runs_from_its_spot_and_is_marked_used_by_the_new_run() -> None:
    lab = new_lab()
    world = await build_world(lab, shake_once(lab, list(SHELVES), HOME_AGAIN))
    try:
        snapshot = await world.runtime.labware.register("plate", barcode="BC-1", location=SHELVES[0], confirm=True)
        used = next(lw for lw in world.runtime.system.labwares if lw.id == snapshot.id)
        await world.runtime.system.labware_service.mark_used_by(used, "an-earlier-run")
        groups = [LabwareGroup(id="g1", members=(LabwareGroupMember("plate_journey", BarcodeAcquisition("BC-1")),))]

        plan = await _plan(world, groups)
        assert plan.refusal is None
        execution_id = await submit(world, groups=groups, mode=SIM)
        assert set((await wait_for_the_end(world, execution_id)).values()) == {"COMPLETED"}
        assert labware_of(world, execution_id, "plate") == [used.id]
        assert used.used_by_execution_id == execution_id
    finally:
        await close_world(world)


async def test_a_join_to_a_paused_run_with_no_free_spot_plans_the_spot_refusal_submit_gives() -> None:
    lab = new_lab()
    shaking = Hold()
    lab.log("shaker_1").holds["shake"] = shaking
    world = await build_world(lab, shake_once(lab, list(SHELVES), HOME_AGAIN))
    try:
        first = await submit(world, groups=_groups(len(SHELVES)), mode=SIM)
        await asyncio.wait_for(shaking.started.wait(), timeout=60)
        world.runtime.pause_execution(first)

        plan = await _plan(world, _groups(1, first=9), BatchMode.JOIN_EXISTING)
        assert plan.refusal is not None
        with pytest.raises(StartSpotsTakenError):
            await submit(world, groups=_groups(1, first=9), mode=SIM, batch_mode=BatchMode.JOIN_EXISTING)
    finally:
        del lab.log("shaker_1").holds["shake"]
        shaking.finish.set()
        await close_world(world)
