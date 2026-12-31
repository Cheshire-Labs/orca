"""Sample plates to assay plates in triplicate, written with one sample template.

The submission names each sample plate's shelf with a location acquisition. Each sample's column 1 goes into
three adjacent columns of a shared assay plate, which takes four samples before a new one starts. Every
sample plate goes back to its own shelf.
"""

import pytest

import orca.orca as orca
from orca.devices.device_interfaces import ILiquidHandler
from orca.modes.run_modes import WorkflowRunMode
from orca.resource_models.capacity import CapacityPolicy, OverflowAction
from orca.resource_models.location import Location
from orca.resource_models.plate_hotel import PlateHotel
from orca.resource_models.sharing import GroupSharing
from orca.spawn import BACK_TO_START, LEAVE_IN_PLACE
from orca.workflow_models.action_context import ActionContext
from orca.workflow_models.labware_group import LabwareGroup, LabwareGroupMember, LocationAcquisition
from orca.workflow_models.method_context import MethodContext
from orca.workflow_models.thread_context import ThreadContext
from orca.workflow_models.workflow_context import WorkflowContext
from orca.workflow_models.thread_template import EndArg
from orca.workflow_models.workflow_templates import WorkflowTemplate
from tests.sdk_features.kit import (
    PLATE_SITE,
    SECOND_PLATE_SITE,
    SHELVES,
    Lab,
    build_world,
    close_world,
    commands,
    labware_of,
    new_lab,
    plate_record,
    plate_template,
    submit,
    tips_template,
    tips_thread,
    wait_for_the_end,
    wells_named,
)

pytestmark = [pytest.mark.timeout(120), pytest.mark.slow]

ROWS = "ABCDEFGH"
REPLICATES = 3
SAMPLES_PER_ASSAY_PLATE = 12 // REPLICATES
SAMPLE_SHELF_NAMES = [f"sample_hotel/shelf_{n}" for n in range(1, 6)]
SAMPLE_SHELVES: list[Location | str] = list(SAMPLE_SHELF_NAMES)
ASSAY_SHELVES: list[Location | str] = list(SHELVES[:2])


def sample_to_assay(
    lab: Lab, *, assay_end: EndArg = (ASSAY_SHELVES, LEAVE_IN_PLACE), sample_end: EndArg = (BACK_TO_START, LEAVE_IN_PLACE),
) -> WorkflowTemplate:
    sample = plate_template("sample", 100.0)
    assay = plate_template("assay", 0.0, group_sharing=GroupSharing.SHARED_ACROSS_GROUPS)
    tips = tips_template(shared=True)

    @orca.action(device=lab.lh, inputs=[sample, assay, tips], deck_positions={sample: PLATE_SITE, assay: SECOND_PLATE_SITE})
    async def triplicate(ctx: ActionContext) -> None:
        first_column = 1 + REPLICATES * ctx.pool_index("assay")
        lh = ctx.device(ILiquidHandler)
        await lh.pick_up_tips(await ctx.next_tips("tips", 8))
        sample_wells = [ctx.plate("sample").well(f"{row}1") for row in ROWS]
        for column in range(first_column, first_column + REPLICATES):
            await lh.aspirate(sample_wells, [10.0] * 8)
            await lh.dispense([ctx.plate("assay").well(f"{row}{column}") for row in ROWS], [10.0] * 8)
        await lh.discard_tips()

    @orca.method
    async def plate_sample(ctx: MethodContext):
        yield triplicate

    @orca.thread(labware=sample, start=SAMPLE_SHELVES, end=sample_end, uses=["assay"])
    async def sample_journey(ctx: ThreadContext):
        yield plate_sample

    @orca.thread(labware=assay, start=ASSAY_SHELVES, end=assay_end)
    async def assay_journey(ctx: ThreadContext):
        while ctx.has_more_work():
            yield orca.join(allows=[plate_sample])

    @orca.workflow(name="sample_to_assay")
    def workflow(wf: WorkflowContext) -> None:
        wf.start(sample_journey)
        wf.thread(
            assay_journey,
            capacity=CapacityPolicy(max_uses=SAMPLES_PER_ASSAY_PLATE, overflow_action=OverflowAction.NEW),
        )
        wf.thread(tips_thread(tips, [plate_sample]))

    return workflow


