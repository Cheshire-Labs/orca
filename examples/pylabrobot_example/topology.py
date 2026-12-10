"""The lab for the `learn_orca` workflow: a stacker, a liquid handler, two shakers, a reader, a sealer and one arm.

`build_topology()` names every device, location, arm and pool. It returns new objects on every call.
"""


from orca.sdk.devices import (
    LiquidHandler,
    PlatePad,
    Reader,
    ResourcePool,
    Sealer,
    Shaker,
    Storage,
    Transporter,
    Waste,
)
from orca.sdk.build import Topology


SYSTEM_NAME = "Learn Orca"
SYSTEM_DESCRIPTION = "A tour of what a workflow can do"


def build_topology() -> Topology:
    """stacker -- pad_1 -- liquid_handler -- pad_2 -- shaker_pool -- reader -- sealer -- waste"""
    liquid_handler = LiquidHandler(
        "liquid_handler",
        deck_layout="default",
    )
    reader = Reader("reader")
    sealer = Sealer("sealer")
    shaker_1 = Shaker("shaker_1")
    shaker_2 = Shaker("shaker_2")
    stacker = Storage("stacker")
    waste = Waste("waste")

    pad_1 = PlatePad("pad_1")
    pad_2 = PlatePad("pad_2")

    shaker_pool = ResourcePool("shaker_pool", [shaker_1, shaker_2])

    robotic_arm = Transporter("robotic_arm")

    locations = {
        "stacker": stacker,
        "pad_1": pad_1,
        "liquid_handler": liquid_handler,
        "pad_2": pad_2,
        "shaker_1": shaker_1,
        "shaker_2": shaker_2,
        "reader": reader,
        "sealer": sealer,
        "waste": waste,
    }

    return Topology(
        locations=locations,
        transporters=[robotic_arm],
        pools=[shaker_pool],
    )
