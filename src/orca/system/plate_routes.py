"""The routes a plate can take, given which way round it is.

A route by position alone can end with the plate turned a way its destination does not allow. This search
walks position plus orientation, so a route it returns can be carried out, and a regrip is found as two ordinary
moves through a pad that has a second teachpoint.

It hands back position lists. Reservations, deadlock detection and parking never see a grip.
"""

import heapq
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Protocol

from cheshire_drivers.plate_side import PlateOrientation, PlateSide

from orca.resource_models.jaw_widths import EVERY_GRIP_HAS_A_WIDTH, JawWidths
from orca.resource_models.orientation_rules import landing


# A regrip costs more than any route without one, so the fewest regrips wins before the fewest moves.
_REGRIP_COST = 1000


@dataclass(frozen=True)
class ArmReach:
    """The two gripper sides one move goes through."""

    pick_through: PlateSide
    place_through: PlateSide


@dataclass(frozen=True)
class PutDown:
    """A move that sets down a plate already in the jaws, through one gripper side. It has no pick."""

    place_through: PlateSide


Reach = ArmReach | PutDown


@dataclass(frozen=True)
class PlateRoute:
    """Positions from where the plate rests to its target, and the gripper sides of each move between them."""

    positions: tuple[str, ...]
    moves: tuple[Reach, ...]


@dataclass(frozen=True)
class UnreachableDevice:
    """Plates sitting the reference way on ``sources`` have no route to ``target`` that sets them down a way it allows."""

    target: str
    sources: tuple[str, ...]


class IRouteMap(Protocol):
    """What the search needs to know about a lab. `SystemMap` answers it."""

    def positions(self) -> Iterable[str]:
        ...

    def moves_from(self, position_id: str) -> Iterable[tuple[str, str]]:
        """Each position one move away, with the name of the mover that makes the move."""
        ...

    def gripper_sides(self, mover_name: str, position_id: str) -> Sequence[PlateSide]:
        """The gripper sides the mover reaches the position through, first by name first."""
        ...

    def allows_turned(self, position_id: str) -> bool:
        """Whether a plate may sit at the position half a turn from its reference way."""
        ...

    def may_regrip_at(self, position_id: str) -> bool:
        """Whether a plate may be set down here only to be picked up through another teachpoint."""
        ...

    def device_of(self, position_id: str) -> str | None:
        """The device whose site this is, or None for a position that stands alone."""
        ...


class IPlateRoutes(Protocol):
    """What the move planner asks."""

    def routes(
        self, orientation: PlateOrientation, source: str, target: str, lands_turned: bool | None = None,
        *, widths: JawWidths, has_sides: bool = True,
    ) -> list[PlateRoute]:
        """The best routes for a plate resting at ``source`` sitting as ``orientation`` says, best first.

        Labware with no sides (``has_sides`` False, a tube) sets down through any side and never needs a regrip.

        A move through a teachpoint whose gripper_at is a row side counts only where ``widths`` says the labware
        has a jaw width for it.

        Fewest regrips, then fewest moves; among equals, the one that regrips closest to the target.
        ``lands_turned`` keeps only routes that set the plate down that way round at ``target``; None keeps both.
        """
        ...

    def routes_from_the_jaws(
        self, held_in: PlateOrientation, mover: str, gripper: str, picked_from: str | None, target: str,
        lands_turned: bool | None = None, *, widths: JawWidths, has_sides: bool = True,
    ) -> list[PlateRoute]:
        """The best routes for a plate ``mover`` holds as ``held_in`` says, best first.

        Each route starts at ``gripper`` and its first move is a ``PutDown``. ``picked_from`` is
        None when nothing says where the plate was picked; the plate then counts as from no device.
        """
        ...

    def positions_reached_from(self, source: str) -> set[str]:
        """Each position a plate resting at ``source`` could reach if which way round it is did not matter."""
        ...

    def positions_reached_from_the_jaws(self, mover: str, picked_from: str | None) -> set[str]:
        """Each position a plate ``mover`` holds could reach if which way round it is did not matter."""
        ...

    def reach_along(
        self, orientation: PlateOrientation, positions: Sequence[str], *, widths: JawWidths, has_sides: bool = True,
    ) -> ArmReach | None:
        """How the first move reaches when the plate can follow exactly ``positions`` with no regrip, else None.

        For a path chosen by position, such as one to a parking pad: it says whether the plate can be set down
        at each stop.
        """
        ...

    def unreachable_devices(self) -> list[UnreachableDevice]:
        """Each device that plates sitting the reference way on some other device cannot reach, for a warning at load."""
        ...


@dataclass(frozen=True)
class _SetDown:
    mover: str
    through: PlateSide


