"""The lab for the multi-lineage example: two pads, a mixing station, a shaker and one arm.

`build_topology()` names every device, location and arm. It returns new objects on every call.
"""

from orca.sdk.devices import LiquidHandlerProtocol, PlatePad, Shaker, Transporter
from orca.sdk.build import Topology


SYSTEM_NAME = "Multi-Lineage"


def build_topology() -> Topology:
    """start_pad -- station -- reservoir_pad -- reservoir_station -- waste"""
    # The mix takes a sample plate and the reservoir at once, so the station has a site for each.
    station = LiquidHandlerProtocol(
        "station", site_names=["sample-site", "reservoir-site"],
    )
    reservoir_station = Shaker("reservoir_station")

    start_pad = PlatePad("start_pad")
    reservoir_pad = PlatePad("reservoir_pad")
    waste = PlatePad("waste")

    robot1 = Transporter("robot1")

    return Topology(
        locations={
            "start_pad": start_pad,
            "station": station,
            "reservoir_pad": reservoir_pad,
            "reservoir_station": reservoir_station,
            "waste": waste,
        },
        transporters=[robot1],
    )
