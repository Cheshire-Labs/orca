"""An operator's move goes along the route graph a workflow uses, each hop by the mover on that edge.

It holds every mover on the route until it ends, claims every position on the route in one attempt, and refuses
rather than waits: a held position names its holder, a busy mover is named, and no route says so.
"""

import asyncio
import json
from collections.abc import AsyncIterator

import pytest

from cheshire_drivers import CartesianCoordinates
from cheshire_drivers.plate_side import PlateOrientation, PlateSide
from cheshire_drivers.teachpoints import Teachpoint

import orca.orca as orca
from tests.operation_answers import answered
from orca.devices.device_interfaces import IShaker
from orca.events.execution_context import OperatorMoveContext
from orca.resource_models.device_error import DeviceUnderExternalControlError, SlotOccupiedError
from orca.device_commands.exceptions import DeviceLockedError
from orca.resource_models.plate_pad import PlatePad
from orca.runtime.errors import LocationReservedError
from orca.modes.sim_pacing import SimPacer
from orca.operations.labware import MoveLabwareOperation
from orca.operations.labware_models import MoveLabwareRequest
from orca.runtime.routed_move import RoutedMove, RoutedMoveStoppedError
from orca.runtime.system_event_bus import SystemEventBus
from orca.resource_models.jaw_widths import JawWidths
from orca.system.plate_routes import ArmReach, PlateRoute, PlateRoutes, PutDown
from orca.system.reservation_manager.errors import NoRouteError
from orca.system.reservation_manager.location_reservation import ReservationPriority
from orca.runtime.errors import LabwareInUseByThreadError
from orca.workflow_models.action_context import ActionContext
from orca.workflow_models.method_context import MethodContext
from orca.workflow_models.thread_context import ThreadContext
from orca.workflow_models.workflow_context import WorkflowContext
from orca.resource_models.transporter import Transporter
from tests.real_device_path import the_real_device_path
from tests.setup_package import with_teachpoints, write_teachpoints
from tests.sdk_features.kit import (
    KitArm,
    taught,
    LH_ENTRY,
    PLATE_SITE,
    FeatureWorld,
    Hold,
    build_world,
    close_world,
    commands,
    events,
    labware_of,
    new_lab,
    plate_record,
    plate_template,
    statuses,
    submit,
    wait_for_a_pause,
    wait_for_the_end,
)

pytestmark = [pytest.mark.asyncio, pytest.mark.timeout(120)]

ON_THE_DECK = f"lh/{PLATE_SITE}"
HANDLERS_GRIPPER = "lh/gripper"
SECOND_HANDOFF = "lh/carrier-7-3"
SHELF = "hotel/shelf_1"


@pytest.fixture
async def world() -> AsyncIterator[FeatureWorld]:
    lab = new_lab()
    lab.more_locations["island"] = PlatePad("island")
    plate = plate_template()

    @orca.thread(labware=plate, start="pad_1", end="pad_1")
    async def plate_journey(ctx: ThreadContext):
        return
        yield

    @orca.workflow(name="routed_move")
    def workflow(wf: WorkflowContext) -> None:
        wf.start(plate_journey)

    built = await build_world(lab, workflow)
    try:
        yield built
    finally:
        await close_world(built)


async def _a_plate_at(world: FeatureWorld, position_id: str) -> str:
    snapshot = await world.runtime.labware.register("plate", location=position_id, confirm=True)
    return snapshot.id


async def _move(world: FeatureWorld, plate_id: str, to: str) -> tuple[str, ...]:
    result = await world.runtime.labware.move(plate_id, to, confirm=True)
    return result.path


async def _claimable(world: FeatureWorld, plate_id: str, position_id: str) -> bool:
    """Whether a stranger could claim the position now: nothing the move took is still held."""
    system = world.build.system
    labware = next(lw for lw in system.labwares if lw.id == plate_id)
    claim = await system.position_claims.try_acquire_placement_reservation(
        "a-stranger", labware, system.system_map.get_location(position_id), priority=ReservationPriority.ORDINARY,
    )
    if claim is None:
        return False
    claim.release_reservation()
    return True


