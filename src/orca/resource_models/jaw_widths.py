"""Where one labware has no jaw width for a grip by a row side."""

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Protocol

from cheshire_drivers.plate_side import PlateSide

from orca.resource_models.labware import LabwareInstance


@dataclass(frozen=True)
class JawWidths:
    """The (mover, position) pairs where a grip by ROW_A or ROW_LAST would hold this labware with no
    `resource_length`. A grip by a column side always has a width."""

    without_a_length: frozenset[tuple[str, str]]

    def can_grip(self, mover: str, position: str, gripper_at: PlateSide) -> bool:
        return not gripper_at.is_a_row_side or (mover, position) not in self.without_a_length


EVERY_GRIP_HAS_A_WIDTH = JawWidths(frozenset())
"""For a question about positions alone, such as the load warning, which no one labware's widths answer."""


class IKnowsItsRowSideGrips(Protocol):
    @property
    def name(self) -> str: ...

    async def sites_without_a_row_side_jaw_width(self, labware: LabwareInstance) -> frozenset[str]:
        """The positions this mover grips through a row side where ``labware`` resolves no `resource_length`."""
        ...


async def jaw_widths_of(labware: LabwareInstance, movers: Iterable[IKnowsItsRowSideGrips]) -> JawWidths:
    without: set[tuple[str, str]] = set()
    for mover in movers:
        without.update((mover.name, site) for site in await mover.sites_without_a_row_side_jaw_width(labware))
    return JawWidths(frozenset(without))
