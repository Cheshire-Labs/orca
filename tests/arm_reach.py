"""A pick or a place sent straight to a mover, through the path the mover itself returns."""
from cheshire_drivers.plate_side import PlateSide

from orca.resource_models.arm_paths import ReachAsked
from orca.resource_models.location import Location
from orca.resource_models.transporter_base import TransporterBase


async def pick_by_its_own_path(mover: TransporterBase, location: Location, through: PlateSide | None = None) -> None:
    paths = await mover.paths_for(location.labware, ReachAsked(location.position_id, through), None)
    assert paths.pick is not None
    await mover.pick(location, through, path=paths.pick)


async def place_by_its_own_path(mover: TransporterBase, location: Location, through: PlateSide | None = None) -> None:
    paths = await mover.paths_for(mover.labware, None, ReachAsked(location.position_id, through))
    assert paths.place is not None
    await mover.place(location, through, path=paths.place)