def _movers_held(world: FeatureWorld) -> dict[str, bool]:
    return {m.name: m.under_external_control for m in world.build.system.movers}


async def test_a_plate_on_a_handler_slot_leaves_the_deck_by_the_gripper_then_the_arm(world: FeatureWorld) -> None:
    plate_id = await _a_plate_at(world, ON_THE_DECK)

    result = await world.runtime.labware.move(plate_id, "pad_1", confirm=True)

    assert result.path == (ON_THE_DECK, LH_ENTRY, "pad_1")
    assert result.movers == (HANDLERS_GRIPPER, "arm")
    assert (await plate_record(world, plate_id)).location == "pad_1"
    [deck_move] = commands(world, "lh", "move_plate")
    assert (deck_move.args["from_position"], deck_move.args["to_position"]) == (PLATE_SITE, LH_ENTRY.split("/", 1)[1])
    assert [c.args["position_id"] for c in commands(world, "arm")] == [LH_ENTRY, "pad_1"]


async def test_a_move_with_one_hop_is_one_edge(world: FeatureWorld) -> None:
    plate_id = await _a_plate_at(world, "pad_1")

    assert await _move(world, plate_id, "pad_2") == ("pad_1", "pad_2")
    assert (await plate_record(world, plate_id)).location == "pad_2"
    assert commands(world, "lh") == []


async def test_a_position_no_route_reaches_is_refused_before_anything_moves(world: FeatureWorld) -> None:
    plate_id = await _a_plate_at(world, "pad_1")

    with pytest.raises(NoRouteError, match="island"):
        await _move(world, plate_id, "island")

    assert (await plate_record(world, plate_id)).location == "pad_1"
    assert commands(world, "arm") == []


async def test_a_position_a_workflow_holds_refuses_the_move_and_names_the_holder(world: FeatureWorld) -> None:
    plate_id = await _a_plate_at(world, ON_THE_DECK)
    system = world.build.system
    labware = next(lw for lw in system.labwares if lw.id == plate_id)
    held = await system.position_claims.try_acquire_placement_reservation(
        "a-thread", labware, system.system_map.get_location("pad_1"), priority=ReservationPriority.MOVE_TARGET,
    )
    assert held is not None

    with pytest.raises(LocationReservedError) as refused:
        await _move(world, plate_id, "pad_1")

    assert refused.value.position_id == "pad_1"
    assert refused.value.holder_thread_id == "a-thread"
    assert (await plate_record(world, plate_id)).location == ON_THE_DECK
    assert commands(world, "lh") == [] and commands(world, "arm") == []
    assert not any(_movers_held(world).values())
    assert await _claimable(world, plate_id, LH_ENTRY)


async def test_an_occupied_position_on_the_route_refuses_the_move(world: FeatureWorld) -> None:
    plate_id = await _a_plate_at(world, ON_THE_DECK)
    await _a_plate_at(world, LH_ENTRY)

    with pytest.raises(SlotOccupiedError):
        await _move(world, plate_id, "pad_1")

    assert commands(world, "lh") == []


@pytest.mark.parametrize("blocked, free", [(LH_ENTRY, SECOND_HANDOFF), (SECOND_HANDOFF, LH_ENTRY)])
async def test_of_two_equal_routes_the_one_with_a_free_handoff_is_taken(blocked: str, free: str) -> None:
    lab = new_lab(extra_teachpoints=[SECOND_HANDOFF])
    plate = plate_template()

    @orca.thread(labware=plate, start="pad_1", end="pad_1")
    async def plate_journey(ctx: ThreadContext):
        return
        yield

    @orca.workflow(name="routed_move_two_handoffs")
    def workflow(wf: WorkflowContext) -> None:
        wf.start(plate_journey)

    built = await build_world(lab, workflow)
    try:
        plate_id = await _a_plate_at(built, ON_THE_DECK)
        await _a_plate_at(built, blocked)

        assert await _move(built, plate_id, "pad_1") == (ON_THE_DECK, free, "pad_1")
    finally:
        await close_world(built)


