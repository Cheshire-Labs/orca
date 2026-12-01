import pytest

from cheshire_drivers import CartesianCoordinates, Teachpoint
from orca.events.event_bus import EventBus
from orca.resource_models.plate_pad import PlatePad
from orca.resource_models.transporter import Transporter
from orca.sdk.build import Topology
from orca.sdk.package import build_system
from orca.system import system_map
from tests.memory_activity import memory_ops_store
from tests.setup_package import package_stores, with_teachpoints, write_teachpoints

PADS = 30


@pytest.mark.asyncio
async def test_building_an_arms_routes_does_not_list_every_node_for_each_edge(monkeypatch: pytest.MonkeyPatch) -> None:
    """One arm reaching 30 pads makes 870 edges; a node listing per edge made the build grow with pads cubed."""
    listings = 0
    list_nodes = system_map._NetworkXHandler.get_nodes

    def counted(graph: system_map._NetworkXHandler) -> dict[str, system_map.NodeData]:
        nonlocal listings
        listings += 1
        return list_nodes(graph)

    monkeypatch.setattr(system_map._NetworkXHandler, "get_nodes", counted)
    stores = package_stores()
    names = [f"pad_{i}" for i in range(PADS)]
    arm = with_teachpoints(Transporter("arm"), write_teachpoints(stores, "arm", [
        Teachpoint(name, CartesianCoordinates(10 * i, 200, 300, 0, 90, 180), orientation="right")
        for i, name in enumerate(names)
    ]))
    topology = Topology(locations={name: PlatePad(name) for name in names}, transporters=[arm])

    await build_system("bench", topology, stores, event_bus=EventBus(), ops_history_store=memory_ops_store())

    assert listings < PADS
