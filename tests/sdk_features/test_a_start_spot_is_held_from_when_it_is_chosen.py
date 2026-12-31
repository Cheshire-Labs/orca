"""A spot of a start list, or the start of a thread that comes back to it, is taken from the moment it is chosen."""

import asyncio
from typing import Literal

import pytest

from orca.modes.run_modes import WorkflowRunMode
from orca.runtime.execution import ExecutionPhase
from orca.spawn import BACK_TO_START, LEAVE_IN_PLACE
from orca.workflow_models.labware_group import LabwareGroup, LabwareGroupMember, LocationAcquisition
from orca.workflow_models.submission_modes import BatchMode
from orca.runtime.errors import NotEnoughSpotsError
from orca.workflow_models.start_candidates import StartSpotsTakenError
from tests.sdk_features.device_world import shake_once
from tests.test_helpers import wait_until
from tests.sdk_features.kit import (
    SHELVES,
    Hold,
    build_world,
    close_world,
    labware_of,
    new_lab,
    plate_record,
    submit,
    wait_for_the_end,
)

pytestmark = [pytest.mark.timeout(150), pytest.mark.slow]

SIM = WorkflowRunMode.SIM
HOME_AGAIN = (BACK_TO_START, LEAVE_IN_PLACE)


def _starting_on(shelf: str, group_id: str) -> LabwareGroup:
    return LabwareGroup(id=group_id, members=(LabwareGroupMember("plate_journey", LocationAcquisition(shelf)),))


@pytest.mark.parametrize("together", [False, True], ids=["one_after_the_other", "at_once"])
async def test_two_runs_submitted_close_together_take_different_spots_and_both_end(together: bool) -> None:
    lab = new_lab()
    world = await build_world(lab, shake_once(lab, list(SHELVES), HOME_AGAIN))
    try:
        if together:
            first, second = await asyncio.gather(submit(world, mode=SIM), submit(world, mode=SIM))
        else:
            first = await submit(world, mode=SIM)
            second = await submit(world, mode=SIM)
        for execution_id in (first, second):
            assert set((await wait_for_the_end(world, execution_id)).values()) == {"COMPLETED"}

        records = [await plate_record(world, p) for e in (first, second) for p in labware_of(world, e, "plate")]
        starts = [r.history[0] for r in records]
        assert len(set(starts)) == 2, starts
        assert all(r.location == r.history[0] for r in records), [r.history for r in records]
    finally:
        await close_world(world)


async def test_a_run_with_every_listed_spot_taken_is_refused_naming_who_holds_each() -> None:
    lab = new_lab()
    world = await build_world(lab, shake_once(lab, list(SHELVES[:2]), HOME_AGAIN))
    try:
        for _ in range(2):
            execution_id = await submit(world, mode=SIM)
            assert set((await wait_for_the_end(world, execution_id)).values()) == {"COMPLETED"}

        with pytest.raises(StartSpotsTakenError) as refused:
            await submit(world, mode=SIM)
        assert set(refused.value.held_by) == set(SHELVES[:2])
        assert all("stands there" in who for who in refused.value.held_by.values())
    finally:
        await close_world(world)


async def test_two_groups_on_one_start_that_both_come_back_are_refused() -> None:
    lab = new_lab()
    world = await build_world(lab, shake_once(lab, SHELVES[0], HOME_AGAIN))
    try:
        groups = [LabwareGroup(id=f"g{n}", members=(LabwareGroupMember("plate_journey"),)) for n in (1, 2)]
        with pytest.raises(NotEnoughSpotsError) as refused:
            await submit(world, groups=groups, mode=SIM)
        assert (refused.value.needed, refused.value.fits) == (2, 1)

        one = await submit(world, groups=groups[:1], mode=SIM)
        assert set((await wait_for_the_end(world, one)).values()) == {"COMPLETED"}
    finally:
        await close_world(world)


async def test_two_groups_naming_one_spot_by_location_are_refused() -> None:
    lab = new_lab()
    world = await build_world(lab, shake_once(lab, list(SHELVES), HOME_AGAIN))
    try:
        both = [_starting_on(SHELVES[0], "g1"), _starting_on(SHELVES[0], "g2")]
        with pytest.raises(StartSpotsTakenError, match=r"hotel/shelf_1: group 'g1'"):
            await submit(world, groups=both, mode=SIM)

        one = await submit(world, groups=both[:1], mode=SIM)
        assert set((await wait_for_the_end(world, one)).values()) == {"COMPLETED"}
    finally:
        await close_world(world)