async def test_every_mover_on_the_route_is_held_until_the_move_ends(world: FeatureWorld) -> None:
    plate_id = await _a_plate_at(world, ON_THE_DECK)
    placing = Hold()
    world.lab.log("arm").holds["place_at_coords"] = placing

    move = asyncio.create_task(_move(world, plate_id, "pad_1"))
    await asyncio.wait_for(placing.started.wait(), timeout=30)

    assert _movers_held(world) == {HANDLERS_GRIPPER: True, "arm": True}
    placing.finish.set()
    await move
    assert _movers_held(world) == {HANDLERS_GRIPPER: False, "arm": False}


async def test_a_busy_mover_refuses_the_move_instead_of_waiting(world: FeatureWorld) -> None:
    plate_id = await _a_plate_at(world, "pad_1")

    async with world.lab.arm.lock.held_for("a thread's move"):
        with pytest.raises(DeviceLockedError, match="arm"):
            await asyncio.wait_for(_move(world, plate_id, "pad_2"), timeout=5)

    assert (await plate_record(world, plate_id)).location == "pad_1"
    assert not any(_movers_held(world).values())


async def test_a_failed_hop_says_where_the_plate_stopped_and_lets_go_of_everything(world: FeatureWorld) -> None:
    plate_id = await _a_plate_at(world, ON_THE_DECK)
    world.lab.log("arm").failures["place_at_coords"] = 1

    with pytest.raises(RoutedMoveStoppedError) as stopped:
        await _move(world, plate_id, "pad_1")

    interrupted = stopped.value.interrupted
    assert (interrupted.from_site, interrupted.to_site) == (LH_ENTRY, "pad_1")
    assert stopped.value.stopped_at == (await plate_record(world, plate_id)).location == "arm/gripper"
    assert not any(_movers_held(world).values())
    assert await _claimable(world, plate_id, "pad_1")


async def test_a_later_hop_whose_arm_cannot_hold_the_plate_is_refused_before_the_first_hop(world: FeatureWorld) -> None:
    """Refused at the handoff, the plate would be left part way; the operator hears why before anything moves."""
    plate_id = await _a_plate_at(world, ON_THE_DECK)
    devices = world.lab.stores.root / "devices"
    devices.mkdir(parents=True, exist_ok=True)
    (devices / "arm.json").write_text(json.dumps({"grip_range": {"min_mm": 8.0, "max_mm": 30.0}}), encoding="utf-8")

    with answered() as refused:
        await MoveLabwareOperation(world.runtime).run(MoveLabwareRequest(labware_id=plate_id, location="pad_1"))

    assert refused.value.surface_code() == "validation_error"
    assert "holds 8 to 30 mm" in refused.value.message
    assert commands(world, "lh", "move_plate") == []
    assert (await plate_record(world, plate_id)).location == ON_THE_DECK
    assert not any(_movers_held(world).values())


async def test_a_plate_left_in_the_jaws_finishes_from_there(world: FeatureWorld) -> None:
    plate_id = await _a_plate_at(world, "pad_1")
    world.lab.log("arm").failures["place_at_coords"] = 1
    with pytest.raises(RoutedMoveStoppedError):
        await _move(world, plate_id, "pad_2")

    assert await _move(world, plate_id, "pad_2") == ("arm/gripper", "pad_2")
    assert (await plate_record(world, plate_id)).location == "pad_2"
    assert [c.method for c in commands(world, "arm")] == ["pick_at_coords", "place_at_coords", "place_at_coords"]


