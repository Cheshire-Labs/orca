"""What the start plan says about each spot, with no engine imports, so the API models and the CLI can read it."""

from dataclasses import dataclass
from enum import Enum


class SpotVerdict(str, Enum):
    EMPTY = "EMPTY"
    USABLE = "USABLE"
    STAYS = "STAYS"
    NOT_USABLE = "NOT_USABLE"


class NotUsableReason(str, Enum):
    USED_BY_A_RUN = "USED_BY_A_RUN"
    WRONG_LABWARE = "WRONG_LABWARE"
    HELD_BY_A_RUN = "HELD_BY_A_RUN"
    NO_RUN_WILL_MOVE_IT = "NO_RUN_WILL_MOVE_IT"


@dataclass(frozen=True)
class SpotLabware:
    id: str
    name: str
    template_name: str


@dataclass(frozen=True)
class StartPlanLine:
    position_id: str
    thread_template_name: str | None
    verdict: SpotVerdict
    reason: NotUsableReason | None = None
    labware: SpotLabware | None = None
    group_id: str | None = None


@dataclass(frozen=True)
class StartPlan:
    lines: tuple[StartPlanLine, ...]
    refusal: str | None = None
    fits: int | None = None
