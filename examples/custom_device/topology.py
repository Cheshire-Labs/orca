"""A lab with one device Orca does not ship: a bench heater, run by a driver written for this example.

Layout: an input pad, the heater and an output pad, connected by one arm. The heater's driver, its
simulator and the arm's real driver are in ``driver_package/``. ``devices/heater.json`` and
``devices/arm.json`` name them.
"""

from pydantic import JsonValue

from orca.sdk.build import Topology
from orca.sdk.devices import CustomDevice, PlatePad, Transporter


SYSTEM_NAME = "Custom Device"


class Heater(CustomDevice):
    """A new kind of device. Each method sends one of the driver's commands by name."""

    KIND = "heater"

    async def heat(self, celsius: float) -> None:
        await self.send("heat", celsius=celsius)

    async def temperature(self) -> JsonValue:
        return await self.send("temperature")


def build_topology() -> Topology:
    """A fresh topology on every call, so two runs never share device objects."""
    return Topology(
        locations={
            "input_pad": PlatePad("input_pad"),
            "heater": Heater("heater"),
            "output_pad": PlatePad("output_pad"),
        },
        # An arm is a kind Orca ships, so it is a plain Transporter. devices/arm.json names its real driver.
        transporters=[Transporter("arm")],
    )
