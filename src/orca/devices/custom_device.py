from typing import ClassVar

from pydantic import JsonValue

from orca.driver_management.any_command_driver import IAnyCommandDriver
from orca.driver_management.device_factory_context import resolve_driver
from orca.resource_models.devices import Device


class CustomDevice(Device[IAnyCommandDriver]):
    """A device of a kind Orca does not ship, run by a driver the user wrote.

    Subclass it, set `KIND`, and add one method per command that calls `send`. The device's setup file,
    `devices/<name>.json`, names the driver and its simulator.
    """

    KIND: ClassVar[str]

    def __init__(
        self,
        name: str,
        site_names: list[str] | None = None,
        allows_turned: bool = False,
    ) -> None:
        if not isinstance(getattr(type(self), "KIND", None), str):
            raise TypeError(f"{type(self).__name__} must set KIND, the name of its kind of device, such as \"heater\".")
        driver = resolve_driver(self.KIND, name, IAnyCommandDriver)
        super().__init__(name, driver, site_names=site_names, allows_turned=allows_turned)

    async def send(self, command: str, **params: JsonValue) -> JsonValue:
        """Run one of the driver's commands by name and return its answer."""
        return await self.driver.send(command, params)