async def test_a_plate_left_in_the_jaws_can_go_back_onto_the_deck_it_came_from(world: FeatureWorld) -> None:
    plate_id = await _a_plate_at(world, ON_THE_DECK)
    world.lab.log("arm").failures["place_at_coords"] = 1
    with pytest.raises(RoutedMoveStoppedError):
        await _move(world, plate_id, "pad_1")

    assert await _move(world, plate_id, ON_THE_DECK) == ("arm/gripper", LH_ENTRY, ON_THE_DECK)
    assert (await plate_record(world, plate_id)).location == ON_THE_DECK


async def test_a_device_an_operator_holds_on_the_route_refuses_before_anything_moves(world: FeatureWorld) -> None:
    plate_id = await _a_plate_at(world, "pad_1")
    world.lab.shaker_1.take_external_control()

    with pytest.raises(DeviceUnderExternalControlError):
        await _move(world, plate_id, "shaker_1")

    assert commands(world, "arm") == []
    assert (await plate_record(world, plate_id)).location == "pad_1"


async def test_while_a_move_runs_its_route_is_held_against_a_thread_and_an_operator(world: FeatureWorld) -> None:
    plate_id = await _a_plate_at(world, "pad_1")
    other_id = await _a_plate_at(world, "pad_2")
    placing = Hold()
    world.lab.log("arm").holds["place_at_coords"] = placing
    system = world.build.system
    other = next(lw for lw in system.labwares if lw.id == other_id)
    move = asyncio.create_task(_move(world, plate_id, "shaker_1"))
    await asyncio.wait_for(placing.started.wait(), timeout=30)

    arriving = await system.position_claims.try_acquire_placement_reservation(
        "a-thread", other, system.system_map.resolve_journey_location("shaker_1"), priority=ReservationPriority.MOVE_TARGET,
    )
    with pytest.raises(LocationReservedError) as refused:
        await world.runtime.labware.edit_location(other_id, "shaker_1", reason="test", confirm=True)

    placing.finish.set()
    await move
    assert arriving is None, "a thread's arriving plate must not displace the move's claim"
    assert refused.value.operator_move
    assert "operator's move" in str(refused.value)


async def test_each_hop_is_published_as_an_operator_move_not_under_a_thread(world: FeatureWorld) -> None:
    plate_id = await _a_plate_at(world, ON_THE_DECK)
    world.collector.clear()

    await _move(world, plate_id, "pad_1")

    published = events(world, "OPERATOR_MOVE.")
    hops = [e.context for e in published if isinstance(e.context, OperatorMoveContext)]
    assert len(hops) == len(published)
    assert {(hop.source, hop.target) for hop in hops} == {(ON_THE_DECK, LH_ENTRY), (LH_ENTRY, "pad_1")}
    assert "COMPLETED" in {e.status for e in published}
    assert events(world, "ACTION.") == []


async def test_a_plate_in_the_jaws_is_never_put_down_on_another_devices_site_to_get_past_it() -> None:
    lab = new_lab()
    lab.more_locations["island"] = PlatePad("island")
    second_arm = KitArm("arm_2")
    lab.drivers["arm_2"] = second_arm
    the_real_device_path().simulate_with("arm_2", second_arm)
    lab.more_transporters.append(taught(lab.stores, Transporter("arm_2"), ["shaker_1", "island"]))
    plate = plate_template()

    @orca.thread(labware=plate, start="pad_1", end="pad_1")
    async def plate_journey(ctx: ThreadContext):
        return
        yield

    @orca.workflow(name="routed_move_corridor")
    def workflow(wf: WorkflowContext) -> None:
        wf.start(plate_journey)

    built = await build_world(lab, workflow)
    try:
        plate_id = await _a_plate_at(built, "pad_1")
        built.lab.log("arm").failures["place_at_coords"] = 1
        with pytest.raises(RoutedMoveStoppedError):
            await _move(built, plate_id, "pad_2")

        with pytest.raises(NoRouteError, match="device's site"):
            await _move(built, plate_id, "island")

        assert (await plate_record(built, plate_id)).location == "arm/gripper"
    finally:
        await close_world(built)


