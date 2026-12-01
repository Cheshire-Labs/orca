"""The driver of a device whose kind Orca does not ship: it sends any command the device's own driver has."""

from abc import ABC, abstractmethod
from collections.abc import Mapping

from cheshire_drivers.interfaces import BaseDriver
from pydantic import JsonValue


class IAnyCommandDriver(BaseDriver, ABC):
    @abstractmethod
    async def send(self, command: str, params: Mapping[str, JsonValue]) -> JsonValue:
        """Run `command` on the device's driver and answer with its result as JSON."""
        ...
