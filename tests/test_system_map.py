"""The positions a mover lists are the ends of its edges in the route graph, so the list and the routes cannot disagree."""

import itertools

import pytest

import orca.orca as orca
from orca.resource_models.transporter_base import TransporterBase
from orca.system.system_map import SystemMap
from orca.workflow_models.thread_context import ThreadContext
from orca.workflow_models.workflow_context import WorkflowContext
from tests.sdk_features.kit import build_world, close_world, new_lab, plate_template

pytestmark = [pytest.mark.asyncio, pytest.mark.timeout(120)]


def _edge_ends(system_map: SystemMap, mover: TransporterBase) -> set[str]:
    """Every position at either end of an edge this mover carries, found by asking each pair of positions."""
    ends: set[str] = set()
    names = [location.position_id for location in system_map.locations]
    for a, b in itertools.permutations(names, 2):
        try:
            carrier = system_map.get_transporter_between(a, b)
        except KeyError:
            continue
        if carrier is mover:
            ends.update((a, b))
    return ends


async def test_each_movers_positions_are_the_ends_of_its_edges() -> None:
    lab = new_lab()
    plate = plate_template()

    @orca.thread(labware=plate, start="pad_1", end="pad_1")
    async def plate_journey(ctx: ThreadContext):
        return
        yield

    @orca.workflow(name="served_positions")
    def workflow(wf: WorkflowContext) -> None:
        wf.start(plate_journey)

    world = await build_world(lab, workflow)
    try:
        system = world.build.system
        listed = {snapshot.name: set(snapshot.position_ids) for snapshot in world.runtime.registry.list_movers()}

        assert listed == {mover.name: _edge_ends(system.system_map, mover) for mover in system.movers}
        assert {"lh/carrier-7-0", "lh/carrier-7-2"} <= listed["lh/gripper"]
        assert {"pad_1", "lh/carrier-7-2"} <= listed["arm"]
    finally:
        await close_world(world)
