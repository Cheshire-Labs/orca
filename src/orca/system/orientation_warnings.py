"""What a lab's teachpoints leave a plate unable to do because of which way round it is.

Load says so and carries on: a disabled device or an unfinished teachpoint file must not stop the rest loading.
"""

import logging

from orca.system.plate_routes import PlateRoutes
from orca.system.system_map import SystemMap

orca_logger = logging.getLogger("orca")


def orientation_warnings(system_map: SystemMap) -> list[str]:
    cut_off = [
        f"Plate orientation: plates from {', '.join(unreachable.sources)} cannot reach {unreachable.target} a way round "
        f"it allows, and no regrip pad is on a route there. Teach a plate pad on the way from a second side."
        for unreachable in PlateRoutes(system_map).unreachable_devices()
    ]
    parked_on = [
        f"Plate orientation: plates can park on regrip pad {pad}, and a parked plate holds up every regrip there. "
        f"Give it supports_deadlock_resolution=False if another pad can take parked plates."
        for pad in system_map.regrip_pads() if system_map.is_deadlock_resolution_location(pad)
    ]
    return [*cut_off, *parked_on]


def warn_of_orientation_gaps(system_map: SystemMap) -> None:
    for warning in orientation_warnings(system_map):
        orca_logger.warning(warning)
