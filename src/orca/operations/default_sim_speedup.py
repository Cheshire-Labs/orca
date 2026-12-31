"""Read and set the server's default sim speed-up. Both work with no runtime built."""

from typing import ClassVar

from pydantic import BaseModel

from orca.modes.sim_pacing import NO_WAITING, DefaultSimSpeedup
from orca.operations.binding import RestBinding
from orca.operations.default_sim_speedup_models import (
    GET_DEFAULT_SIM_SPEEDUP_ROUTE,
    SET_DEFAULT_SIM_SPEEDUP_ROUTE,
    DefaultSimSpeedupResponse,
    GetDefaultSimSpeedupRequest,
    SetDefaultSimSpeedupRequest,
)
from orca.operations.execution import sim_speedup_message


def _answer(default: DefaultSimSpeedup) -> DefaultSimSpeedupResponse:
    speedup = default.speedup
    return DefaultSimSpeedupResponse(
        sim_speedup=speedup, message="does not wait" if speedup is None else sim_speedup_message(speedup),
    )


class GetDefaultSimSpeedupOperation:
    Request: ClassVar[type[BaseModel]] = GET_DEFAULT_SIM_SPEEDUP_ROUTE.request
    Response: ClassVar[type[BaseModel]] = GET_DEFAULT_SIM_SPEEDUP_ROUTE.response
    binding: ClassVar[RestBinding] = GET_DEFAULT_SIM_SPEEDUP_ROUTE.binding

    def __init__(self, default: DefaultSimSpeedup) -> None:
        self._default = default

    async def run(self, req: GetDefaultSimSpeedupRequest) -> DefaultSimSpeedupResponse:
        del req
        return _answer(self._default)


class SetDefaultSimSpeedupOperation:
    Request: ClassVar[type[BaseModel]] = SET_DEFAULT_SIM_SPEEDUP_ROUTE.request
    Response: ClassVar[type[BaseModel]] = SET_DEFAULT_SIM_SPEEDUP_ROUTE.response
    binding: ClassVar[RestBinding] = SET_DEFAULT_SIM_SPEEDUP_ROUTE.binding

    def __init__(self, default: DefaultSimSpeedup) -> None:
        self._default = default

    async def run(self, req: SetDefaultSimSpeedupRequest) -> DefaultSimSpeedupResponse:
        self._default.set(None if req.sim_speedup == NO_WAITING else req.sim_speedup)
        return _answer(self._default)
