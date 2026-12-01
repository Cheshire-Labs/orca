"""A daemon package whose thread picks its second method from what its first method's action found."""

from collections.abc import AsyncGenerator
from pathlib import Path

import orca.orca as orca

from orca.sdk.build import Topology
from orca.sdk.devices import PlatePad, Shaker
from orca.sdk.workflow import ActionContext, ActionTemplate, MethodContext, MethodTemplate, ThreadContext, WorkflowContext, WorkflowTemplate
from tests.daemon.fixture_package import write_package
from tests.test_helpers import create_test_plate_template, create_test_transporter

FOUND: dict[str, bool] = {}
RAN: list[str] = []


def build_topology() -> Topology:
    return Topology(
        locations={"shaker": Shaker("shaker"), "pad1": PlatePad("pad1")},
        transporters=[create_test_transporter("robot1", ["shaker", "pad1"])],
    )


def build_workflow(topology: Topology) -> WorkflowTemplate:
    plate = create_test_plate_template("plate_96")
    shaker = topology.device("shaker", Shaker)

    @orca.action(device=shaker, inputs=[plate])
    async def measure_action(ctx: ActionContext) -> None:
        await ctx.device().shake(1, 100)
        FOUND["too_light"] = True

    @orca.action(device=shaker, inputs=[plate])
    async def long_shake_action(ctx: ActionContext) -> None:
        RAN.append("long_shake")

    @orca.action(device=shaker, inputs=[plate])
    async def short_shake_action(ctx: ActionContext) -> None:
        RAN.append("short_shake")

    @orca.method
    async def measure(ctx: MethodContext) -> AsyncGenerator[ActionTemplate, None]:
        yield measure_action

    @orca.method
    async def long_shake(ctx: MethodContext) -> AsyncGenerator[ActionTemplate, None]:
        yield long_shake_action

    @orca.method
    async def short_shake(ctx: MethodContext) -> AsyncGenerator[ActionTemplate, None]:
        yield short_shake_action

    @orca.thread(labware=plate, start="pad1", end="pad1")
    async def plate_journey(ctx: ThreadContext) -> AsyncGenerator[MethodTemplate, None]:
        yield measure
        yield long_shake if FOUND.get("too_light") else short_shake

    @orca.workflow(name="decide_in_the_thread")
    def decide_in_the_thread(wf: WorkflowContext) -> None:
        wf.start(plate_journey)

    return decide_in_the_thread


def write_decide_in_the_thread_package() -> Path:
    return write_package(topology=f"{__name__}:build_topology", workflows={"decide_in_the_thread": f"{__name__}:build_workflow"})