@pytest.mark.slow
@pytest.mark.timeout(120)
async def test_during_a_paused_run_a_plate_moves_by_hand_and_the_thread_carries_on_from_where_it_was_put() -> None:
    lab = new_lab()
    plate = plate_template()

    @orca.action(device=lab.shaker_1, inputs=[plate])
    async def shake(ctx: ActionContext) -> None:
        await ctx.device(IShaker).shake(duration=1, speed=100)

    @orca.method
    async def shaking(ctx: MethodContext):
        yield shake

    @orca.thread(labware=plate, start="pad_1", end="pad_1")
    async def plate_journey(ctx: ThreadContext):
        yield shaking

    @orca.workflow(name="routed_move_paused_run")
    def workflow(wf: WorkflowContext) -> None:
        wf.start(plate_journey)

    built = await build_world(lab, workflow)
    try:
        shaking_now = Hold()
        built.lab.log("shaker_1").holds["shake"] = shaking_now
        execution_id = await submit(built)
        await asyncio.wait_for(shaking_now.started.wait(), timeout=30)
        [run_plate] = labware_of(built, execution_id, "plate")
        bystander = await _a_plate_at(built, "pad_2")
        built.runtime.pause_execution(execution_id)

        with pytest.raises(LabwareInUseByThreadError, match="is in an action"):
            await _move(built, run_plate, SHELF)
        assert await _move(built, bystander, SHELF) == ("pad_2", SHELF)

        shaking_now.finish.set()
        await wait_for_a_pause(built, execution_id)
        assert await _move(built, run_plate, "pad_2") == ("shaker_1/slot", "pad_2")

        built.runtime.resume_execution(execution_id)
        assert set((await wait_for_the_end(built, execution_id)).values()) == {"COMPLETED"}, statuses(built, execution_id)
        assert (await plate_record(built, run_plate)).location == "pad_1"
    finally:
        await close_world(built)


def _teachpoint(name: str, x: float, *, gripper_at: PlateSide = PlateSide.COLUMN_1, site: str | None = None) -> Teachpoint:
    return Teachpoint(
        name, CartesianCoordinates(x, 200, 300, 0, 90, 180), orientation="right", gripper_at=gripper_at, site=site,
    )


async def _open_turn_world(*, regrip_pad: bool) -> FeatureWorld:
    """The pads are taught at COLUMN_1 and the shaker at COLUMN_LAST. With ``regrip_pad``, ``pad_2`` is taught at
    COLUMN_LAST too."""
    lab = new_lab()
    taught = [
        _teachpoint("pad_1", 100.0),
        _teachpoint("pad_2", 200.0),
        _teachpoint("shaker_1", 300.0, gripper_at=PlateSide.COLUMN_LAST),
    ]
    if regrip_pad:
        taught.append(_teachpoint("pad_2_flipped", 250.0, gripper_at=PlateSide.COLUMN_LAST, site="pad_2"))
    with_teachpoints(lab.arm, write_teachpoints(lab.stores, "arm", taught))
    plate = plate_template()

    @orca.thread(labware=plate, start="pad_1", end="pad_1")
    async def plate_journey(ctx: ThreadContext):
        return
        yield

    @orca.workflow(name="routed_move_with_a_regrip")
    def workflow(wf: WorkflowContext) -> None:
        wf.start(plate_journey)

    return await build_world(lab, workflow)


@pytest.fixture
async def turn_world() -> AsyncIterator[FeatureWorld]:
    built = await _open_turn_world(regrip_pad=True)
    try:
        yield built
    finally:
        await close_world(built)


async def _orientation(world: FeatureWorld, plate_id: str) -> PlateOrientation | None:
    return (await world.runtime.labware.get_by_id(plate_id)).orientation