@pytest.mark.parametrize("batch_mode", [BatchMode.STANDALONE, BatchMode.JOIN_EXISTING])
async def test_naming_the_spot_an_earlier_plate_comes_back_to_is_refused(batch_mode: BatchMode) -> None:
    lab = new_lab()
    shaking = Hold()
    lab.log("shaker_1").holds["shake"] = shaking
    world = await build_world(lab, shake_once(lab, list(SHELVES), HOME_AGAIN))
    try:
        first = await submit(world, groups=[_starting_on(SHELVES[0], "g1")], mode=SIM)
        await asyncio.wait_for(shaking.started.wait(), timeout=60)

        with pytest.raises(StartSpotsTakenError, match=r"hotel/shelf_1: thread"):
            await submit(world, groups=[_starting_on(SHELVES[0], "g2")], batch_mode=batch_mode, mode=SIM)

        del lab.log("shaker_1").holds["shake"]
        shaking.finish.set()
        assert set((await wait_for_the_end(world, first)).values()) == {"COMPLETED"}
        [plate] = labware_of(world, first, "plate")
        assert (await plate_record(world, plate)).location == SHELVES[0]
    finally:
        await close_world(world)


async def test_a_run_that_fails_before_its_threads_exist_gives_its_spots_back(monkeypatch: pytest.MonkeyPatch) -> None:
    lab = new_lab()
    world = await build_world(lab, shake_once(lab, list(SHELVES), HOME_AGAIN))
    try:
        async def devices_not_ready() -> None:
            raise RuntimeError("devices not ready")

        bring_up = world.runtime._system.device_bring_up
        monkeypatch.setattr(bring_up, "ensure_runtime_initialized", devices_not_ready)
        failed = await submit(world, groups=[_starting_on(SHELVES[0], "g1")], mode=SIM)
        await wait_until(lambda: world.runtime.get_execution_status(failed).status is ExecutionPhase.FAILED, timeout=30)
        monkeypatch.undo()

        again = await submit(world, groups=[_starting_on(SHELVES[0], "g1")], mode=SIM)
        assert set((await wait_for_the_end(world, again)).values()) == {"COMPLETED"}
    finally:
        await close_world(world)



class _LockThatSaysWhenAsked(asyncio.Lock):
    def __init__(self) -> None:
        super().__init__()
        self.asked = asyncio.Event()

    async def acquire(self) -> Literal[True]:
        if self.locked():
            self.asked.set()
        return await super().acquire()


async def test_a_submission_picks_its_spots_only_after_a_bind_in_progress_has_claimed_its_own() -> None:
    lab = new_lab()
    world = await build_world(lab, shake_once(lab, list(SHELVES), HOME_AGAIN))
    try:
        spots = world.runtime._system.start_spots
        spots.lock = _LockThatSaysWhenAsked()
        async with spots.lock:
            submitting = asyncio.create_task(submit(world, mode=SIM))
            await asyncio.wait_for(spots.lock.asked.wait(), timeout=30)
            assert not submitting.done()
            assert spots.held_by([world.runtime._system.get_location(s) for s in SHELVES]) == {}
        assert set((await wait_for_the_end(world, await submitting)).values()) == {"COMPLETED"}
    finally:
        await close_world(world)


async def test_two_groups_on_a_spot_written_as_both_start_and_end_are_refused() -> None:
    lab = new_lab()
    world = await build_world(lab, shake_once(lab, SHELVES[0], SHELVES[0]))
    try:
        groups = [LabwareGroup(id=f"g{n}", members=(LabwareGroupMember("plate_journey"),)) for n in (1, 2)]
        with pytest.raises(NotEnoughSpotsError) as refused:
            await submit(world, groups=groups, mode=SIM)
        assert (refused.value.needed, refused.value.fits) == (2, 1)

        one = await submit(world, groups=groups[:1], mode=SIM)
        assert set((await wait_for_the_end(world, one)).values()) == {"COMPLETED"}
    finally:
        await close_world(world)


async def test_a_second_run_on_a_spot_the_first_plate_comes_back_to_is_refused_while_that_plate_is_away() -> None:
    lab = new_lab()
    shaking = Hold()
    lab.log("shaker_1").holds["shake"] = shaking
    world = await build_world(lab, shake_once(lab, SHELVES[0], SHELVES[0]))
    try:
        first = await submit(world, mode=SIM)
        await asyncio.wait_for(shaking.started.wait(), timeout=60)

        with pytest.raises(StartSpotsTakenError, match=r"hotel/shelf_1: thread"):
            await submit(world, mode=SIM)

        del lab.log("shaker_1").holds["shake"]
        shaking.finish.set()
        assert set((await wait_for_the_end(world, first)).values()) == {"COMPLETED"}
    finally:
        await close_world(world)
