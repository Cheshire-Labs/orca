"""Two plates swap between two shakers taught with opposite grips, so each has to regrip on the way.

`shaker_1` is taught at COLUMN_LAST and `shaker_2` at COLUMN_1. `pad_2` is taught at both, so it is the regrip
pad. One plate shakes in `shaker_1` then `shaker_2`; the other the reverse. Each needs the other's shaker and the one
regrip pad at the same time.
"""

import pytest

import orca.orca as orca
from cheshire_drivers import CartesianCoordinates as C
from cheshire_drivers.plate_side import PlateSide
from cheshire_drivers.teachpoints import Teachpoint

from orca.devices.device_interfaces import IShaker
from orca.devices.shaker import Shaker
from orca.resource_models.plate_pad import PlatePad
from orca.workflow_models.action_context import ActionContext
from orca.workflow_models.method_context import MethodContext
from orca.workflow_models.thread_context import ThreadContext
from orca.workflow_models.workflow_context import WorkflowContext
from orca.workflow_models.workflow_templates import WorkflowTemplate
from tests.sdk_features.kit import (
    Lab,
    build_world,
    close_world,
    new_lab,
    plate_template,
    positions,
    run_to_end,
    speeds,
)
from tests.setup_package import with_teachpoints, write_teachpoints

pytestmark = [pytest.mark.asyncio, pytest.mark.timeout(180), pytest.mark.slow]



def _teachpoint(name: str, x: float, *, gripper_at: PlateSide = PlateSide.COLUMN_1, site: str | None = None) -> Teachpoint:
    return Teachpoint(name, C(x, 200, 300, 0, 90, 180), orientation="right", gripper_at=gripper_at, site=site)


def _lab(*, spare_pad: bool, park_on_the_regrip_pad: bool) -> Lab:
    """The arm reaches the two shakers, the regrip pad `pad_2`, the two start shelves, and `pad_1` when asked."""
    lab = new_lab()
    lab.pad_2 = PlatePad("pad_2", supports_deadlock_resolution=park_on_the_regrip_pad)
    taught = [
        _teachpoint("hotel/shelf_1", 100.0),
        _teachpoint("hotel/shelf_2", 150.0),
        _teachpoint("pad_2", 200.0),
        _teachpoint("pad_2_flipped", 250.0, gripper_at=PlateSide.COLUMN_LAST, site="pad_2"),
        _teachpoint("shaker_1", 300.0, gripper_at=PlateSide.COLUMN_LAST),
        _teachpoint("shaker_2", 400.0),
    ]
    if spare_pad:
        taught.append(_teachpoint("pad_1", 500.0))
    with_teachpoints(lab.arm, write_teachpoints(lab.stores, "arm", taught))
    return lab


def _swap(lab: Lab) -> WorkflowTemplate:
    def _journey(name: str, first_shaker: Shaker, then_shaker: Shaker, shelf: str):
        plate = plate_template(name)

        @orca.action(device=first_shaker, inputs=[plate])
        async def shake_first(ctx: ActionContext) -> None:
            await ctx.device(IShaker).shake(duration=1, speed=100)

        @orca.action(device=then_shaker, inputs=[plate])
        async def shake_then(ctx: ActionContext) -> None:
            await ctx.device(IShaker).shake(duration=1, speed=200)

        async def first_method(ctx: MethodContext):
            yield shake_first

        async def then_method(ctx: MethodContext):
            yield shake_then

        async def journey(ctx: ThreadContext):
            yield first
            yield then

        # A template takes its name from its function, and each name is used once in a workflow.
        first_method.__name__, then_method.__name__, journey.__name__ = f"{name}_first", f"{name}_then", name
        first, then = orca.method(first_method), orca.method(then_method)
        return orca.thread(labware=plate, start=shelf, end=shelf)(journey)


    one = _journey("plate_one", lab.shaker_1, lab.shaker_2, "hotel/shelf_1")
    two = _journey("plate_two", lab.shaker_2, lab.shaker_1, "hotel/shelf_2")

    @orca.workflow(name="swap")
    def workflow(wf: WorkflowContext) -> None:
        wf.start(one)
        wf.start(two)

    return workflow


async def test_with_a_spare_pad_both_plates_finish() -> None:
    lab = _lab(spare_pad=True, park_on_the_regrip_pad=False)
    world = await build_world(lab, _swap(lab))
    try:
        _execution_id, ended = await run_to_end(world, timeout=120.0)

        assert sorted(ended.values()) == ["COMPLETED", "COMPLETED"]
        assert sorted(speeds(world, "shaker_1")) == [100.0, 200.0]
        assert sorted(speeds(world, "shaker_2")) == [100.0, 200.0]
        assert positions(world, "arm", "place_at_coords").count("pad_2") >= 2
    finally:
        await close_world(world)


async def test_with_a_spare_pad_both_plates_finish_when_plates_may_park_on_the_regrip_pad() -> None:
    lab = _lab(spare_pad=True, park_on_the_regrip_pad=True)
    world = await build_world(lab, _swap(lab))
    try:
        _execution_id, ended = await run_to_end(world, timeout=120.0)

        assert sorted(ended.values()) == ["COMPLETED", "COMPLETED"]
    finally:
        await close_world(world)


@pytest.mark.parametrize("park_on_the_regrip_pad", [False, True])
async def test_with_only_the_regrip_pad_both_plates_still_finish(park_on_the_regrip_pad: bool) -> None:
    """Each plate has its own shelf to go home to, so the one pad is only ever a stop on the way."""
    lab = _lab(spare_pad=False, park_on_the_regrip_pad=park_on_the_regrip_pad)
    world = await build_world(lab, _swap(lab))
    try:
        _execution_id, ended = await run_to_end(world, timeout=150.0)

        assert sorted(ended.values()) == ["COMPLETED", "COMPLETED"]
        assert sorted(speeds(world, "shaker_1")) == [100.0, 200.0]
        assert sorted(speeds(world, "shaker_2")) == [100.0, 200.0]
    finally:
        await close_world(world)
