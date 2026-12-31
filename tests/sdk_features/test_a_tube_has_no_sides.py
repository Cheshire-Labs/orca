"""A tube has no sides: an arm sets it down through any gripper side, so it is never refused or regripped for its way round."""

import pytest

from cheshire_drivers import CartesianCoordinates as C
from cheshire_drivers.plate_side import PlateSide
from cheshire_drivers.teachpoints import Teachpoint

import orca.orca as orca
from orca.devices.device_interfaces import IShaker
from orca.resource_models.labware_placement import NoSidesError
from orca.sdk.labware import TubeTemplate
from orca.workflow_models.action_context import ActionContext
from orca.workflow_models.method_context import MethodContext
from orca.workflow_models.thread_context import ThreadContext
from orca.workflow_models.workflow_context import WorkflowContext
from orca.workflow_models.workflow_templates import WorkflowTemplate
from tests.sdk_features.kit import Lab, build_world, close_world, new_lab, positions, run_to_end, speeds
from tests.setup_package import with_teachpoints, write_teachpoints

pytestmark = [pytest.mark.asyncio, pytest.mark.timeout(120)]

TUBE = "Cor_Falcon_tube_15mL_Vb"


def _teachpoint(name: str, x: float, gripper_at: PlateSide) -> Teachpoint:
    return Teachpoint(name, C(x, 200, 300, 0, 90, 180), orientation="right", gripper_at=gripper_at)


def _lab_with_the_shaker_taught_from(side: PlateSide) -> Lab:
    lab = new_lab()
    taught = [
        _teachpoint("pad_1", 100.0, PlateSide.COLUMN_1),
        _teachpoint("pad_2", 200.0, PlateSide.COLUMN_1),
        _teachpoint("shaker_1", 300.0, side),
    ]
    with_teachpoints(lab.arm, write_teachpoints(lab.stores, "arm", taught))
    return lab


def _shake_a_tube(lab: Lab) -> WorkflowTemplate:
    tube = TubeTemplate("sample", labware_type=TUBE)

    @orca.action(device=lab.shaker_1, inputs=[tube])
    async def shake(ctx: ActionContext) -> None:
        await ctx.device(IShaker).shake(duration=1, speed=100)

    @orca.method
    async def shake_method(ctx: MethodContext):
        yield shake

    @orca.thread(labware=tube, start="pad_1", end="pad_1")
    async def tube_journey(ctx: ThreadContext):
        yield shake_method

    @orca.workflow(name="shake_a_tube")
    def workflow(wf: WorkflowContext) -> None:
        wf.start(tube_journey)

    return workflow


@pytest.mark.parametrize("side", [PlateSide.COLUMN_LAST, PlateSide.ROW_A])
@pytest.mark.slow
@pytest.mark.timeout(120)
async def test_a_tube_reaches_a_device_taught_from_another_side_with_no_regrip(side: PlateSide) -> None:
    lab = _lab_with_the_shaker_taught_from(side)
    world = await build_world(lab, _shake_a_tube(lab))
    try:
        _execution_id, ended = await run_to_end(world)

        assert list(ended.values()) == ["COMPLETED"], ended
        assert speeds(world, "shaker_1") == [100.0]
        assert positions(world, "arm", "pick_at_coords") == ["pad_1", "shaker_1"]
        assert positions(world, "arm", "place_at_coords") == ["shaker_1", "pad_1"]
    finally:
        await close_world(world)


async def test_a_tube_stated_turned_is_refused() -> None:
    lab = _lab_with_the_shaker_taught_from(PlateSide.COLUMN_1)
    world = await build_world(lab, _shake_a_tube(lab))
    try:
        with pytest.raises(NoSidesError, match="has no sides"):
            await world.runtime.labware.register("sample", location="pad_1", turned=True, confirm=True)
    finally:
        await close_world(world)
