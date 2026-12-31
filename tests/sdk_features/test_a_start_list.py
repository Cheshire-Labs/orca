"""`start=[spots]` lets each new thread take a free spot from the list, as `end=[spots]` does."""

import pytest

from orca.modes.run_modes import WorkflowRunMode
from orca.resource_models.capacity import CapacityPolicy
from orca.spawn import BACK_TO_START, DISPENSE, LEAVE_IN_PLACE, MANUAL_PLACE, REUSE_EXISTING
from orca.workflow_models.errors import BackToStartNeedsASpotPerReceiverError
from orca.workflow_models.labware_group import (
    AcquisitionValidationError,
    BarcodeAcquisition,
    LabwareGroup,
    LabwareGroupMember,
    LocationAcquisition,
)
from orca.workflow_models.thread_context import ThreadContext
from orca.workflow_models.thread_template import ThreadTemplate, _normalize_start
from orca.workflow_models.workflow_templates import WorkflowTemplate
from tests.sdk_features.device_world import shake_once, shake_then_take
from tests.sdk_features.kit import (
    SHELVES,
    TIPS_START,
    build_world,
    close_world,
    labware_of,
    new_lab,
    plate_record,
    plate_template,
    submit,
    wait_for_the_end,
)

pytestmark = [pytest.mark.timeout(120)]

SIM = WorkflowRunMode.SIM
SECOND_TIP_SITE = "lh/carrier-15-1"


def _groups(count: int) -> list[LabwareGroup]:
    return [LabwareGroup(id=f"g{n}", members=(LabwareGroupMember("plate_journey"),)) for n in range(1, count + 1)]


@pytest.mark.parametrize("mode", [WorkflowRunMode.SIM, WorkflowRunMode.CHECK_RUN])
@pytest.mark.slow
@pytest.mark.timeout(120)
async def test_each_group_takes_its_own_spot_from_the_list_and_comes_back_to_it(mode: WorkflowRunMode) -> None:
    lab = new_lab()
    world = await build_world(lab, shake_once(lab, list(SHELVES), (BACK_TO_START, LEAVE_IN_PLACE)))
    try:
        execution_id = await submit(world, groups=_groups(3), mode=mode)
        ended = await wait_for_the_end(world, execution_id)

        assert set(ended.values()) == {"COMPLETED"}, ended
        records = [await plate_record(world, i) for i in labware_of(world, execution_id, "plate")]
        assert sorted(r.history[0] for r in records) == sorted(SHELVES)
        assert all(r.location == r.history[0] for r in records), [r.history for r in records]
    finally:
        await close_world(world)


@pytest.mark.slow
@pytest.mark.timeout(120)
async def test_a_spot_still_holding_a_plate_is_passed_over_for_the_next() -> None:
    lab = new_lab()
    world = await build_world(lab, shake_once(lab, list(SHELVES), (BACK_TO_START, LEAVE_IN_PLACE)))
    try:
        first = await submit(world, mode=SIM)
        assert set((await wait_for_the_end(world, first)).values()) == {"COMPLETED"}
        second = await submit(world, mode=SIM)
        assert set((await wait_for_the_end(world, second)).values()) == {"COMPLETED"}

        [first_plate] = labware_of(world, first, "plate")
        [second_plate] = labware_of(world, second, "plate")
        assert (await plate_record(world, first_plate)).location == SHELVES[0]
        assert (await plate_record(world, second_plate)).history[0] == SHELVES[1]
    finally:
        await close_world(world)


@pytest.mark.slow
@pytest.mark.timeout(120)
async def test_a_plate_named_by_barcode_starts_and_ends_on_the_listed_spot_it_stands_on() -> None:
    lab = new_lab()
    world = await build_world(lab, shake_once(lab, list(SHELVES), (BACK_TO_START, LEAVE_IN_PLACE)))
    try:
        placed = await world.runtime.labware.register("plate", location=SHELVES[2], barcode="P3", confirm=True)
        named = [LabwareGroup(id="g1", members=(LabwareGroupMember("plate_journey", BarcodeAcquisition("P3")),))]
        execution_id = await submit(world, groups=named, mode=SIM)
        assert set((await wait_for_the_end(world, execution_id)).values()) == {"COMPLETED"}

        assert labware_of(world, execution_id, "plate") == [placed.id]
        record = await plate_record(world, placed.id)
        assert record.location == SHELVES[2], record.history
        assert SHELVES[0] not in record.history, record.history
    finally:
        await close_world(world)


