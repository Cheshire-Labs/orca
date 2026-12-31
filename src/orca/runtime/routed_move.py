"""An operator's move of one labware to one position, along the route graph a workflow uses."""

import time
import uuid
from collections.abc import AsyncIterator, Callable, Iterator, Sequence
from contextlib import asynccontextmanager, contextmanager
from dataclasses import dataclass

from cheshire_drivers.liquid_handler_models import InterruptedMove
from cheshire_drivers.plate_side import PlateOrientation
from pydantic import JsonValue

from orca.events.emitter import IEventEmitter
from orca.events.execution_context import OperatorMoveContext
from orca.events.runtime_event import RuntimeEvent
from orca.device_commands.exceptions import DeviceLockedError
from orca.modes.sim_pacing import SimPacer, current_sim_pacer
from orca.operator_error import ErrorCode, FaultError, RefusedError
from orca.resource_models.deck_access import device_behind
from orca.resource_models.external_control import device_under_external_control
from orca.resource_models.device_error import DeviceUnderExternalControlError, SlotOccupiedError
from orca.resource_models.jaw_widths import JawWidths, jaw_widths_of
from orca.resource_models.labware import LabwareInstance
from orca.resource_models.location import Location
from orca.resource_models.labware_placement import NoSidesError
from orca.resource_models.orientation_rules import refuse_unless_allowed
from orca.resource_models.tracked_lock import TrackedLock
from orca.resource_models.tube_on_a_deck import refuse_a_tube_at_a_deck_site
from orca.resource_models.transporter_base import TransporterBase
from orca.state.ops_store import SYSTEM_ID
from orca.system.plate_routes import ArmReach, IPlateRoutes, PlateRoute, Reach, no_regrip_pad_on_the_way
from orca.system.reservation_manager.errors import NoRouteError
from orca.system.reservation_manager.location_reservation import LocationReservation, ReservationPriority
from orca.system.system_interface import ISystem
from orca.workflow_models.actions.move_action import IMoveStatusPublisher, MoveAction, MoveOwner
from orca.workflow_models.status_enums import ActionStatus


@dataclass(frozen=True)
class Hop:
    """One edge of the route: the mover on that edge carries the labware from ``source`` to ``target``, through the
    gripper sides in ``reach``."""

    source: Location
    target: Location
    mover: TransporterBase
    reach: Reach


@dataclass(frozen=True)
class RoutedMoveResult:
    path: tuple[str, ...]
    movers: tuple[str, ...]


class PositionHeldError(RefusedError, RuntimeError):
    """A position on the route cannot be claimed: someone else holds it, or a position it shares a carriage with."""

    code = ErrorCode.LOCATION_RESERVED

    def extras(self) -> dict[str, JsonValue]:
        return {"position_id": self.position_id}

    def __init__(self, position_id: str) -> None:
        super().__init__(
            f"{position_id} is on the route and cannot be claimed for this move: someone else holds it, "
            f"or a position it shares a carriage with. Nothing moved."
        )
        self.position_id = position_id


class RoutedMoveStoppedError(FaultError, RuntimeError):
    """A hop failed. ``stopped_at`` is where the record has the labware now, which may be a gripper."""

    code = ErrorCode.MOVE_STOPPED

    def extras(self) -> dict[str, JsonValue]:
        return {"interrupted_move": self.interrupted.model_dump(mode="json"), "stopped_at": self.stopped_at}

    def __init__(self, interrupted: InterruptedMove, stopped_at: str | None) -> None:
        where = f"The record has it at {stopped_at}" if stopped_at is not None else "The record has it nowhere"
        super().__init__(
            f"The move of {interrupted.labware} stopped on the hop from {interrupted.from_site} to "
            f"{interrupted.to_site}: {interrupted.error}. {where}. Look before moving it again."
        )
        self.interrupted = interrupted
        self.stopped_at = stopped_at


def _refuse_if_busy(name: str, lock: TrackedLock) -> None:
    """A routed move never queues behind the engine: a device can be busy for hours."""
    if lock.locked():
        raise DeviceLockedError(f"{name}: {lock.wait_subject}. Send the move again once that finishes.")


async def _refuse_a_hop_an_arm_cannot_hold(labware: LabwareInstance, hops: Sequence[Hop]) -> None:
    """Checked for every hop before the first, so the labware is never left on the way at a handoff."""
    for hop in hops:
        if isinstance(hop.reach, ArmReach):
            await hop.mover.refuse_unless_it_can_hold(labware, hop.source.position_id, hop.reach.pick_through)
        await hop.mover.refuse_unless_it_can_hold(labware, hop.target.position_id, hop.reach.place_through)


def _passes_through_other_labware(hops: Sequence[Hop], labware: LabwareInstance) -> bool:
    return any(hop.target.labware not in (None, labware) for hop in hops[:-1])