@dataclass(frozen=True)
class _State:
    """A plate at rest: where, which way round it sits, and what set it down. Nothing set it down at the start.

    ``inside`` is the device, other than the one the plate started on, whose sites the route has entered. A site
    is never a stop between two other devices, so from there the route stays on that device.
    """

    position: str
    orientation: PlateOrientation
    set_down: _SetDown | None
    inside: str | None = None


@dataclass(frozen=True)
class _Goal:
    """Where a route must set the plate down, and which way round; ``lands_turned`` None takes either."""

    position: str
    lands_turned: bool | None = None

    def met_by(self, state: _State) -> bool:
        if state.position != self.position or state.set_down is None:
            return False
        return self.lands_turned is None or state.orientation.turned is self.lands_turned


@dataclass(frozen=True)
class _Step:
    start: _State
    reach: Reach
    regrip: bool


class _Lab:
    """One search's view of the map. Each position is asked about once, however many states stand on it."""

    def __init__(self, route_map: IRouteMap, start: str | None, widths: JawWidths, has_sides: bool = True) -> None:
        self._map = route_map
        self._widths = widths
        self.has_sides = has_sides
        self._home = None if start is None else route_map.device_of(start)
        self._moves: dict[str, list[tuple[str, str]]] = {}
        self._allows_turned: dict[str, bool] = {}
        self._grips: dict[tuple[str, str], Sequence[PlateSide]] = {}
        self._devices: dict[str, str | None] = {}
        self._regrips: dict[str, bool] = {}

    def moves_from(self, position: str) -> list[tuple[str, str]]:
        if position not in self._moves:
            self._moves[position] = list(self._map.moves_from(position))
        return self._moves[position]

    def landing(self, held_in: PlateOrientation, gripper_at: PlateSide, position: str) -> PlateOrientation | None:
        """How a held plate sits at ``position`` once placed through ``gripper_at``, or None when it cannot be set
        down that way or the position does not allow it."""
        if position not in self._allows_turned:
            self._allows_turned[position] = self._map.allows_turned(position)
        return landing(held_in, gripper_at, self._allows_turned[position], self.has_sides)

    def grips(self, mover: str, position: str) -> Sequence[PlateSide]:
        key = (mover, position)
        if key not in self._grips:
            self._grips[key] = [
                side for side in self._map.gripper_sides(mover, position) if self._widths.can_grip(mover, position, side)
            ]
        return self._grips[key]

    def may_regrip_at(self, position: str) -> bool:
        if position not in self._regrips:
            self._regrips[position] = self._map.may_regrip_at(position)
        return self._regrips[position]

    def entered(self, inside: str | None, onward: str) -> tuple[bool, str | None]:
        """Whether a route may go on to ``onward``, and the device it is then inside."""
        if onward not in self._devices:
            self._devices[onward] = self._map.device_of(onward)
        device = self._devices[onward]
        if inside is not None:
            return device == inside, inside
        if device is None or device == self._home:
            return True, None
        return True, device


_Seeds = Mapping[_State, tuple[int, list[_Step]]]


def no_regrip_pad_on_the_way(
    labware: str, where: str, orientation: PlateOrientation, targets: Sequence[tuple[str, bool]],
    lands_turned: bool | None = None,
) -> str:
    """Why a plate that has a route by position has none that sets it down a way round its target allows, or the way asked."""
    wanted = "; ".join(
        f"{name} takes a plate {'either way round' if allows_turned else 'the reference way only'}"
        for name, allows_turned in targets
    )
    if lands_turned is not None:
        wanted += f"; it was asked to land {'turned' if lands_turned else 'the reference way'}"
    return (
        f"{labware} {where} is {orientation.described()}. {wanted}, and no regrip pad on a route there lets an arm "
        f"set it down that way. Turn the plate, or move it to a regrip pad, then state where it is and retry."
    )


