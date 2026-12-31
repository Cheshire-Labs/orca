"""One arm, three shakers taught from three sides, a turn pad and three other pads, with every arm move watched.

The arm's teachpoints, and the side each one's gripper is at:

    start_pad          COLUMN_1
    turn_pad           COLUMN_1
    turn_pad_flipped   COLUMN_LAST, site turn_pad
    turn_pad_side      ROW_A, site turn_pad
    shaker_near        COLUMN_1
    shaker_far         COLUMN_LAST
    shaker_side        ROW_A
    strict_pad         COLUMN_1
    open_pad           COLUMN_1

`start_pad` and `open_pad` allow a plate turned. `turn_pad` and `strict_pad` take it the reference way only, as
every device's site does.
"""

from collections.abc import AsyncGenerator, Sequence
from dataclasses import dataclass, field
from typing import Literal

from cheshire_drivers import CartesianCoordinates as C
from cheshire_drivers import Teachpoint
from cheshire_drivers.move_parameters import MoveParameterPatch
from cheshire_drivers.plate_side import PlateOrientation, PlateSide
from cheshire_drivers.transporter_models import PickAtCoordsRequest, PlaceAtCoordsRequest

import orca.orca as orca
from orca.devices.device_interfaces import IShaker
from orca.events.event_bus import EventBus
from orca.modes.run_modes import WorkflowRunMode
from orca.runtime.status_models import LabwareSnapshot, ThreadSnapshot
from orca.runtime.system_runtime import SystemRuntime
from orca.sdk.build import LocationValue, Topology
from orca.sdk.devices import PlatePad, Shaker, Transporter
from orca.sdk.labware import PlateTemplate
from orca.spawn import LEAVE_IN_PLACE
from orca.workflow_models.action_context import ActionContext
from orca.workflow_models.action_template import ActionTemplate
from orca.workflow_models.method_context import MethodContext
from orca.workflow_models.method_template import IMethodTemplate, MethodTemplate
from orca.workflow_models.thread_context import ThreadContext
from orca.workflow_models.thread_template import StartArg
from orca.workflow_models.workflow_context import WorkflowContext
from orca.workflow_models.workflow_templates import WorkflowTemplate
from tests.memory_activity import memory_ops_store, memory_runtime
from tests.real_device_path import the_real_device_path
from tests.sdk_features.kit import PLATE_TYPE, KitArm, KitShaker
from tests.setup_package import PackageSetupStoreFactory, package_stores, with_teachpoints, write_teachpoints
from tests.test_helpers import wait_until

REFERENCE, TURNED = PlateOrientation(), PlateOrientation(turned=True)
COLUMN_1, COLUMN_LAST, ROW_A = PlateSide.COLUMN_1, PlateSide.COLUMN_LAST, PlateSide.ROW_A
SHAKERS = ("shaker_near", "shaker_far", "shaker_side")
GRIPPER = "arm/gripper"


def recorded_at(position: str) -> str:
    """The location the labware record names for a plate at `position`: a shaker holds its plate in a slot."""
    return f"{position}/slot" if position in SHAKERS else position
FINAL = ("COMPLETED", "ABORTED", "STOPPED", "FAILED")


@dataclass(frozen=True)
class Taught:
    name: str
    site: str
    gripper_at: PlateSide
    x: float


TEACHPOINTS = (
    Taught("start_pad", "start_pad", COLUMN_1, 100.0),
    Taught("turn_pad", "turn_pad", COLUMN_1, 200.0),
    Taught("turn_pad_flipped", "turn_pad", COLUMN_LAST, 210.0),
    Taught("turn_pad_side", "turn_pad", ROW_A, 220.0),
    Taught("shaker_near", "shaker_near", COLUMN_1, 300.0),
    Taught("shaker_far", "shaker_far", COLUMN_LAST, 400.0),
    Taught("shaker_side", "shaker_side", ROW_A, 500.0),
    Taught("strict_pad", "strict_pad", COLUMN_1, 600.0),
    Taught("open_pad", "open_pad", COLUMN_1, 700.0),
)
_NAME_AT_X = {taught.x: taught.name for taught in TEACHPOINTS}


