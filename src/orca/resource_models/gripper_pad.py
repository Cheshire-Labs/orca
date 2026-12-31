from typing import List, Optional

from orca.resource_models.labware import LabwareInstance
from orca.resource_models.labware_placeable_interface import ILabwarePlaceable, IPlateMover
from orca.resource_models.labware_directory import LabwarePlacements
from orca.resource_models.position_occupancy import PositionOccupancy


class GripperPad(ILabwarePlaceable):
    """The labware a gripper is holding (a transporter's or a device's own).

    This is where "the jaws are full" is recorded. A carried plate is present
    at the gripper's position like any other, so a pick, an operator assertion
    and a boot rehydrate all land in one place and cannot drift apart.
    """

    def __init__(self, name: str) -> None:
        self._name = name
        self._occupancy = PositionOccupancy(name)

    @property
    def name(self) -> str:
        return self._name

    def bind_placements(self, placements: LabwarePlacements) -> None:
        self._occupancy.bind_placements(placements)

    @property
    def labware(self) -> Optional[LabwareInstance]:
        return self._occupancy.labware

    @property
    def loaded_labware(self) -> List[LabwareInstance]:
        return self._occupancy.loaded_labware

    @property
    def supports_deadlock_resolution(self) -> bool:
        return False

    @property
    def is_a_gripper(self) -> bool:
        return True

    def initialize_labware(self, labware: LabwareInstance) -> None:
        # Closing jaws that already hold something is a collision, so the
        # ledger's refusal is the right answer here rather than an overwrite.
        self._occupancy.arrive(labware)

    async def prepare_for_pick(self, labware: LabwareInstance | None, mover: IPlateMover) -> None:
        pass

    async def prepare_for_place(self, labware: LabwareInstance | None, mover: IPlateMover) -> None:
        pass

    async def notify_picked(self, labware: LabwareInstance | None, mover: IPlateMover) -> None:
        if labware is not None:
            self._occupancy.leave(labware)

    async def notify_placed(self, labware: LabwareInstance | None, mover: IPlateMover) -> None:
        if labware is not None:
            self._occupancy.arrive(labware)

    async def dispose_labware(self, labware: LabwareInstance) -> None:
        self._occupancy.leave(labware)