async def test_a_plate_for_a_device_taught_from_the_other_side_is_regripped_on_the_pad_on_the_way(
    turn_world: FeatureWorld,
) -> None:
    plate_id = await _a_plate_at(turn_world, "pad_1")

    assert await _move(turn_world, plate_id, "shaker_1") == ("pad_1", "pad_2", "shaker_1/slot")
    assert (await plate_record(turn_world, plate_id)).location == "shaker_1/slot"
    assert await _orientation(turn_world, plate_id) == PlateOrientation()


async def test_with_the_regrip_pad_occupied_the_move_is_refused_and_nothing_moves(turn_world: FeatureWorld) -> None:
    plate_id = await _a_plate_at(turn_world, "pad_1")
    await _a_plate_at(turn_world, "pad_2")

    with pytest.raises(SlotOccupiedError, match="The route to .* stops at pad_2, and pad_2 already holds .* Move .* off pad_2"):
        await _move(turn_world, plate_id, "shaker_1")

    assert commands(turn_world, "arm") == []
    assert (await plate_record(turn_world, plate_id)).location == "pad_1"


async def test_with_no_regrip_pad_the_move_says_the_orientation_is_why_and_the_plate_is_not_picked_up() -> None:
    world = await _open_turn_world(regrip_pad=False)
    try:
        plate_id = await _a_plate_at(world, "pad_1")

        with pytest.raises(
            NoRouteError, match="is the reference way.*shaker_1/slot takes a plate the reference way only, and no regrip pad",
        ):
            await _move(world, plate_id, "shaker_1")

        assert commands(world, "arm") == []
        assert (await plate_record(world, plate_id)).location == "pad_1"
    finally:
        await close_world(world)


async def test_a_plate_held_the_wrong_way_in_the_jaws_is_put_down_on_the_pad_regripped_and_delivered(
    turn_world: FeatureWorld,
) -> None:
    plate_id = await _a_plate_at(turn_world, "pad_1")
    turn_world.lab.log("arm").failures["place_at_coords"] = 1
    with pytest.raises(RoutedMoveStoppedError):
        await _move(turn_world, plate_id, "pad_2")

    assert await _move(turn_world, plate_id, "shaker_1") == ("arm/gripper", "pad_2", "shaker_1/slot")
    assert (await plate_record(turn_world, plate_id)).location == "shaker_1/slot"
    assert await _orientation(turn_world, plate_id) == PlateOrientation()


async def test_a_move_that_needs_no_regrip_goes_straight_there(turn_world: FeatureWorld) -> None:
    """From the regrip pad the arm picks through its COLUMN_LAST teachpoint and needs no turn on the way."""
    plate_id = await _a_plate_at(turn_world, "pad_2")

    assert await _move(turn_world, plate_id, "shaker_1") == ("pad_2", "shaker_1/slot")
    assert await _orientation(turn_world, plate_id) == PlateOrientation()


class _PutDownThroughColumnLast(PlateRoutes):
    """The planner's choice when two put-downs on the pad are equally good: through the pad's second teachpoint."""

    def routes_from_the_jaws(
        self, held_in: PlateOrientation, mover: str, gripper: str, picked_from: str | None, target: str,
        lands_turned: bool | None = None, *, widths: JawWidths, has_sides: bool = True,
    ) -> list[PlateRoute]:
        return [PlateRoute(
            (gripper, "pad_2", target),
            (PutDown(PlateSide.COLUMN_LAST), ArmReach(PlateSide.COLUMN_1, PlateSide.COLUMN_LAST)),
        )]


async def test_a_put_down_from_the_jaws_goes_through_the_gripper_at_the_route_chose(turn_world: FeatureWorld) -> None:
    """The arm's first teachpoint at the pad is at COLUMN_1. Going through it would leave the plate turned the
    wrong way for the rest of the route."""
    plate_id = await _a_plate_at(turn_world, "pad_1")
    turn_world.lab.log("arm").failures["place_at_coords"] = 1
    with pytest.raises(RoutedMoveStoppedError):
        await _move(turn_world, plate_id, "pad_2")
    system = turn_world.build.system
    routed = RoutedMove(system, SystemEventBus(), lambda: SimPacer(None), _PutDownThroughColumnLast(system.system_map))
    plate = next(labware for labware in system.labwares if labware.id == plate_id)

    await routed.move(plate, system.system_map.get_location("shaker_1/slot"))

    assert await _orientation(turn_world, plate_id) == PlateOrientation()