@pytest.mark.slow
@pytest.mark.timeout(120)
async def test_reuse_existing_binds_the_rack_standing_on_any_listed_spot() -> None:
    lab = new_lab()
    world = await build_world(lab, shake_then_take(
        lab, tips_start=([TIPS_START, SECOND_TIP_SITE], REUSE_EXISTING), tips_end=(BACK_TO_START, LEAVE_IN_PLACE),
    ))
    try:
        placed = await world.runtime.labware.register("tips", location=SECOND_TIP_SITE, confirm=True)
        execution_id = await submit(world, mode=SIM)
        assert set((await wait_for_the_end(world, execution_id)).values()) == {"COMPLETED"}

        assert labware_of(world, execution_id, "tips") == [placed.id]
        assert (await plate_record(world, placed.id)).location == SECOND_TIP_SITE
    finally:
        await close_world(world)


def test_a_start_list_is_refused_where_it_cannot_mean_interchangeable_spots() -> None:
    with pytest.raises(ValueError, match="at least one location"):
        _normalize_start([])
    with pytest.raises(ValueError, match=r"start=\(\[\.\.\.\], REUSE_EXISTING\)"):
        _normalize_start(["hotel/shelf_1", REUSE_EXISTING])
    with pytest.raises(ValueError, match="one source"):
        _normalize_start((["stacker_1", "stacker_2"], DISPENSE))
    starts, flags = _normalize_start((["hotel/shelf_1", "hotel/shelf_2"], MANUAL_PLACE))
    assert starts == ["hotel/shelf_1", "hotel/shelf_2"] and flags.manual_place


def test_back_to_start_from_a_dispenser_is_refused() -> None:
    with pytest.raises(ValueError, match="dispens"):
        ThreadTemplate(plate_template(), start=("stacker", DISPENSE), end=BACK_TO_START, func=_journey)


def test_a_receiver_that_overflows_back_to_its_one_start_is_refused_when_built() -> None:
    receiver = ThreadTemplate(plate_template("final"), start=SHELVES[0], end=(BACK_TO_START, LEAVE_IN_PLACE), func=_journey)
    with pytest.raises(BackToStartNeedsASpotPerReceiverError, match="start="):
        WorkflowTemplate("w").register_auto_spawn(receiver, capacity=CapacityPolicy(max_uses=2))
    listed = ThreadTemplate(plate_template("final"), start=list(SHELVES), end=(BACK_TO_START, LEAVE_IN_PLACE), func=_journey)
    WorkflowTemplate("w").register_auto_spawn(listed, capacity=CapacityPolicy(max_uses=2))


async def test_a_group_starting_on_a_deck_slot_must_leave_its_plate_there() -> None:
    lab = new_lab()
    world = await build_world(lab, shake_once(lab, "pad_1", BACK_TO_START))
    try:
        on_the_deck = [LabwareGroup(id="g1", members=(LabwareGroupMember("plate_journey", LocationAcquisition(TIPS_START)),))]
        with pytest.raises(AcquisitionValidationError, match=r"g1.*lh/carrier-15-0.*LEAVE_IN_PLACE"):
            await submit(world, groups=on_the_deck, mode=SIM)
        from_the_stacker = [LabwareGroup(id="g2", members=(LabwareGroupMember("plate_journey", LocationAcquisition("stacker/slot")),))]
        with pytest.raises(AcquisitionValidationError, match=r"g2.*stacker/slot.*dispenser"):
            await submit(world, groups=from_the_stacker, mode=SIM)
    finally:
        await close_world(world)


@pytest.mark.slow
@pytest.mark.timeout(120)
async def test_a_group_start_must_be_one_of_the_listed_spots() -> None:
    lab = new_lab()
    world = await build_world(lab, shake_once(lab, list(SHELVES[:2]), (BACK_TO_START, LEAVE_IN_PLACE)))
    try:
        elsewhere = [LabwareGroup(id="g1", members=(LabwareGroupMember("plate_journey", LocationAcquisition("pad_1")),))]
        with pytest.raises(AcquisitionValidationError, match=r"g1.*pad_1.*hotel/shelf_1.*hotel/shelf_2"):
            await submit(world, groups=elsewhere, mode=SIM)
        listed = [LabwareGroup(id="g2", members=(LabwareGroupMember("plate_journey", LocationAcquisition(SHELVES[1])),))]
        execution_id = await submit(world, groups=listed, mode=SIM)
        assert set((await wait_for_the_end(world, execution_id)).values()) == {"COMPLETED"}
        [plate] = labware_of(world, execution_id, "plate")
        assert (await plate_record(world, plate)).location == SHELVES[1]
    finally:
        await close_world(world)


async def test_the_registry_says_a_thread_goes_back_to_its_start() -> None:
    lab = new_lab()
    world = await build_world(lab, shake_once(lab, list(SHELVES), (BACK_TO_START, LEAVE_IN_PLACE)))
    try:
        [thread] = [t for t in world.runtime.registry.list_thread_templates() if t.labware_template_name == "plate"]
        assert thread.start_position_ids == SHELVES
        assert thread.ends_back_to_start and thread.end_position_ids == ()
    finally:
        await close_world(world)


async def _journey(ctx: ThreadContext):
    if False:
        yield
