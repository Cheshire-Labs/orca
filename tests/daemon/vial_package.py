"""A daemon package whose thread carries one vial, described by a file in the package's `labware/` folder."""

import json
from collections.abc import AsyncGenerator
from pathlib import Path

import orca.orca as orca

from orca.sdk.build import Topology
from orca.sdk.devices import PlatePad, Shaker
from orca.sdk.labware import TubeTemplate
from orca.sdk.workflow import ActionContext, ActionTemplate, MethodContext, MethodTemplate, ThreadContext, WorkflowContext, WorkflowTemplate
from tests.daemon.fixture_package import write_package
from tests.test_helpers import create_test_transporter

# A 2 mL autosampler vial: 12 mm across, 32 mm tall.
VIAL_TYPE = "vial_2mL_12x32"
VIAL_FILE = {
    "labware_type": VIAL_TYPE,
    "display_name": "2 mL autosampler vial",
    "category": "tube",
    "geometry": {
        "category": "tube",
        "labware_type": VIAL_TYPE,
        "display_name": "2 mL autosampler vial",
        "size_x": 12.0,
        "size_y": 12.0,
        "size_z": 32.0,
        "max_volume": 2000.0,
    },
}

RAN: list[str] = []
VIAL_HOLDS: list[float] = []


def build_topology() -> Topology:
    return Topology(
        locations={"pad1": PlatePad("pad1"), "shaker": Shaker("shaker"), "pad2": PlatePad("pad2")},
        transporters=[create_test_transporter("robot1", ["pad1", "shaker", "pad2"])],
    )


def build_workflow(topology: Topology) -> WorkflowTemplate:
    vial = TubeTemplate("vial", labware_type=VIAL_TYPE)
    shaker = topology.device("shaker", Shaker)

    @orca.action(device=shaker, inputs=[vial])
    async def mix_action(ctx: ActionContext) -> None:
        await ctx.device().shake(1, 100)
        RAN.append("mix")
        VIAL_HOLDS.append(ctx.tube("vial").max_volume)

    @orca.method
    async def mix(ctx: MethodContext) -> AsyncGenerator[ActionTemplate, None]:
        yield mix_action

    @orca.thread(labware=vial, start="pad1", end="pad2")
    async def vial_journey(ctx: ThreadContext) -> AsyncGenerator[MethodTemplate, None]:
        yield mix

    @orca.workflow(name="mix_a_vial")
    def mix_a_vial(wf: WorkflowContext) -> None:
        wf.start(vial_journey)

    return mix_a_vial


def write_vial_package() -> Path:
    root = write_package(topology=f"{__name__}:build_topology", workflows={"mix_a_vial": f"{__name__}:build_workflow"})
    labware = root / "labware"
    labware.mkdir(exist_ok=True)
    (labware / f"{VIAL_TYPE}.json").write_text(json.dumps(VIAL_FILE), encoding="utf-8")
    return root
