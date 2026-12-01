"""A daemon package whose thread carries a 6-well plate, described by a file in the package's `labware/` folder."""

import json
from collections.abc import AsyncGenerator
from pathlib import Path

import orca.orca as orca

from orca.sdk.build import Topology
from orca.sdk.devices import PlatePad, Shaker
from orca.sdk.labware import PlateTemplate
from orca.sdk.workflow import ActionContext, ActionTemplate, MethodContext, MethodTemplate, ThreadContext, WorkflowContext, WorkflowTemplate
from tests.daemon.fixture_package import write_package
from tests.test_helpers import create_test_transporter

PLATE_TYPE = "our_6_well"


def _well(identifier: str, row: int, col: int, x: float, y: float) -> dict[str, str | int | float]:
    return {
        "identifier": identifier, "row": row, "col": col,
        "position_x": x, "position_y": y, "position_z": 2.5,
        "size_x": 16.0, "size_y": 16.0, "size_z": 17.4, "max_volume": 3400.0, "bottom_type": "flat",
    }


_GEOMETRY = {
    "category": "plate", "labware_type": PLATE_TYPE, "display_name": "Our 6-well plate",
    "num_rows": 2, "num_cols": 3, "size_x": 127.76, "size_y": 85.48, "size_z": 20.0,
    "wells": [
        _well("A1", 0, 0, 10.0, 50.0), _well("B1", 1, 0, 10.0, 20.0),
        _well("A2", 0, 1, 30.0, 50.0), _well("B2", 1, 1, 30.0, 20.0),
        _well("A3", 0, 2, 70.0, 50.0), _well("B3", 1, 2, 70.0, 20.0),
    ],
}
PLATE_FILE = {"labware_type": PLATE_TYPE, "display_name": "Our 6-well plate", "category": "plate", "geometry": _GEOMETRY}

RAN: list[str] = []
WELL_B3_HOLDS: list[float] = []


def build_topology() -> Topology:
    return Topology(
        locations={"pad1": PlatePad("pad1"), "shaker": Shaker("shaker"), "pad2": PlatePad("pad2")},
        transporters=[create_test_transporter("robot1", ["pad1", "shaker", "pad2"])],
    )


def build_workflow(topology: Topology) -> WorkflowTemplate:
    culture = PlateTemplate("culture", labware_type=PLATE_TYPE)
    shaker = topology.device("shaker", Shaker)

    @orca.action(device=shaker, inputs=[culture])
    async def mix_action(ctx: ActionContext) -> None:
        await ctx.device().shake(1, 100)
        RAN.append("mix")
        WELL_B3_HOLDS.append(ctx.plate("culture").well("B3").max_volume)

    @orca.method
    async def mix(ctx: MethodContext) -> AsyncGenerator[ActionTemplate, None]:
        yield mix_action

    @orca.thread(labware=culture, start="pad1", end="pad2")
    async def culture_journey(ctx: ThreadContext) -> AsyncGenerator[MethodTemplate, None]:
        yield mix

    @orca.workflow(name="mix_a_culture_plate")
    def mix_a_culture_plate(wf: WorkflowContext) -> None:
        wf.start(culture_journey)

    return mix_a_culture_plate


def write_described_plate_package() -> Path:
    root = write_package(topology=f"{__name__}:build_topology", workflows={"mix_a_culture_plate": f"{__name__}:build_workflow"})
    labware = root / "labware"
    labware.mkdir(exist_ok=True)
    (labware / f"{PLATE_TYPE}.json").write_text(json.dumps(PLATE_FILE), encoding="utf-8")
    return root
