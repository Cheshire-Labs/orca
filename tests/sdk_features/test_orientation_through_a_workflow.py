"""Which way round a plate is at every stop of a workflow, worked out by hand from the orientation rules and
checked against the record.

The rules: a pick holds the plate by the teachpoint's `gripper_at` side when the plate sits the
reference way, and by the opposite side when it sits turned. A place through the held side lands the plate the
reference way, through the opposite side it lands turned, and through a side on the other axis it cannot land.

The lab and its gripper sides are in `orientation_world.py`. Each expected list below is the arm's picks and places
in order. `rests` is the plate's orientation at the position just before a pick. `held_by` is the side the gripper
holds just before a place.
"""

import pytest
from cheshire_drivers.plate_side import PlateOrientation, PlateSide

from orca.modes.run_modes import WorkflowRunMode
from orca.workflow_models.status_enums import RecoveryDecision
from tests.sdk_features.orientation_world import (
    COLUMN_1,
    COLUMN_LAST,
    GRIPPER,
    REFERENCE,
    ROW_A,
    TURNED,
    ArmMove,
    AtDevice,
    a_thread_waits_for_its_plate,
    close_world,
    journey,
    open_world,
    recorded_at,
    run_to_the_end,
    start_run,
    the_end,
    the_pause,
    turn_lab,
)

pytestmark = [pytest.mark.asyncio, pytest.mark.timeout(120)]


def pick(position: str, *, through: str, rests: PlateOrientation) -> ArmMove:
    return ArmMove("pick", position, through, recorded_at(position), rests)


def place(position: str, *, through: str, held_by: PlateSide) -> ArmMove:
    return ArmMove("place", position, through, GRIPPER, PlateOrientation.in_a_gripper(held_by))


def at(shaker: str, *, rests: PlateOrientation) -> AtDevice:
    return AtDevice(shaker, recorded_at(shaker), rests)


@pytest.mark.slow
@pytest.mark.timeout(120)
async def test_a_plate_is_regripped_on_the_turn_pad_before_every_stop_taught_from_another_side() -> None:
    lab = turn_lab()
    world = await open_world(lab, journey(lab, "start_pad", ["shaker_far", "shaker_near", "shaker_side"], "strict_pad"))
    try:
        await run_to_the_end(world)

        assert world.moves == [
            pick("start_pad", through="start_pad", rests=REFERENCE),
            place("turn_pad", through="turn_pad", held_by=COLUMN_1),
            pick("turn_pad", through="turn_pad_flipped", rests=REFERENCE),
            place("shaker_far", through="shaker_far", held_by=COLUMN_LAST),

            pick("shaker_far", through="shaker_far", rests=REFERENCE),
            place("turn_pad", through="turn_pad_flipped", held_by=COLUMN_LAST),
            pick("turn_pad", through="turn_pad", rests=REFERENCE),
            place("shaker_near", through="shaker_near", held_by=COLUMN_1),

            pick("shaker_near", through="shaker_near", rests=REFERENCE),
            place("turn_pad", through="turn_pad", held_by=COLUMN_1),
            pick("turn_pad", through="turn_pad_side", rests=REFERENCE),
            place("shaker_side", through="shaker_side", held_by=ROW_A),

            pick("shaker_side", through="shaker_side", rests=REFERENCE),
            place("turn_pad", through="turn_pad_side", held_by=ROW_A),
            pick("turn_pad", through="turn_pad", rests=REFERENCE),
            place("strict_pad", through="strict_pad", held_by=COLUMN_1),
        ]
        ended = await world.plate()
        assert (ended.current_location, ended.orientation) == ("strict_pad", REFERENCE)
    finally:
        await close_world(world)


@pytest.mark.slow
@pytest.mark.timeout(120)
async def test_every_shaker_holds_the_plate_the_reference_way_while_it_shakes() -> None:
    lab = turn_lab()
    world = await open_world(lab, journey(lab, "start_pad", ["shaker_far", "shaker_near", "shaker_side"], "strict_pad"))
    try:
        await run_to_the_end(world)

        assert world.at_devices == [
            at("shaker_far", rests=REFERENCE),
            at("shaker_near", rests=REFERENCE),
            at("shaker_side", rests=REFERENCE),
        ]
        assert [lab.shakes(shaker) for shaker in ("shaker_far", "shaker_near", "shaker_side")] == [1, 1, 1]
    finally:
        await close_world(world)


@pytest.mark.slow
@pytest.mark.timeout(120)
async def test_a_plate_leaving_a_shaker_taught_from_column_last_rests_turned_on_a_pad_that_allows_it() -> None:
    lab = turn_lab()
    world = await open_world(lab, journey(lab, "start_pad", ["shaker_far"], "open_pad"))
    try:
        await run_to_the_end(world)

        assert world.moves == [
            pick("start_pad", through="start_pad", rests=REFERENCE),
            place("turn_pad", through="turn_pad", held_by=COLUMN_1),
            pick("turn_pad", through="turn_pad_flipped", rests=REFERENCE),
            place("shaker_far", through="shaker_far", held_by=COLUMN_LAST),

            pick("shaker_far", through="shaker_far", rests=REFERENCE),
            place("open_pad", through="open_pad", held_by=COLUMN_LAST),
        ]
        ended = await world.plate()
        assert (ended.current_location, ended.orientation) == ("open_pad", TURNED)
    finally:
        await close_world(world)