@dataclass(frozen=True)
class ArmMove:
    """One pick or place, with the plate's record read just before the arm moved.

    Before a pick the plate rests at the position, so `orientation` says whether it sits turned there.
    Before a place the plate is in the gripper, so `orientation` names the side the gripper holds.
    """

    kind: Literal["pick", "place"]
    position: str
    teachpoint: str
    plate_was_at: str | None
    orientation: PlateOrientation | None


@dataclass(frozen=True)
class AtDevice:
    """The plate's record, read by the action that ran on it."""

    device: str
    plate_was_at: str | None
    orientation: PlateOrientation | None


@dataclass
class Watch:
    runtime: SystemRuntime | None = None
    moves: list[ArmMove] = field(default_factory=list)
    at_devices: list[AtDevice] = field(default_factory=list)

    async def plate(self) -> LabwareSnapshot:
        assert self.runtime is not None
        [plate] = await self.runtime.labware.list_all()
        return plate


class WatchedArm(KitArm):
    """The sim arm, reading the plate's record before each pick and place."""

    def __init__(self, name: str, watch: Watch) -> None:
        super().__init__(name)
        self._watch = watch

    async def _note(self, kind: Literal["pick", "place"], request: PickAtCoordsRequest | PlaceAtCoordsRequest) -> None:
        coordinates = request.teachpoint.coordinates
        assert isinstance(coordinates, C)
        plate = await self._watch.plate()
        self._watch.moves.append(ArmMove(
            kind, request.teachpoint.position_id, _NAME_AT_X[coordinates.x], plate.current_location, plate.orientation,
        ))

    async def pick_at_coords(self, request: PickAtCoordsRequest) -> None:
        await self._note("pick", request)
        await super().pick_at_coords(request)

    async def place_at_coords(self, request: PlaceAtCoordsRequest) -> None:
        await self._note("place", request)
        await super().place_at_coords(request)


@dataclass
class TurnLab:
    stores: PackageSetupStoreFactory
    watch: Watch
    topology: Topology
    shakers: dict[str, Shaker]
    shaker_drivers: dict[str, KitShaker]
    arm_driver: WatchedArm
    plate: PlateTemplate

    def shakes(self, shaker: str) -> int:
        return len([c for c in self.shaker_drivers[shaker].log.commands if c.method == "shake"])


def turn_lab(*, without: Sequence[str] = (), turn_pad_allows_turned: bool = False) -> TurnLab:
    """The lab in the module docstring. `without` names teachpoints to leave untaught."""
    path = the_real_device_path()
    stores = package_stores()
    watch = Watch()
    arm_driver = WatchedArm("arm", watch)
    path.simulate_with("arm", arm_driver)
    shaker_drivers = {name: KitShaker(name) for name in SHAKERS}
    for name, driver in shaker_drivers.items():
        path.simulate_with(name, driver)
    arm = with_teachpoints(Transporter("arm"), write_teachpoints(stores, "arm", [
        Teachpoint(
            taught.name, C(taught.x, 200, 300, 0, 90, 180), orientation="right", gripper_at=taught.gripper_at,
            site=None if taught.site == taught.name else taught.site,
        )
        for taught in TEACHPOINTS if taught.name not in without
    ]))
    shakers = {name: Shaker(name) for name in SHAKERS}
    locations: dict[str, LocationValue] = {
        "start_pad": PlatePad("start_pad"),
        "turn_pad": PlatePad("turn_pad", supports_deadlock_resolution=False, allows_turned=turn_pad_allows_turned),
        "strict_pad": PlatePad("strict_pad", allows_turned=False),
        "open_pad": PlatePad("open_pad"),
        **shakers,
    }
    plate = PlateTemplate("plate", labware_type=PLATE_TYPE)
    return TurnLab(stores, watch, Topology(locations=locations, transporters=[arm]), shakers, shaker_drivers, arm_driver, plate)


