"""Physical topology for the regrip pad example.

One arm, ``robot1``, reaches a start pad, a shaker, a regrip pad and an end pad. The shaker is taught from the
far side, so its teachpoint has ``gripper_at`` ``COLUMN_LAST`` while the pads have the default, ``COLUMN_1``.
``regrip_pad`` has a second teachpoint at ``COLUMN_LAST``, which is what lets the arm turn a plate around there.
"""

from orca.sdk.build import Topology
from orca.sdk.devices import PlatePad, Shaker, Transporter


SYSTEM_NAME = "Regrip Pad"


def build_topology() -> Topology:
    """A fresh topology on every call, so two runs never share device objects."""
    return Topology(
        locations={
            "start_pad": PlatePad("start_pad"),
            "shaker_1": Shaker("shaker_1"),
            # Not a parking pad: a plate parked here would hold up every plate that needs to regrip.
            "regrip_pad": PlatePad("regrip_pad", supports_deadlock_resolution=False),
            # No turned plates, so a plate leaving the shaker is turned back before it is set down here.
            "end_pad": PlatePad("end_pad", allows_turned=False),
        },
        transporters=[Transporter("robot1")],
    )
