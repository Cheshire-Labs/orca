"""A sim run, on connected simulators, carries one tube from its start pad to a device and on to its end pad."""

import pytest
import asyncio
import time
from collections.abc import AsyncGenerator, AsyncIterator

import pytest_asyncio
from httpx import ASGITransport, AsyncClient

import orca.orca as orca
from orca.config import OrcaConfig
from orca.daemon.app import create_app
from orca.resource_models.resource_pool import ResourcePool
from orca.sdk.events import EventBus
from orca.sdk.labware import TubeTemplate
from orca.sdk.system import ResourceRegistry, SystemMap
from orca.sdk.workflow import ActionContext, ActionTemplate, MethodContext, MethodTemplate, ThreadContext, WorkflowTemplate
from orca.system.SdkToSystemBuilder import SdkToSystemBuilder
from orca.system.system_interface import ISystem
from tests.labware_catalog import bundled_labware_catalog
from tests.memory_activity import (
    memory_daemon_system,
    memory_labware_service,
    memory_ops_store,
    memory_unsaved_positions,
    memory_variable_store,
)
from tests.runtime.manual_place_fixtures import _live_connection_source
from tests.test_helpers import create_test_device, create_test_transporter, wire_system_map

_TUBE_TYPE = "Cor_Falcon_tube_15mL_Vb"
_TERMINAL = frozenset({"completed", "partial_completed", "failed", "aborted"})
_TUBE_HOLDS: list[float] = []


pytestmark = [pytest.mark.slow, pytest.mark.timeout(120)]


async def _system_with_a_tube_workflow() -> ISystem:
    device = create_test_device("shaker1")
    registry = ResourceRegistry()
    registry.add_resource(device)
    registry.add_resource(create_test_transporter("robot1", ["shaker1", "pad1", "pad2"]))
    pool = ResourcePool("shaker1", [device])
    registry.add_resource_pool(pool)
    system_map = SystemMap(registry)
    await wire_system_map(system_map, devices={"shaker1": device}, pads=["pad1", "pad2"])
    tube = TubeTemplate("sample_tube", labware_type=_TUBE_TYPE)

    @orca.action(device=pool, inputs=[tube])
    async def mix_action(ctx: ActionContext) -> None:
        await ctx.device().shake(duration=1, speed=500)
        _TUBE_HOLDS.append(ctx.tube("sample_tube").max_volume)

    @orca.method
    async def mix(ctx: MethodContext) -> AsyncGenerator[ActionTemplate, None]:
        yield mix_action

    @orca.thread(labware=tube, start=system_map.get_location("pad1"), end=system_map.get_location("pad2"))
    async def tube_journey(ctx: ThreadContext) -> AsyncGenerator[MethodTemplate, None]:
        yield mix

    workflow = WorkflowTemplate("mix_a_tube")
    workflow.add_thread(tube_journey, is_start=True)
    builder = SdkToSystemBuilder(
        name="test_system", description="", labwares=[tube], resources_registry=registry,
        system_map=system_map, workflows=[workflow], event_bus=EventBus(), config=OrcaConfig(),
        ops_history_store=memory_ops_store(), variable_store=memory_variable_store(),
        labware_catalog=bundled_labware_catalog(), labware_service=memory_labware_service(),
        unsaved_positions=memory_unsaved_positions(),
    )
    await builder.bind_labwares()
    return builder.get_system()


@pytest_asyncio.fixture
async def sim_client() -> AsyncIterator[AsyncClient]:
    injected = await memory_daemon_system(await _system_with_a_tube_workflow(), connection_source=_live_connection_source())
    await injected.runtime.start()
    try:
        async with AsyncClient(transport=ASGITransport(app=create_app(injected=injected)), base_url="http://daemon.test") as c:
            yield c
    finally:
        await injected.runtime.shutdown(confirm=True)


async def test_a_sim_run_moves_a_tube_to_the_device_and_on_to_its_end_pad(sim_client: AsyncClient) -> None:
    _TUBE_HOLDS.clear()
    submitted = await sim_client.post("/api/executions", json={"workflow_name": "mix_a_tube", "run_mode": "SIM", "sim_speedup": 1000.0})
    assert submitted.status_code == 200, submitted.text
    execution_id = submitted.json()["execution_id"]

    deadline = time.monotonic() + 60.0
    detail = {"status": "", "error": None}
    while detail["status"] not in _TERMINAL and time.monotonic() < deadline:
        detail = (await sim_client.get(f"/api/executions/{execution_id}")).json()
        await asyncio.sleep(0.2)

    assert detail["status"] == "completed", detail["error"]
    assert _TUBE_HOLDS == [15000.0]
