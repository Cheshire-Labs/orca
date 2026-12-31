"""`end=BACK_TO_START` ends each thread where its own plate started, including a start a group's location acquisition chose."""

import pytest

from orca.modes.run_modes import WorkflowRunMode
from orca.spawn import BACK_TO_START, LEAVE_IN_PLACE, MANUAL_REMOVE
from orca.workflow_models.labware_group import LabwareGroup, LabwareGroupMember, LocationAcquisition
from orca.workflow_models.thread_template import _normalize_end, _normalize_start
from tests.sdk_features.device_world import shake_once, shake_then_take
from tests.sdk_features.kit import (
    SHELVES,
    TIPS_START,
    build_world,
    close_world,
    labware_of,
    new_lab,
    plate_record,
    submit,
    wait_for_the_end,
)

pytestmark = [pytest.mark.timeout(120)]

SIM = WorkflowRunMode.SIM

GROUP_PER_SHELF = [
    LabwareGroup(id=f"g{i}", members=(LabwareGroupMember("plate_journey", LocationAcquisition(shelf)),))
    for i, shelf in enumerate(SHELVES, start=1)
]


@pytest.mark.parametrize("mode", [WorkflowRunMode.SIM, WorkflowRunMode.CHECK_RUN])
@pytest.mark.slow
@pytest.mark.timeout(120)
async def test_each_plate_from_a_shelf_goes_back_to_that_shelf(mode: WorkflowRunMode) -> None:
    lab = new_lab()
    world = await build_world(lab, shake_once(lab, SHELVES[0], (BACK_TO_START, LEAVE_IN_PLACE)))
    try:
        execution_id = await submit(world, groups=GROUP_PER_SHELF, mode=mode)
        ended = await wait_for_the_end(world, execution_id)

        assert set(ended.values()) == {"COMPLETED"}, ended
        records = [await plate_record(world, i) for i in labware_of(world, execution_id, "plate")]
        assert sorted(r.history[0] for r in records) == sorted(SHELVES)
        for record in records:
            assert any(spot.startswith("shaker_") for spot in record.history), record.history
            assert record.location == record.history[0], record.history
    finally:
        await close_world(world)


@pytest.mark.slow
@pytest.mark.timeout(120)
async def test_back_to_start_alone_removes_the_plate_at_its_own_shelf() -> None:
    lab = new_lab()
    world = await build_world(lab, shake_once(lab, SHELVES[0], BACK_TO_START))
    try:
        execution_id = await submit(world, groups=GROUP_PER_SHELF, mode=SIM)
        ended = await wait_for_the_end(world, execution_id)

        assert set(ended.values()) == {"COMPLETED"}, ended
        plates = labware_of(world, execution_id, "plate")
        for plate_id in plates:
            record = await plate_record(world, plate_id)
            assert record.history[-1] == record.history[0], record.history
        still_here = {s.id for s in await world.runtime.labware.list_all()}
        assert not still_here & set(plates), "MANUAL_REMOVE is the default: each plate leaves the system"
    finally:
        await close_world(world)


@pytest.mark.slow
@pytest.mark.timeout(120)
async def test_a_plain_start_comes_back_to_the_template_start() -> None:
    lab = new_lab()
    world = await build_world(lab, shake_once(lab, "pad_1", (BACK_TO_START, MANUAL_REMOVE)))
    try:
        execution_id = await submit(world, mode=SIM)
        ended = await wait_for_the_end(world, execution_id)

        assert set(ended.values()) == {"COMPLETED"}, ended
        [plate_id] = labware_of(world, execution_id, "plate")
        record = await plate_record(world, plate_id)
        assert record.history[0] == record.history[-1] == "pad_1"
        assert "shaker_1/slot" in record.history
    finally:
        await close_world(world)


def test_back_to_start_is_refused_where_it_cannot_mean_one_spot() -> None:
    with pytest.raises(ValueError, match="whole end"):
        _normalize_end(["hotel/shelf_1", BACK_TO_START])
    with pytest.raises(ValueError, match=r"end=\(BACK_TO_START, LEAVE_IN_PLACE\)"):
        _normalize_end(("hotel/shelf_1", BACK_TO_START))
    with pytest.raises(ValueError, match="end="):
        _normalize_start(BACK_TO_START)


@pytest.mark.slow
@pytest.mark.timeout(120)
async def test_a_reused_rack_left_in_place_stays_at_its_start_and_is_bound_again() -> None:
    lab = new_lab()
    world = await build_world(lab, shake_then_take(lab, tips_end=(BACK_TO_START, LEAVE_IN_PLACE)))
    try:
        first = await submit(world, mode=SIM)
        assert set((await wait_for_the_end(world, first)).values()) == {"COMPLETED"}
        second = await submit(world, mode=SIM)
        assert set((await wait_for_the_end(world, second)).values()) == {"COMPLETED"}

        [rack] = labware_of(world, first, "tips")
        assert labware_of(world, second, "tips") == [rack]
        assert (await plate_record(world, rack)).location == TIPS_START
    finally:
        await close_world(world)