class PlateRoutes:
    def __init__(self, route_map: IRouteMap) -> None:
        self._map = route_map

    def routes(
        self, orientation: PlateOrientation, source: str, target: str, lands_turned: bool | None = None,
        *, widths: JawWidths, has_sides: bool = True,
    ) -> list[PlateRoute]:
        lab = _Lab(self._map, source, widths, has_sides)
        goal = _Goal(target, lands_turned)
        return self._best(*self._search(lab, {_State(source, orientation, None): (0, [])}, goal), goal)

    def routes_from_the_jaws(
        self, held_in: PlateOrientation, mover: str, gripper: str, picked_from: str | None, target: str,
        lands_turned: bool | None = None, *, widths: JawWidths, has_sides: bool = True,
    ) -> list[PlateRoute]:
        lab = _Lab(self._map, picked_from, widths, has_sides)
        seeds = self._put_downs(lab, held_in, mover, gripper)
        goal = _Goal(target, lands_turned)
        return self._best(*self._search(lab, seeds, goal), goal)

    def _put_downs(self, lab: _Lab, held_in: PlateOrientation, mover: str, gripper: str) -> _Seeds:
        """Each way ``mover`` can set the plate down, at any position it carries to.

        The put-down is recorded as what set the plate down, so picking it up again through another side is a regrip.
        """
        in_the_jaws = _State(gripper, held_in, None)
        seeds: dict[_State, tuple[int, list[_Step]]] = {}
        for position in self._served_by(lab, mover):
            _may_enter, inside = lab.entered(None, position)
            for side in lab.grips(mover, position):
                landing = lab.landing(held_in, side, position)
                if landing is not None:
                    state = _State(position, landing, _SetDown(mover, side), inside)
                    seeds.setdefault(state, (1, []))[1].append(_Step(in_the_jaws, PutDown(side), False))
        return seeds

    @classmethod
    def _best(
        cls, cost: dict[_State, int], steps_into: dict[_State, list[_Step]], goal: _Goal,
    ) -> list[PlateRoute]:
        arrivals = [state for state in cost if goal.met_by(state)]
        if not arrivals:
            return []
        best = min(cost[state] for state in arrivals)
        found: dict[tuple[str, ...], tuple[int, PlateRoute]] = {}
        for arrival in arrivals:
            if cost[arrival] != best:
                continue
            for steps in cls._ways_to(arrival, steps_into):
                positions = (*(step.start.position for step in steps), arrival.position)
                last_regrip = max((index for index, step in enumerate(steps) if step.regrip), default=-1)
                known = found.get(positions)
                if known is None or last_regrip > known[0]:
                    found[positions] = (last_regrip, PlateRoute(positions, tuple(step.reach for step in steps)))
        return [route for _last_regrip, route in sorted(found.values(), key=lambda entry: -entry[0])]

    def reach_along(
        self, orientation: PlateOrientation, positions: Sequence[str], *, widths: JawWidths, has_sides: bool = True,
    ) -> ArmReach | None:
        lab = _Lab(self._map, positions[0], widths, has_sides)
        first_move_by_state: dict[_State, ArmReach | None] = {_State(positions[0], orientation, None): None}
        for onward in positions[1:]:
            arrived: dict[_State, ArmReach | None] = {}
            for state, first_move in first_move_by_state.items():
                for landed, reach, regrip in self._steps_from(lab, state):
                    if landed.position == onward and not regrip:
                        arrived.setdefault(landed, first_move or reach)
            first_move_by_state = arrived
        return next(iter(first_move_by_state.values()), None)

    def unreachable_devices(self) -> list[UnreachableDevice]:
        cut_off: dict[str, set[str]] = {}
        for alike in self._sources_that_route_alike():
            source = alike[0]
            by_position = self.positions_reached_from(source)
            lab = _Lab(self._map, source, EVERY_GRIP_HAS_A_WIDTH)
            by_orientation = {state.position for state in self._search(lab, {_State(source, PlateOrientation(), None): (0, [])})[0]}
            homes = {self._map.device_of(position) or position for position in alike}
            for target in by_position - by_orientation:
                away = self._map.device_of(target) or target
                cut_off.setdefault(away, set()).update(homes - {away})
        return [
            UnreachableDevice(target, tuple(sorted(sources)))
            for target, sources in sorted(cut_off.items()) if sources
        ]

    def _sources_that_route_alike(self) -> list[list[str]]:
        """Positions a plate can sit on, grouped so one search answers for a whole group.

        Two positions route alike when the same movers reach them through the same grips, they belong to the same
        device and each mover can go on to the same positions from either. A lab has few such groups however many
        positions it has, which keeps the check at load short.
        """
        groups: dict[tuple[str | None, frozenset[tuple[str, tuple[PlateSide, ...], frozenset[str]]]], list[str]] = {}
        for position in self._map.positions():
            onward_by_mover: dict[str, set[str]] = {}
            for onward, mover in self._map.moves_from(position):
                onward_by_mover.setdefault(mover, set()).add(onward)
            reached_by = frozenset(
                (mover, tuple(self._map.gripper_sides(mover, position)), frozenset(onward | {position}))
                for mover, onward in onward_by_mover.items()
            )
            groups.setdefault((self._map.device_of(position), reached_by), []).append(position)
        return list(groups.values())

    def positions_reached_from(self, source: str) -> set[str]:
        return self._reached(_Lab(self._map, source, EVERY_GRIP_HAS_A_WIDTH), [(source, None)])

    def positions_reached_from_the_jaws(self, mover: str, picked_from: str | None) -> set[str]:
        lab = _Lab(self._map, picked_from, EVERY_GRIP_HAS_A_WIDTH)
        return self._reached(lab, [(position, lab.entered(None, position)[1]) for position in self._served_by(lab, mover)])

    def _served_by(self, lab: _Lab, mover: str) -> list[str]:
        return [
            position for position in self._map.positions()
            if any(by == mover for _onward, by in lab.moves_from(position))
        ]

    @staticmethod
    def _reached(lab: _Lab, starts: Sequence[tuple[str, str | None]]) -> set[str]:
        """Each position reached from ``starts``, each a position and the device the route is then inside."""
        seen: set[tuple[str, str | None]] = set(starts)
        frontier: list[tuple[str, str | None]] = list(starts)
        while frontier:
            position, inside = frontier.pop()
            for onward, _mover in lab.moves_from(position):
                may_enter, then_inside = lab.entered(inside, onward)
                if may_enter and (onward, then_inside) not in seen:
                    seen.add((onward, then_inside))
                    frontier.append((onward, then_inside))
        return {position for position, _inside in seen}

    def _search(
        self, lab: _Lab, seeds: _Seeds, stop_at: _Goal | None = None,
    ) -> tuple[dict[_State, int], dict[_State, list[_Step]]]:
        """The cheapest cost to each state reachable from ``seeds``, and each cheapest last step into it.

        Each seed is a state with its cost and the steps into it. With ``stop_at``, the search ends once nothing left
        can meet that goal as cheaply.
        """
        cost: dict[_State, int] = {state: reached_at for state, (reached_at, _steps) in seeds.items()}
        steps_into: dict[_State, list[_Step]] = {state: steps for state, (_cost, steps) in seeds.items()}
        for _reached_at, steps in seeds.values():
            for step in steps:
                steps_into.setdefault(step.start, [])
        queue: list[tuple[int, int, _State]] = [(reached_at, order, state) for order, (state, reached_at) in enumerate(cost.items())]
        heapq.heapify(queue)
        pushed = len(queue)
        cheapest_arrival = min(
            (reached_at for state, reached_at in cost.items() if stop_at is not None and stop_at.met_by(state)),
            default=None,
        )
        while queue:
            reached_at, _order, state = heapq.heappop(queue)
            # A step from here costs at least one more, so it cannot match an arrival already this cheap.
            if cheapest_arrival is not None and reached_at >= cheapest_arrival:
                break
            if reached_at > cost[state]:
                continue
            for onward, reach, regrip in self._steps_from(lab, state):
                step = _Step(state, reach, regrip)
                total = reached_at + 1 + (_REGRIP_COST if step.regrip else 0)
                if stop_at is not None and stop_at.met_by(onward) and (cheapest_arrival is None or total < cheapest_arrival):
                    cheapest_arrival = total
                known = cost.get(onward)
                if known is None or total < known:
                    cost[onward] = total
                    steps_into[onward] = [step]
                    pushed += 1
                    heapq.heappush(queue, (total, pushed, onward))
                elif total == known:
                    steps_into[onward].append(step)
        return cost, steps_into

    def _steps_from(self, lab: _Lab, state: _State) -> Iterable[tuple[_State, ArmReach, bool]]:
        for onward, mover in lab.moves_from(state.position):
            may_enter, inside = lab.entered(state.inside, onward)
            if not may_enter:
                continue
            for pick_through in lab.grips(mover, state.position):
                regrip = lab.has_sides and self._is_a_regrip(state, mover, pick_through)
                if regrip and not lab.may_regrip_at(state.position):
                    continue
                held_in = state.orientation.picked_through(pick_through)
                for place_through in lab.grips(mover, onward):
                    landing = lab.landing(held_in, place_through, onward)
                    if landing is not None:
                        yield (
                            _State(onward, landing, _SetDown(mover, place_through), inside),
                            ArmReach(pick_through, place_through), regrip,
                        )

    @staticmethod
    def _is_a_regrip(state: _State, mover: str, pick_through: PlateSide) -> bool:
        """The mover that set the plate down picks it up through a different gripper side."""
        set_down = state.set_down
        return set_down is not None and set_down.mover == mover and set_down.through is not pick_through

    @classmethod
    def _ways_to(cls, arrival: _State, steps_into: dict[_State, list[_Step]]) -> list[list[_Step]]:
        """Every cheapest sequence of steps that ends at ``arrival``, first step first."""
        last_steps = steps_into[arrival]
        if not last_steps:
            return [[]]
        return [
            [*earlier, step]
            for step in last_steps
            for earlier in cls._ways_to(step.start, steps_into)
        ]
