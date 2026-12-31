from abc import ABC, abstractmethod
from dataclasses import dataclass

from cheshire_drivers.plate_side import PlateSide
from cheshire_drivers.teachpoints import Teachpoint

from orca.resource_models.labware import LabwareInstance
from orca.resource_models.store_interfaces import ITeachpointStore


@dataclass(frozen=True)
class ReachPath:
    """The waypoints an arm goes through for one pick or one place: `way_in` outermost first, `way_out` innermost first."""

    way_in: tuple[Teachpoint, ...]
    way_out: tuple[Teachpoint, ...]


NO_WAYPOINTS = ReachPath((), ())


@dataclass(frozen=True)
class ReachAsked:
    """One end of a move: the position, and the gripper side the arm reaches it through. None is the arm's first side there."""

    position_id: str
    through: PlateSide | None


@dataclass(frozen=True)
class PathsAsked:
    """What an arm asks its path source: the labware it carries, and the teachpoint at each end it will reach."""

    labware: LabwareInstance | None
    pick: Teachpoint | None
    place: Teachpoint | None


@dataclass(frozen=True)
class MovePaths:
    """The path for each end that was asked for. An end that was not asked for is None."""

    pick: ReachPath | None
    place: ReachPath | None


class IArmPaths(ABC):
    """Where one arm's waypoints come from. It returns waypoints and sends the arm nothing."""

    @abstractmethod
    async def paths(self, asked: PathsAsked) -> MovePaths:
        """The way in and the way out for each end asked for."""
        raise NotImplementedError


class StoredArmPaths(IArmPaths):
    """Each end goes in through the gateways saved on its teachpoint, and comes out the same way."""

    def __init__(self, teachpoints: ITeachpointStore, arm: str) -> None:
        self._teachpoints = teachpoints
        self._arm = arm

    async def paths(self, asked: PathsAsked) -> MovePaths:
        return MovePaths(
            pick=None if asked.pick is None else await self._through_its_gateways(asked.pick),
            place=None if asked.place is None else await self._through_its_gateways(asked.place),
        )

    async def _through_its_gateways(self, teachpoint: Teachpoint) -> ReachPath:
        gateways = await self._gateways_outermost_first(teachpoint)
        return ReachPath(way_in=gateways, way_out=tuple(reversed(gateways)))

    async def _gateways_outermost_first(self, teachpoint: Teachpoint) -> tuple[Teachpoint, ...]:
        path: list[Teachpoint] = []
        visited: set[str] = set()
        current = teachpoint.gateway
        while current:
            if current in visited:
                raise ValueError(f"{self._arm}: circular gateway reference detected at {current!r}")
            visited.add(current)
            gateway = await self._teachpoints.resolve(current)
            if gateway is None:
                raise ValueError(f"{self._arm}: gateway teachpoint {current!r} is not registered")
            path.append(gateway)
            current = gateway.gateway
        return tuple(reversed(path))
