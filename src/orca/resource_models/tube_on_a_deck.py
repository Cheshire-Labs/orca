"""A tube or vial does not go on a liquid handler deck: no deck carrier Orca models holds one."""

from cheshire_drivers.driver_errors import InstrumentOutcome

from orca.operator_error import ErrorCode, InvalidRequestError
from orca.resource_models.device_deck_site import DeviceDeckSite
from orca.resource_models.labware import LabwareInstance, LabwareTemplate, TubeInstance, TubeTemplate
from orca.resource_models.location import Location


class TubeOnADeckError(InvalidRequestError, ValueError):
    """A tube or vial was sent to a site on a liquid handler deck."""

    code = ErrorCode.VALIDATION_ERROR
    outcome = InstrumentOutcome.REJECTED

    def __init__(self, labware_name: str, labware_type: str, position_id: str) -> None:
        self.labware_name = labware_name
        self.labware_type = labware_type
        self.position_id = position_id
        super().__init__(
            f"{labware_name!r} is a tube ({labware_type}) and {position_id!r} is a site on a liquid handler deck. "
            "A tube cannot go on a liquid handler deck: Orca models no deck carrier that holds one. "
            "Put it on a pad or a device."
        )


def refuse_a_tube_at_a_deck_site(labware: LabwareTemplate | LabwareInstance, at: Location) -> None:
    if isinstance(labware, (TubeTemplate, TubeInstance)) and isinstance(at.resource, DeviceDeckSite):
        raise TubeOnADeckError(labware.name, labware.labware_type, at.position_id)
