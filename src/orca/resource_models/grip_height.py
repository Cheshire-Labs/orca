"""How much higher or lower an arm grips a labware than the teaching plate every teachpoint was taught on.

Every teachpoint is taught holding the teaching plate. Both labwares sit on the same seat, so the change is the
difference between where the jaws close on each, measured up from the seat:

    (height - grip_distance_from_top) of the carried labware
    - (height - grip_distance_from_top) of the teaching plate
"""

from dataclasses import dataclass

from cheshire_drivers.driver_errors import InstrumentOutcome

from orca.operator_error import ErrorCode, InvalidRequestError


DEFAULT_GRIP_DEPTH_FRACTION = 0.5
"""A labware with no grip_distance_from_top is gripped this fraction of its height below its top."""


def grip_depth(height: float, grip_distance_from_top: float | None) -> float:
    """How far below its top the jaws close on a labware: its stated grip depth, else half its height."""
    return height * DEFAULT_GRIP_DEPTH_FRACTION if grip_distance_from_top is None else grip_distance_from_top


class NoGripHeightForThisLabware(InvalidRequestError, ValueError):
    """A labware whose grip height cannot be worked out, because its height is not set."""

    code = ErrorCode.VALIDATION_ERROR
    outcome = InstrumentOutcome.REJECTED


@dataclass(frozen=True)
class JawHeight:
    """Where the jaws close on one labware type: its height, and how far below its top they close."""

    labware_type: str
    height: float | None
    grip_distance_from_top: float | None

    def above_the_seat(self) -> float:
        height = self.height
        if height is None:
            raise NoGripHeightForThisLabware(
                f"labware {self.labware_type!r} has no resource_height, so its grip height cannot be worked out from the "
                "teaching plate. Set it in the labware's grip profile."
            )
        return height - grip_depth(height, self.grip_distance_from_top)


@dataclass(frozen=True)
class TeachingPlate:
    """The plate every teachpoint is taught holding."""

    labware_type: str
    height: float
    grip_distance_from_top: float

    def above_the_seat(self) -> float:
        return self.height - self.grip_distance_from_top


TEACHING_PLATE = TeachingPlate("Cor_96_wellplate_360ul_Fb", height=14.2, grip_distance_from_top=7.1)
"""A Corning Costar 96, flat bottom, gripped 7.1 mm below its top. No lab chooses another."""


def z_offset_from_the_teaching_plate(carried: JawHeight) -> float:
    """How much higher than the teaching plate the carried labware is gripped."""
    return carried.above_the_seat() - TEACHING_PLATE.above_the_seat()
