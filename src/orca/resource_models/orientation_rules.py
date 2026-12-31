"""Which way round a plate lands when an arm sets it down, and the one refusal when its site does not allow that."""

from cheshire_drivers.plate_side import PlateOrientation, PlateSide

from orca.resource_models.device_error import OrientationNotAllowedError
from orca.resource_models.labware import LabwareInstance
from orca.resource_models.location import Location


REFERENCE_WAY = PlateOrientation.at_a_site(turned=False)
"""How labware with no sides sits wherever it is set down."""


def landing(
    held: PlateOrientation, gripper_at: PlateSide, allows_turned: bool, has_sides: bool = True,
) -> PlateOrientation | None:
    """How a held plate sits once placed through ``gripper_at``, or None when it cannot be set down that way or the
    site does not allow it."""
    if not has_sides:
        return REFERENCE_WAY
    if not held.can_be_placed_through(gripper_at):
        return None
    landed = held.placed_through(gripper_at)
    return landed if allows_turned or not landed.turned else None


def refuse_unless_allowed(labware: LabwareInstance, target: Location, orientation: PlateOrientation) -> None:
    if labware.has_sides and not target.allows(orientation):
        raise OrientationNotAllowedError(labware.name, target.position_id, orientation, target.allows_turned)