class _PutDownFromEmptyJaws(PlateRoutes):
    def routes(
        self, orientation: PlateOrientation, source: str, target: str, lands_turned: bool | None = None,
        *, widths: JawWidths, has_sides: bool = True,
    ) -> list[PlateRoute]:
        return [PlateRoute((source, target), (PutDown(PlateSide.COLUMN_1),))]


async def test_a_put_down_with_nothing_in_the_jaws_is_refused_before_the_arm_moves(turn_world: FeatureWorld) -> None:
    plate_id = await _a_plate_at(turn_world, "pad_1")
    system = turn_world.build.system
    routed = RoutedMove(system, SystemEventBus(), lambda: SimPacer(None), _PutDownFromEmptyJaws(system.system_map))
    plate = next(labware for labware in system.labwares if labware.id == plate_id)

    with pytest.raises(Exception, match="the jaws do not hold it"):
        await routed.move(plate, system.system_map.get_location("pad_2"))

    assert commands(turn_world, "arm") == []
    assert (await plate_record(turn_world, plate_id)).location == "pad_1"


async def test_a_move_asked_to_land_turned_lands_turned(turn_world: FeatureWorld) -> None:
    plate_id = await _a_plate_at(turn_world, "pad_1")

    result = await turn_world.runtime.labware.move(plate_id, "pad_2", turned=True, confirm=True)

    assert result.path == ("pad_1", "pad_2")
    assert await _orientation(turn_world, plate_id) == PlateOrientation(turned=True)


async def test_a_plate_already_there_the_other_way_round_is_turned_by_a_regrip(turn_world: FeatureWorld) -> None:
    """pad_1 has one teachpoint, so the plate leaves it, is regripped on pad_2 and comes back turned."""
    plate_id = await _a_plate_at(turn_world, "pad_1")

    result = await turn_world.runtime.labware.move(plate_id, "pad_1", turned=True, confirm=True)

    assert result.path == ("pad_1", "pad_2", "pad_1")
    assert (await plate_record(turn_world, plate_id)).location == "pad_1"
    assert await _orientation(turn_world, plate_id) == PlateOrientation(turned=True)


async def test_a_plate_already_there_the_way_asked_is_refused_as_already_there(turn_world: FeatureWorld) -> None:
    plate_id = await _a_plate_at(turn_world, "pad_1")

    with pytest.raises(NoRouteError, match="is already at pad_1"):
        await turn_world.runtime.labware.move(plate_id, "pad_1", turned=False, confirm=True)

    assert commands(turn_world, "arm") == []


async def test_a_move_asked_to_land_turned_where_the_target_does_not_allow_it_is_refused(
    turn_world: FeatureWorld,
) -> None:
    plate_id = await _a_plate_at(turn_world, "pad_1")

    with answered() as refused:
        await MoveLabwareOperation(turn_world.runtime).run(
            MoveLabwareRequest(labware_id=plate_id, location="shaker_1", turned=True),
        )

    assert refused.value.surface_code() == "orientation_not_allowed"
    assert "would sit turned at shaker_1/slot, which does not allow that" in str(refused.value)
    assert commands(turn_world, "arm") == []
    assert (await plate_record(turn_world, plate_id)).location == "pad_1"


async def test_the_move_operation_passes_the_way_round_asked_for(turn_world: FeatureWorld) -> None:
    plate_id = await _a_plate_at(turn_world, "pad_1")

    await MoveLabwareOperation(turn_world.runtime).run(MoveLabwareRequest(labware_id=plate_id, location="pad_2", turned=True))

    assert await _orientation(turn_world, plate_id) == PlateOrientation(turned=True)
