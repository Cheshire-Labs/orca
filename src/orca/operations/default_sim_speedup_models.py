"""The server's default sim speed-up, as the API reads and sets it."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from orca.operations.binding import RestBinding, Route
from orca.operations.route_tags import RouteTag
from orca.operations.sim_speedup_field import SimSpeedup


class GetDefaultSimSpeedupRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class SetDefaultSimSpeedupRequest(BaseModel):
    """Change the server's default sim speed-up. It applies from the next command sent by hand and the next sim run
    that names no speed-up. A run already going keeps its own. A restart goes back to the configured default."""
    model_config = ConfigDict(frozen=True, extra="forbid")
    sim_speedup: SimSpeedup | Literal["off"] = Field(
        ...,
        description=(
            "How many times faster than real time, 0.1 to 1000: 1 is real time, 100 a hundred times faster. "
            "\"off\" does not wait at all."
        ),
    )

    @field_validator("sim_speedup", mode="before")
    @classmethod
    def _off_in_any_case(cls, value: float | str) -> float | str:
        return value.lower() if isinstance(value, str) else value


class DefaultSimSpeedupResponse(BaseModel):
    """The default now in force. `sim_speedup` is null when a simulated command does not wait at all."""
    model_config = ConfigDict(frozen=True, extra="forbid")
    sim_speedup: float | None
    message: str


GET_DEFAULT_SIM_SPEEDUP_ROUTE = Route(
    GetDefaultSimSpeedupRequest,
    DefaultSimSpeedupResponse,
    RestBinding(method="GET", path="/runtime/sim-speedup", tag=RouteTag.RUNTIME),
)


SET_DEFAULT_SIM_SPEEDUP_ROUTE = Route(
    SetDefaultSimSpeedupRequest,
    DefaultSimSpeedupResponse,
    RestBinding(method="PUT", path="/runtime/sim-speedup", tag=RouteTag.RUNTIME),
)
