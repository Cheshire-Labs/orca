from typing import ClassVar

from orca.resource_models.transporter import Transporter


class HumanTransfer(Transporter):
    """A person who picks and places labware, prompted by orca-client's `human` driver."""

    GRIPS_AT_ITS_TAUGHT_HEIGHT: ClassVar[bool] = False
