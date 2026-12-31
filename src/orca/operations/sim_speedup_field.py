"""The sim speed-up as a request field: a number in range, also taken when a client sends it as text."""

from typing import Annotated

from pydantic import BeforeValidator, Field, JsonValue

from orca.modes.sim_pacing import SIM_SPEEDUP_RANGE


def _number_from_text(value: JsonValue) -> JsonValue:
    if not isinstance(value, str):
        return value
    try:
        return float(value)
    except ValueError:
        return value


# An AI client often sends "60" for 60.
SimSpeedup = Annotated[
    float,
    BeforeValidator(_number_from_text),
    Field(ge=SIM_SPEEDUP_RANGE[0], le=SIM_SPEEDUP_RANGE[1], allow_inf_nan=False, strict=True),
]