def _shake_at(lab: TurnLab, shaker: str) -> MethodTemplate:
    async def shake(ctx: ActionContext) -> None:
        plate = await lab.watch.plate()
        lab.watch.at_devices.append(AtDevice(shaker, plate.current_location, plate.orientation))
        await ctx.device(IShaker).shake(duration=1, speed=100)

    shake.__name__ = f"shake_at_{shaker}"
    action = orca.action(device=lab.shakers[shaker], inputs=[lab.plate])(shake)

    async def visit(ctx: MethodContext) -> AsyncGenerator[ActionTemplate, None]:
        yield action

    visit.__name__ = f"visit_{shaker}"
    made = orca.method(visit)
    assert isinstance(made, MethodTemplate)
    return made


def journey(lab: TurnLab, start: StartArg, shakers: Sequence[str], end: str) -> WorkflowTemplate:
    """One plate from `start`, shaken on each of `shakers` in order, left on `end`."""
    visits = [_shake_at(lab, shaker) for shaker in shakers]

    @orca.thread(labware=lab.plate, start=start, end=(end, LEAVE_IN_PLACE))
    async def plate_journey(ctx: ThreadContext) -> AsyncGenerator[IMethodTemplate, None]:
        for visit in visits:
            yield visit

    @orca.workflow(name="journey")
    def workflow(wf: WorkflowContext) -> None:
        wf.start(plate_journey)

    return workflow


@dataclass
class TurnWorld:
    lab: TurnLab
    runtime: SystemRuntime
    workflow: WorkflowTemplate

    @property
    def moves(self) -> list[ArmMove]:
        return self.lab.watch.moves

    @property
    def at_devices(self) -> list[AtDevice]:
        return self.lab.watch.at_devices

    def threads(self, execution_id: str) -> list[ThreadSnapshot]:
        return self.runtime.list_threads(execution_id)

    async def plate(self) -> LabwareSnapshot:
        return await self.lab.watch.plate()


async def open_world(lab: TurnLab, workflow: WorkflowTemplate) -> TurnWorld:
    # A grip at ROW_A needs the plate's length; with none the route search leaves those teachpoints out.
    await lab.stores.grip_profiles().set(PLATE_TYPE, MoveParameterPatch(resource_length=120.0, grip_distance_from_top=7.2))
    build = await orca.build_system(
        name="plate orientation", workflow=workflow, topology=lab.topology, stores=lab.stores,
        event_bus=EventBus(), ops_history_store=memory_ops_store(),
    )
    runtime = await memory_runtime(build.system, event_bus=build.event_bus)
    await runtime.start()
    lab.watch.runtime = runtime
    return TurnWorld(lab, runtime, workflow)


async def close_world(world: TurnWorld) -> None:
    await world.runtime.shutdown(confirm=True)


async def start_run(world: TurnWorld, *, mode: WorkflowRunMode = WorkflowRunMode.SIM) -> str:
    return (await world.runtime.submit(world.workflow, mode=mode)).execution_id


async def a_thread_waits_for_its_plate(world: TurnWorld, execution_id: str) -> None:
    """A LIVE run's thread has stopped until a person places its plate."""
    await wait_until(
        lambda: any(t.status == "AWAITING_MANUAL_PLACE" for t in world.threads(execution_id)), timeout=60.0,
    )


async def the_end(world: TurnWorld, execution_id: str) -> list[str]:
    """Each thread's final status, once every thread has stopped."""
    def ended() -> bool:
        threads = world.threads(execution_id)
        return bool(threads) and all(t.status in FINAL for t in threads)

    try:
        await wait_until(ended, timeout=60.0)
    except TimeoutError:
        stuck = [(t.status, t.last_error, t.pause_message) for t in world.threads(execution_id)]
        raise TimeoutError(f"the run never ended: {stuck}") from None
    return [t.status for t in world.threads(execution_id)]


async def run_to_the_end(world: TurnWorld) -> None:
    assert await the_end(world, await start_run(world)) == ["COMPLETED"]


async def the_pause(world: TurnWorld, execution_id: str) -> ThreadSnapshot:
    def paused() -> list[ThreadSnapshot]:
        return [t for t in world.threads(execution_id) if t.status == "PAUSED"]

    try:
        await wait_until(lambda: bool(paused()), timeout=60.0)
    except TimeoutError:
        raise TimeoutError(f"nothing paused: {[t.status for t in world.threads(execution_id)]}") from None
    return paused()[0]
