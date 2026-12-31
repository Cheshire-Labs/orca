"""An arm goes through the waypoints its path source returns. The stored source returns the saved gateways."""

from collections.abc import AsyncIterator

import pytest
from cheshire_drivers import AccessConfig
from cheshire_drivers.plate_side import PlateSide
from cheshire_drivers.teachpoints import CartesianCoordinates, Teachpoint
from cheshire_drivers.transporter_models import PickAtCoordsRequest, PlaceAtCoordsRequest

import orca.orca as orca
from orca.modes.run_modes import WorkflowRunMode
from orca.resource_models.arm_paths import IArmPaths, MovePaths, PathsAsked, ReachPath, StoredArmPaths
from orca.state.ops_store import OpsHistorySearchQuery
from orca.state.records import GenericOperationDetails
from orca.resource_models.command_effects import path_of_a_reach
from orca.resource_models.labware import LabwareInstance
from orca.resource_models.labware_location_service import InMemoryLabwareLocationService
from orca.resource_models.labware_placeable_interface import IPlateMover
from orca.resource_models.location import Location
from orca.workflow_models.thread_context import ThreadContext
from orca.workflow_models.workflow_context import WorkflowContext
from tests.sdk_features.kit import (
    FeatureWorld,
    KitArm,
    build_world,
    close_world,
    commands,
    new_lab,
    plate_record,
    plate_template,
    run_to_pause,
    submit,
    wait_for_the_end,
)
from tests.setup_package import teachpoint_file
from tests.placements_for_tests import this_tests_placements
from tests.test_helpers import make_command_pipeline
from tests.test_transporter_resolution import _empty_location, _location_with_labware

pytestmark = [pytest.mark.asyncio, pytest.mark.timeout(120)]

_VERTICAL = AccessConfig(name="default_vertical", access_type="vertical")


_COORDINATES = CartesianCoordinates(x=100.0, y=0.0, z=50.0, yaw=180.0, pitch=90.0, roll=0.0)


def _tp(name: str, gateway: str | None = None) -> Teachpoint:
    return Teachpoint(
        name, _COORDINATES,
        orientation="right", access=_VERTICAL, gateway=gateway,
    )


def _names(waypoints: tuple[Teachpoint, ...] | list[Teachpoint]) -> list[str]:
    return [waypoint.position_id for waypoint in waypoints]


class _WatchedPaths(IArmPaths):
    """Records what it was asked, and answers a way in and a way out that differ."""

    def __init__(self) -> None:
        self.asked: list[tuple[str | None, str | None]] = []

    async def paths(self, asked: PathsAsked) -> MovePaths:
        pick = None if asked.pick is None else asked.pick.position_id
        place = None if asked.place is None else asked.place.position_id
        self.asked.append((pick, place))
        return MovePaths(
            pick=None if pick is None else ReachPath((_tp(f"in_to_{pick}"),), (_tp(f"out_of_{pick}"),)),
            place=None if place is None else ReachPath((_tp(f"in_to_{place}"),), (_tp(f"out_of_{place}"),)),
        )


class _NoPath(IArmPaths):
    async def paths(self, asked: PathsAsked) -> MovePaths:
        raise RuntimeError("no path to pad_2")


async def test_the_stored_way_in_is_the_gateway_chain_outermost_first_and_the_way_out_is_its_reverse() -> None:
    store = teachpoint_file(access_configs=[_VERTICAL])
    for teachpoint in (_tp("rail_entry"), _tp("hotel_outer", "rail_entry"), _tp("nest_1", "hotel_outer"), _tp("pad_1")):
        await store.add(teachpoint)
    nest, pad = await store.resolve("nest_1"), await store.resolve("pad_1")
    assert nest is not None and pad is not None

    paths = await StoredArmPaths(store, "arm").paths(PathsAsked(labware=None, pick=nest, place=pad))

    assert paths.pick is not None and paths.place is not None
    assert _names(paths.pick.way_in) == ["rail_entry", "hotel_outer"]
    assert _names(paths.pick.way_out) == ["hotel_outer", "rail_entry"]
    assert paths.place == ReachPath((), ())


async def test_the_stored_source_answers_only_the_end_it_was_asked() -> None:
    store = teachpoint_file(access_configs=[_VERTICAL])
    await store.add(_tp("pad_1"))
    pad = await store.resolve("pad_1")

    paths = await StoredArmPaths(store, "arm").paths(PathsAsked(labware=None, pick=None, place=pad))

    assert paths.pick is None
    assert paths.place == ReachPath((), ())


@pytest.mark.parametrize("gateway, message", [("nowhere", "is not registered"), ("nest_1", "circular gateway")])
async def test_a_saved_gateway_that_is_missing_or_circular_is_refused_when_the_path_is_asked(
    gateway: str, message: str,
) -> None:
    store = teachpoint_file(access_configs=[_VERTICAL])
    await store.add(_tp("nest_1", gateway))
    nest = await store.resolve("nest_1")

    with pytest.raises(ValueError, match=message):
        await StoredArmPaths(store, "arm").paths(PathsAsked(labware=None, pick=nest, place=None))


@pytest.fixture
async def world() -> AsyncIterator[FeatureWorld]:
    plate = plate_template()

    @orca.thread(labware=plate, start="pad_1", end="pad_2")
    async def plate_journey(ctx: ThreadContext):
        return
        yield

    @orca.workflow(name="carried")
    def workflow(wf: WorkflowContext) -> None:
        wf.start(plate_journey)

    built = await build_world(new_lab(), workflow)
    try:
        yield built
    finally:
        await close_world(built)


