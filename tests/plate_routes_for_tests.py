"""Stand-ins for the plate orientation route search, for tests whose map is a mock or whose paths are written by hand."""

from collections.abc import Iterable, Sequence
from typing import Protocol

from cheshire_drivers.plate_side import PlateOrientation, PlateSide

from orca.resource_models.jaw_widths import JawWidths
from orca.system.plate_routes import ArmReach, PlateRoute, PutDown, UnreachableDevice

THROUGH_COLUMN_1 = ArmReach(PlateSide.COLUMN_1, PlateSide.COLUMN_1)


def through_column_1(paths: Iterable[Sequence[str]]) -> dict[tuple[str, ...], ArmReach]:
    """Each path with its first move through COLUMN_1 at both ends, as a lab taught from one side has it."""
    return {tuple(path): THROUGH_COLUMN_1 for path in paths}


class _PathsByPosition(Protocol):
    def get_all_shortest_any_paths(self, source: str, target: str) -> list[list[str]]: ...


class RoutesByPosition:
    """Every path the map gives by position can be followed, through COLUMN_1."""

    def __init__(self, system_map: _PathsByPosition) -> None:
        self._map = system_map

    def routes(
        self, orientation: PlateOrientation, source: str, target: str, lands_turned: bool | None = None,
        *, widths: JawWidths, has_sides: bool = True,
    ) -> list[PlateRoute]:
        return [
            PlateRoute(tuple(path), (THROUGH_COLUMN_1,) * (len(path) - 1))
            for path in self._map.get_all_shortest_any_paths(source, target)
        ]

    def routes_from_the_jaws(
        self, held_in: PlateOrientation, mover: str, gripper: str, picked_from: str | None, target: str,
        lands_turned: bool | None = None, *, widths: JawWidths, has_sides: bool = True,
    ) -> list[PlateRoute]:
        return [PlateRoute((gripper, target), (PutDown(PlateSide.COLUMN_1),))]

    def positions_reached_from(self, source: str) -> set[str]:
        raise AssertionError("every route is found, so nothing asks what is reached by position")

    def positions_reached_from_the_jaws(self, mover: str, picked_from: str | None) -> set[str]:
        raise AssertionError("every route is found, so nothing asks what is reached by position")

    def reach_along(
        self, orientation: PlateOrientation, positions: Sequence[str], *, widths: JawWidths, has_sides: bool = True,
    ) -> ArmReach | None:
        return THROUGH_COLUMN_1

    def unreachable_devices(self) -> list[UnreachableDevice]:
        return []
