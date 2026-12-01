"""A daemon package with a heater, a kind of device Orca does not ship, whose driver the user wrote."""

from collections.abc import AsyncGenerator
from pathlib import Path
from typing import ClassVar

import orca.orca as orca
from pydantic import JsonValue

from orca.sdk.build import Topology
from orca.sdk.devices import CustomDevice, PlatePad
from orca.sdk.workflow import ActionContext, ActionTemplate, MethodContext, MethodTemplate, ThreadContext, WorkflowContext, WorkflowTemplate
from tests.daemon.fixture_package import write_package
from tests.test_helpers import create_test_plate_template, create_test_transporter
from tests.user_driver_package import HEATER_SETUP

READINGS: list[JsonValue] = []


class Heater(CustomDevice):
    KIND: ClassVar[str] = "heater"

    async def heat(self, celsius: float) -> None:
        await self.send("heat", celsius=celsius)

    async def temperature(self) -> JsonValue:
        return await self.send("temperature")


def build_topology() -> Topology:
    return Topology(
        locations={"heater": Heater("heater"), "pad1": PlatePad("pad1")},
        transporters=[create_test_transporter("robot1", ["heater", "pad1"])],
    )


def build_workflow(topology: Topology) -> WorkflowTemplate:
    """A plate goes to the heater, is heated to 40 C, and the heater's reading is kept."""
    plate = create_test_plate_template("plate_96")
    heater = topology.device("heater", Heater)

    @orca.action(device=heater, inputs=[plate])
    async def heat_action(ctx: ActionContext) -> None:
        await ctx.device().heat(40.0)
        READINGS.append(await ctx.device().temperature())

    @orca.method
    async def heat_method(ctx: MethodContext) -> AsyncGenerator[ActionTemplate, None]:
        yield heat_action

    @orca.thread(labware=plate, start="pad1", end="pad1")
    async def plate_journey(ctx: ThreadContext) -> AsyncGenerator[MethodTemplate, None]:
        yield heat_method

    @orca.workflow(name="heat_one_plate")
    def heat_one_plate(wf: WorkflowContext) -> None:
        wf.start(plate_journey)

    return heat_one_plate


def write_user_device_package(heater_setup: str = HEATER_SETUP) -> Path:
    """Write the package and `devices/heater.json`, which names the user's driver and simulator."""
    root = write_package(topology=f"{__name__}:build_topology", workflows={"heat_one_plate": f"{__name__}:build_workflow"})
    (root / "devices").mkdir(exist_ok=True)
    (root / "devices" / "heater.json").write_text(heater_setup, encoding="utf-8")
    return root