ONE_GROUP_PER_SAMPLE = [
    LabwareGroup(id=f"sample_{n}", members=(LabwareGroupMember("sample_journey", LocationAcquisition(shelf)),))
    for n, shelf in enumerate(SAMPLE_SHELF_NAMES, start=1)
]


def _lab() -> Lab:
    lab = new_lab(extra_teachpoints=SAMPLE_SHELF_NAMES)
    lab.more_locations["sample_hotel"] = PlateHotel("sample_hotel", shelves=len(SAMPLE_SHELVES))
    return lab


@pytest.mark.parametrize("mode", [WorkflowRunMode.SIM, WorkflowRunMode.CHECK_RUN])
@pytest.mark.parametrize("assay_end", [(ASSAY_SHELVES, LEAVE_IN_PLACE), (BACK_TO_START, LEAVE_IN_PLACE)], ids=["end_list", "back_to_start"])
async def test_five_samples_fill_two_assay_plates_and_go_back_to_their_shelves(mode: WorkflowRunMode, assay_end: EndArg) -> None:
    lab = _lab()
    world = await build_world(lab, sample_to_assay(lab, assay_end=assay_end))
    try:
        execution_id = await submit(world, groups=ONE_GROUP_PER_SAMPLE, mode=mode)
        ended = await wait_for_the_end(world, execution_id)

        assert set(ended.values()) == {"COMPLETED"}, ended
        samples = [await plate_record(world, i) for i in labware_of(world, execution_id, "sample")]
        assert sorted(s.history[0] for s in samples) == SAMPLE_SHELVES
        for sample in samples:
            assert sample.location == sample.history[0], sample.history

        assays = [await plate_record(world, i) for i in labware_of(world, execution_id, "assay")]
        assert len(assays) == 2
        assert all(a.location in ASSAY_SHELVES for a in assays), [a.history for a in assays]
        assert sorted(a.history[0] for a in assays) == ASSAY_SHELVES, "each assay plate starts on its own shelf"
        if assay_end == (BACK_TO_START, LEAVE_IN_PLACE):
            assert all(a.location == a.history[0] for a in assays), [a.history for a in assays]

        columns_by_plate: dict[str, set[str]] = {}
        for dispense in commands(world, "lh", "dispense"):
            for labware, well in wells_named(dispense):
                columns_by_plate.setdefault(labware, set()).add(well[1:])
        assert sorted(sorted(map(int, cols)) for cols in columns_by_plate.values()) == [
            [1, 2, 3], list(range(1, 13)),
        ]
        sample_wells = {well for a in commands(world, "lh", "aspirate") for _, well in wells_named(a)}
        assert sample_wells == {f"{row}1" for row in ROWS}
        assert len(commands(world, "lh", "aspirate")) == REPLICATES * len(SAMPLE_SHELVES)
    finally:
        await close_world(world)


async def test_the_same_run_a_second_time_starts_on_the_shelves_the_first_run_emptied() -> None:
    """Every plate goes back to its shelf and is then taken off, so the next run's plates find the shelves free."""
    lab = _lab()
    world = await build_world(lab, sample_to_assay(lab, assay_end=BACK_TO_START, sample_end=BACK_TO_START))
    try:
        for _ in range(2):
            execution_id = await submit(world, groups=ONE_GROUP_PER_SAMPLE, mode=WorkflowRunMode.SIM)
            ended = await wait_for_the_end(world, execution_id)
            assert set(ended.values()) == {"COMPLETED"}, ended
            for template in ("sample", "assay"):
                for plate in labware_of(world, execution_id, template):
                    history = (await plate_record(world, plate)).history
                    assert history[-1] == history[0], history
    finally:
        await close_world(world)