class _OperatorMoveStatusPublisher(IMoveStatusPublisher):
    """Publishes a hop as an OPERATOR_MOVE event, outside any run."""

    def __init__(self, events: IEventEmitter, move_id: str, labware: LabwareInstance, hop: Hop) -> None:
        self._events = events
        self._move_id = move_id
        self._labware = labware
        self._hop = hop

    def publish(self, action_id: str, status: ActionStatus) -> None:
        self._events.emit(RuntimeEvent(
            event_name=f"OPERATOR_MOVE.{action_id}.{status.name}",
            execution_id=SYSTEM_ID,
            timestamp=time.time(),
            entity_type="OPERATOR_MOVE",
            entity_id=action_id,
            status=status.name,
            context=OperatorMoveContext(
                move_id=self._move_id, action_id=action_id, action_status=status.name,
                labware_id=self._labware.id, labware_name=self._labware.name,
                source=self._hop.source.position_id, target=self._hop.target.position_id,
                mover=self._hop.mover.name,
            ),
        ))


class RoutedMove:
    """Moves labware to a position along the best route for its orientation, each hop by that edge's mover.

    The route is the one a workflow move would take: a plate that must be turned for its target is
    regripped on a pad on the way.

    Every mover on the route is held under external control for the whole move,
    so no thread starts a move with one. Every position on the route is claimed
    in one attempt; a position someone else holds refuses the move instead of
    waiting, so an operator's move never waits on a workflow and cannot deadlock
    with one.
    """

    def __init__(
        self, system: ISystem, events: IEventEmitter, sim_pacer: Callable[[], SimPacer], routes: IPlateRoutes,
    ) -> None:
        self._system = system
        self._routes = routes
        self._events = events
        self._sim_pacer = sim_pacer
        self._running: set[str] = set()

    def is_running(self, holder_id: str) -> bool:
        """Whether ``holder_id`` is the reservation holder of a routed move under way."""
        return holder_id in self._running

    async def move(self, labware: LabwareInstance, target: Location, turned: bool | None = None) -> RoutedMoveResult:
        """Carry ``labware`` to ``target``. ``turned`` says which way round it must land; None takes either."""
        start, holding = self._start_of(labware)
        hops = self._route(labware, start, target, holding, turned, await jaw_widths_of(labware, self._system.movers))
        await _refuse_a_hop_an_arm_cannot_hold(labware, hops)
        movers = list({id(hop.mover): hop.mover for hop in hops}.values())
        owner = MoveOwner(
            holder_id=f"operator-move-{uuid.uuid4()}", execution_id=None,
            held_movers=frozenset(mover.name for mover in movers),
        )
        # A plate already in the jaws has left its start, so there is nothing there to hold.
        positions = [hop.target for hop in hops] if holding is not None else [start, *(hop.target for hop in hops)]
        # The put-down from the jaws reaches only its target: the plate already left the site it was picked from.
        sites = [hops[0].target] if holding is not None else [hops[0].source, hops[0].target]
        sites += [site for hop in hops[1:] for site in (hop.source, hop.target)]
        self._running.add(owner.holder_id)
        try:
            async with self._movers_held(movers, sites), self._positions_claimed(owner, labware, positions) as claims:
                with self._paced():
                    for hop in hops:
                        await self._run(owner, labware, hop, claims[hop.target.position_id])
        finally:
            self._running.discard(owner.holder_id)
        return RoutedMoveResult(
            path=(start.position_id, *(hop.target.position_id for hop in hops)),
            movers=tuple(hop.mover.name for hop in hops),
        )

    def _start_of(self, labware: LabwareInstance) -> tuple[Location, TransporterBase | None]:
        """Where the route starts, which is a gripper for labware in the jaws, and the mover holding it, if one is."""
        at = self._system.labware_location_service.present_location(labware)
        if at is None:
            raise NoRouteError(f"The record has {labware.name} nowhere, so no route starts from it. Say where it is first.")
        return at, next((m for m in self._system.movers if m.gripper_location is at), None)

    def _route(
        self, labware: LabwareInstance, start: Location, target: Location, holding: TransporterBase | None,
        turned: bool | None, widths: JawWidths,
    ) -> list[Hop]:
        """The best route to ``target`` for the plate's orientation. A plate in the jaws is put down first."""
        refuse_a_tube_at_a_deck_site(labware, target)
        orientation = self._system.labware_location_service.orientation_of(labware)
        if turned and not labware.has_sides:
            raise NoSidesError(labware.name)
        if turned:
            refuse_unless_allowed(labware, target, PlateOrientation.at_a_site(turned=True))
        if holding is None:
            if start is target and turned in (None, orientation.turned):
                raise NoRouteError(f"{labware.name} is already at {target.position_id}.")
            found = self._routes.routes(
                orientation, start.position_id, target.position_id, turned, widths=widths, has_sides=labware.has_sides,
            )
        else:
            found = self._routes.routes_from_the_jaws(
                orientation, holding.name, start.position_id, holding.picked_from_position_id, target.position_id,
                turned, widths=widths, has_sides=labware.has_sides,
            )
        if not found:
            raise self._no_route(labware, start, target, holding, turned)
        # Every route found is equally good, so one that passes through no other labware goes first.
        routes = [self._hops(route, holding) for route in found]
        return min(routes, key=lambda hops: _passes_through_other_labware(hops, labware))

    def _no_route(
        self, labware: LabwareInstance, start: Location, target: Location, holding: TransporterBase | None,
        turned: bool | None,
    ) -> NoRouteError:
        """Says whether a route exists by position, so the operator knows when the plate's orientation is the reason."""
        where = "on " + start.position_id if holding is None else f"in the {holding.name} jaws"
        if self._a_route_by_position(start, target, holding):
            orientation = self._system.labware_location_service.orientation_of(labware)
            return NoRouteError(no_regrip_pad_on_the_way(
                labware.name, where, orientation, [(target.position_id, target.allows_turned)], turned,
            ))
        origin = start.position_id if holding is None else f"the {holding.name} jaws"
        return NoRouteError(
            f"No route takes {labware.name} from {origin} to {target.position_id}. "
            f"A route passes through a device's site only when it starts or ends on that device."
        )

    def _a_route_by_position(self, start: Location, target: Location, holding: TransporterBase | None) -> bool:
        if holding is None:
            reached = self._routes.positions_reached_from(start.position_id)
        else:
            reached = self._routes.positions_reached_from_the_jaws(holding.name, holding.picked_from_position_id)
        return target.position_id in reached

    def _hops(self, route: PlateRoute, holding: TransporterBase | None) -> list[Hop]:
        """A plate in the jaws goes down by its holder first."""
        system_map = self._system.system_map
        if holding is not None:
            put_down = Hop(holding.gripper_location, system_map.get_location(route.positions[1]), holding, route.moves[0])
            return [put_down, *self._hops_along(route.positions[1:], route.moves[1:])]
        return self._hops_along(route.positions, route.moves)

    def _hops_along(self, positions: Sequence[str], reaches: Sequence[Reach]) -> list[Hop]:
        system_map = self._system.system_map
        return [
            Hop(system_map.get_location(a), system_map.get_location(b), system_map.get_transporter_between(a, b), reach)
            for (a, b), reach in zip(zip(positions, positions[1:]), reaches)
        ]

    @asynccontextmanager
    async def _movers_held(self, movers: Sequence[TransporterBase], sites: Sequence[Location]) -> AsyncIterator[None]:
        for mover in movers:
            if mover.under_external_control:
                raise DeviceUnderExternalControlError(mover.name)
        for site in sites:
            held = device_under_external_control(site)
            if held is not None:
                raise DeviceUnderExternalControlError(held.name)
        for mover in movers:
            mover.take_external_control()
        try:
            # Checked once every mover is held, so no thread can start a move with one in between.
            for mover in movers:
                _refuse_if_busy(mover.name, mover.lock)
            for site in sites:
                device = device_behind(site)
                if device is not None:
                    _refuse_if_busy(device.name, device.lock)
            yield
        finally:
            for mover in movers:
                mover.release_external_control()

    @asynccontextmanager
    async def _positions_claimed(
        self, owner: MoveOwner, labware: LabwareInstance, positions: Sequence[Location],
    ) -> AsyncIterator[dict[str, LocationReservation]]:
        claims: dict[str, LocationReservation] = {}
        try:
            for location in positions:
                occupant = location.labware
                if occupant is not None and occupant is not labware:
                    target = positions[-1]
                    raise SlotOccupiedError(
                        location.position_id, occupant.name, occupant.template_name,
                        on_the_way_to=None if location is target else target.position_id,
                    )
                claim = await self._system.position_claims.try_acquire_placement_reservation(
                    owner.holder_id, labware, location, priority=ReservationPriority.ORDINARY,
                )
                if claim is None:
                    raise PositionHeldError(location.position_id)
                claims[location.position_id] = claim
            yield claims
        finally:
            for claim in claims.values():
                claim.release_reservation()

    async def _run(self, owner: MoveOwner, labware: LabwareInstance, hop: Hop, claim: LocationReservation) -> None:
        action = MoveAction(labware, hop.source, hop.target, hop.mover, reach=hop.reach)
        action.set_reservation(claim)
        action.set_release_reservation_on_place(False)
        executable = action.executable(
            _OperatorMoveStatusPublisher(self._events, owner.holder_id, labware, hop), owner,
            self._system.labware_location_service, self._system.command_pipeline, self._system.position_claims,
        )
        try:
            await executable.execute()
        except Exception as exc:
            at = self._system.labware_location_service.present_location(labware)
            raise RoutedMoveStoppedError(
                InterruptedMove(
                    labware=labware.name, from_site=hop.source.position_id, to_site=hop.target.position_id,
                    error=str(exc),
                ),
                at.position_id if at is not None else None,
            ) from exc

    @contextmanager
    def _paced(self) -> Iterator[None]:
        """A simulated hop waits at the active run's speed-up, else this server's default, as an operator command does."""
        if current_sim_pacer.get() is not None:
            yield
            return
        token = current_sim_pacer.set(self._sim_pacer())
        try:
            yield
        finally:
            current_sim_pacer.reset(token)
