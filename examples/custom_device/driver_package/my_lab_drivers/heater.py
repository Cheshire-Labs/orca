"""The bench heater's real driver and its simulator.

Every public ``async`` method is a command Orca can send by name. A command that answers with data
returns a pydantic model.
"""

from pydantic import BaseModel

from cheshire_drivers.interfaces import BaseDriver

from my_lab_drivers.link import LineLink

ROOM_CELSIUS = 22.0


class Reading(BaseModel):
    celsius: float


class HeaterDriver(BaseDriver):
    """Talks to the heater's controller. Its constructor takes the `connection` values of devices/heater.json."""

    def __init__(self, host: str, port: int | None = None) -> None:
        self._link = LineLink(host, port)

    @property
    def is_initialized(self) -> bool:
        return self._link.is_open

    async def initialize(self) -> None:
        await self._link.open()

    async def open(self) -> None:
        """The heater has no door."""

    async def close(self) -> None:
        """The heater has no door."""

    async def heat(self, celsius: float) -> None:
        await self._link.ask(f"SET {celsius}")

    async def temperature(self) -> Reading:
        return Reading(celsius=float(await self._link.ask("READ")))


class SimHeaterDriver(BaseDriver):
    """The same commands with no hardware. Its constructor takes the device name."""

    def __init__(self, name: str) -> None:
        self._name = name
        self._ready = False
        self._celsius = ROOM_CELSIUS

    @property
    def is_initialized(self) -> bool:
        return self._ready

    async def initialize(self) -> None:
        self._ready = True

    async def open(self) -> None:
        """The heater has no door."""

    async def close(self) -> None:
        """The heater has no door."""

    async def heat(self, celsius: float) -> None:
        self._celsius = celsius

    async def temperature(self) -> Reading:
        return Reading(celsius=self._celsius)