@pytest.mark.slow
@pytest.mark.timeout(120)
async def test_a_route_between_positions_taught_from_one_side_never_visits_the_turn_pad() -> None:
    lab = turn_lab()
    world = await open_world(lab, journey(lab, "start_pad", ["shaker_near"], "open_pad"))
    try:
        await run_to_the_end(world)

        assert world.moves == [
            pick("start_pad", through="start_pad", rests=REFERENCE),
            place("shaker_near", through="shaker_near", held_by=COLUMN_1),
            pick("shaker_near", through="shaker_near", rests=REFERENCE),
            place("open_pad", through="open_pad", held_by=COLUMN_1),
        ]
        assert world.at_devices == [at("shaker_near", rests=REFERENCE)]
        ended = await world.plate()
        assert (ended.current_location, ended.orientation) == ("open_pad", REFERENCE)
    finally:
        await close_world(world)


@pytest.mark.slow
@pytest.mark.timeout(120)
async def test_a_plate_placed_by_hand_turned_is_routed_from_turned() -> None:
    """Turned on the start pad the plate needs no regrip to reach the shaker taught from COLUMN_LAST; one sitting the
    reference way does."""
    lab = turn_lab()
    world = await open_world(lab, journey(lab, "start_pad", ["shaker_far"], "strict_pad"))
    try:
        execution_id = await start_run(world, mode=WorkflowRunMode.LIVE)
        await a_thread_waits_for_its_plate(world, execution_id)

        placed = await world.runtime.labware.register("plate", location="start_pad", turned=True, confirm=True)

        assert await the_end(world, execution_id) == ["COMPLETED"]

        assert world.moves == [
            pick("start_pad", through="start_pad", rests=TURNED),
            place("shaker_far", through="shaker_far", held_by=COLUMN_LAST),

            pick("shaker_far", through="shaker_far", rests=REFERENCE),
            place("turn_pad", through="turn_pad_flipped", held_by=COLUMN_LAST),
            pick("turn_pad", through="turn_pad", rests=REFERENCE),
            place("strict_pad", through="strict_pad", held_by=COLUMN_1),
        ]
        assert world.at_devices == [at("shaker_far", rests=REFERENCE)]
        ended = await world.plate()
        assert (ended.id, ended.current_location, ended.orientation) == (placed.id, "strict_pad", REFERENCE)
    finally:
        await close_world(world)


async def test_with_no_regrip_pad_the_thread_pauses_naming_the_orientation_and_the_arm_does_not_move() -> None:
    lab = turn_lab(without=["turn_pad_flipped", "turn_pad_side"])
    world = await open_world(lab, journey(lab, "start_pad", ["shaker_far"], "open_pad"))
    try:
        paused = await the_pause(world, await start_run(world))

        said = f"{paused.last_error or ''} {paused.pause_message or ''}"
        assert paused.pause_reason == "error"
        assert "regrip pad" in said, said
        assert "shaker_far" in said, said
        assert paused.labware_name is not None and paused.labware_name in said, said
        assert world.moves == []
        assert lab.shakes("shaker_far") == 0
        waiting = await world.plate()
        assert (waiting.current_location, waiting.orientation) == ("start_pad", REFERENCE)
    finally:
        await close_world(world)


@pytest.mark.slow
@pytest.mark.timeout(120)
async def test_a_paused_plate_stated_turned_is_delivered_on_the_retry() -> None:
    lab = turn_lab(without=["turn_pad_flipped", "turn_pad_side"])
    world = await open_world(lab, journey(lab, "start_pad", ["shaker_far"], "open_pad"))
    try:
        execution_id = await start_run(world)
        paused = await the_pause(world, execution_id)
        plate = await world.plate()

        await world.runtime.labware.edit_location(
            plate.id, "start_pad", turned=True, reason="turned by hand", confirm=True,
        )
        await world.runtime.threads.recover(execution_id, paused.id, RecoveryDecision.RETRY, confirm=True)

        assert await the_end(world, execution_id) == ["COMPLETED"]
        assert world.moves == [
            pick("start_pad", through="start_pad", rests=TURNED),
            place("shaker_far", through="shaker_far", held_by=COLUMN_LAST),
            pick("shaker_far", through="shaker_far", rests=REFERENCE),
            place("open_pad", through="open_pad", held_by=COLUMN_LAST),
        ]
        assert world.at_devices == [at("shaker_far", rests=REFERENCE)]
        ended = await world.plate()
        assert (ended.current_location, ended.orientation) == ("open_pad", TURNED)
    finally:
        await close_world(world)


@pytest.mark.slow
@pytest.mark.timeout(120)
async def test_a_regrip_on_a_pad_that_allows_turned_turns_the_plate_half_a_turn() -> None:
    """The rules do not say which of the pad's two teachpoints sets the plate down, so both orders are worked out."""
    lab = turn_lab(without=["turn_pad_side"], turn_pad_allows_turned=True)
    world = await open_world(lab, journey(lab, "start_pad", ["shaker_far"], "open_pad"))
    try:
        await run_to_the_end(world)

        first, set_down, picked_up, delivered = world.moves[:4]
        assert first == pick("start_pad", through="start_pad", rests=REFERENCE)
        assert (set_down.kind, set_down.position, set_down.orientation) == (
            "place", "turn_pad", PlateOrientation.in_a_gripper(COLUMN_1),
        )
        # Set down through COLUMN_1 it rests the reference way; set down through COLUMN_LAST it rests turned.
        on_the_pad = {("turn_pad", "turn_pad_flipped"): REFERENCE, ("turn_pad_flipped", "turn_pad"): TURNED}
        assert picked_up == pick(
            "turn_pad", through=picked_up.teachpoint,
            rests=on_the_pad[(set_down.teachpoint, picked_up.teachpoint)],
        )
        assert delivered == place("shaker_far", through="shaker_far", held_by=COLUMN_LAST)
        assert world.at_devices == [at("shaker_far", rests=REFERENCE)]
    finally:
        await close_world(world)