def _sent(world: FeatureWorld, monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, list[str], list[str]]]:
    """Each pick and place the arm's driver receives from here on, with the waypoints it was sent."""
    sent: list[tuple[str, list[str], list[str]]] = []
    driver = world.lab.driver("arm")
    assert isinstance(driver, KitArm)
    real_pick, real_place = driver.pick_at_coords, driver.place_at_coords

    async def pick(request: PickAtCoordsRequest) -> None:
        sent.append(("pick", _names(request.way_in), _names(request.way_out)))
        await real_pick(request)

    async def place(request: PlaceAtCoordsRequest) -> None:
        sent.append(("place", _names(request.way_in), _names(request.way_out)))
        await real_place(request)

    monkeypatch.setattr(driver, "pick_at_coords", pick)
    monkeypatch.setattr(driver, "place_at_coords", place)
    return sent


_THROUGH_THE_BOUND_PATHS = [
    ("pick", ["in_to_pad_1"], ["out_of_pad_1"]),
    ("place", ["in_to_pad_2"], ["out_of_pad_2"]),
]


async def test_a_runs_move_asks_for_both_ends_once_and_sends_the_arm_the_waypoints_it_got(
    world: FeatureWorld, monkeypatch: pytest.MonkeyPatch,
) -> None:
    paths = _WatchedPaths()
    world.lab.arm.bind_arm_paths(paths)
    sent = _sent(world, monkeypatch)

    execution_id = await submit(world, mode=WorkflowRunMode.SIM)

    assert set((await wait_for_the_end(world, execution_id)).values()) == {"COMPLETED"}
    assert paths.asked == [("pad_1", "pad_2")]
    assert sent == _THROUGH_THE_BOUND_PATHS


async def test_an_operators_routed_move_asks_for_both_ends_and_sends_the_arm_the_waypoints_it_got(
    world: FeatureWorld, monkeypatch: pytest.MonkeyPatch,
) -> None:
    paths = _WatchedPaths()
    world.lab.arm.bind_arm_paths(paths)
    sent = _sent(world, monkeypatch)
    plate_id = (await world.runtime.labware.register("plate", location="pad_1", confirm=True)).id

    await world.runtime.labware.move(plate_id, "pad_2", confirm=True)

    assert (await plate_record(world, plate_id)).location == "pad_2"
    assert paths.asked == [("pad_1", "pad_2")]
    assert sent == _THROUGH_THE_BOUND_PATHS


async def _recorded(world: FeatureWorld) -> list[tuple[str, list[str], list[str]]]:
    """Each pick and place on the record, with the waypoints its record names."""
    hits = await world.runtime.system.ops_history.store.search(OpsHistorySearchQuery())
    reaches: list[tuple[str, list[str], list[str]]] = []
    for _, record in hits:
        for op in record.operations:
            details = op.details
            if not isinstance(details, GenericOperationDetails) or not details.command.endswith("_at_coords"):
                continue
            args = eval(details.args_repr, {"__builtins__": {}})
            for waypoint in (*args["way_in"], *args["way_out"]):
                assert waypoint["coordinates"] == _COORDINATES.model_dump()
            reaches.append((
                details.command.removesuffix("_at_coords"),
                [waypoint["position_id"] for waypoint in args["way_in"]],
                [waypoint["position_id"] for waypoint in args["way_out"]],
            ))
    return reaches


async def test_a_runs_move_records_the_waypoints_the_arm_was_sent(world: FeatureWorld) -> None:
    world.lab.arm.bind_arm_paths(_WatchedPaths())

    execution_id = await submit(world, mode=WorkflowRunMode.SIM)

    assert set((await wait_for_the_end(world, execution_id)).values()) == {"COMPLETED"}
    assert await _recorded(world) == _THROUGH_THE_BOUND_PATHS


async def test_an_operators_routed_move_records_the_waypoints_the_arm_was_sent(world: FeatureWorld) -> None:
    world.lab.arm.bind_arm_paths(_WatchedPaths())
    plate_id = (await world.runtime.labware.register("plate", location="pad_1", confirm=True)).id

    await world.runtime.labware.move(plate_id, "pad_2", confirm=True)

    assert await _recorded(world) == _THROUGH_THE_BOUND_PATHS


async def test_a_move_whose_path_cannot_be_had_prepares_no_site_sends_the_arm_nothing_and_leaves_the_plate(
    world: FeatureWorld, monkeypatch: pytest.MonkeyPatch,
) -> None:
    world.lab.arm.bind_arm_paths(_NoPath())
    prepared: list[str] = []
    real_prepare = Location.prepare_for_pick

    async def prepare(site: Location, labware: LabwareInstance | None, mover: IPlateMover) -> None:
        prepared.append(site.position_id)
        await real_prepare(site, labware, mover)

    monkeypatch.setattr(Location, "prepare_for_pick", prepare)

    _, paused = await run_to_pause(world)

    assert prepared == []
    assert commands(world, "arm") == []
    assert paused.labware_id is not None
    assert (await plate_record(world, paused.labware_id)).location == "pad_1"


@pytest.mark.parametrize("picking, asked", [(True, ("pad_1", None)), (False, (None, "pad_1"))])
async def test_a_pick_or_a_place_on_its_own_asks_for_that_end_only(
    picking: bool, asked: tuple[str | None, str | None],
) -> None:
    arm = new_lab().arm
    paths = _WatchedPaths()
    arm.bind_arm_paths(paths)
    pipeline = make_command_pipeline(InMemoryLabwareLocationService(this_tests_placements()))
    site = await _location_with_labware("pad_1") if picking else _empty_location("pad_1")

    path = await path_of_a_reach(pipeline, arm, site, None, picking, PlateSide.COLUMN_1)

    assert paths.asked == [asked]
    assert _names(path.way_in) == ["in_to_pad_1"]
    assert _names(path.way_out) == ["out_of_pad_1"]
