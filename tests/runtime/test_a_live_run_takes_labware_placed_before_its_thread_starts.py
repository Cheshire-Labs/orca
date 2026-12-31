"""LIVE: labware an operator places ahead of a run is the labware each thread takes; none of them asks for a placement."""

import pytest
from collections.abc import AsyncGenerator

import orca.orca as orca
from orca.workflow_models.method_template import IMethodTemplate
from orca.config import OrcaConfig
from orca.modes.run_modes import WorkflowRunMode
from orca.resource_models.resource_pool import ResourcePool
from orca.runtime.sinks import CollectorSink
from orca.runtime.system_runtime import SystemRuntime
from orca.sdk.events import EventBus
from orca.sdk.system import ResourceRegistry, SystemMap
from orca.sdk.workflow import MethodTemplate, WorkflowTemplate
from orca.spawn import LEAVE_IN_PLACE
from orca.system.SdkToSystemBuilder import SdkToSystemBuilder
from orca.workflow_models.action_context import ActionContext
from orca.workflow_models.action_template import ActionTemplate
from orca.workflow_models.method_context import MethodContext
from orca.workflow_models.thread_context import ThreadContext
from orca.workflow_models.workflow_context import WorkflowContext
from tests.labware_catalog import bundled_labware_catalog
from tests.memory_activity import (
    memory_labware_service, memory_ops_store, memory_runtime, memory_unsaved_positions, memory_variable_store,
)
from tests.no_devices import NullGatewayRegistry
from tests.runtime.manual_place_fixtures import _live_connection_source
from tests.test_helpers import (
    create_test_device, create_test_plate_template, create_test_transporter, run_to_quiescence, wire_system_map,
)

WORKFLOW = "wf_placed_ahead"


pytestmark = [pytest.mark.slow, pytest.mark.timeout(120)]


async def _runtime() -> SystemRuntime:
    sample, rack = create_test_plate_template("sample"), create_test_plate_template("vial_rack")
    registry = ResourceRegistry()
    shaker = create_test_device("shaker1", site_names=["site-1", "site-2"])
    registry.add_resource(shaker)
    registry.add_resource(create_test_transporter("robot1", ["shaker1", "pad1", "pad2"]))
    pool = ResourcePool("shaker1", [shaker])
    registry.add_resource_pool(pool)
    system_map = SystemMap(registry)
    await wire_system_map(system_map, devices={"shaker1": shaker}, pads=["pad1", "pad2"])
    pad1, pad2 = system_map.get_location("pad1"), system_map.get_location("pad2")

    @orca.action(device=pool, inputs=[sample, rack])
    async def shake(ctx: ActionContext) -> None:
        del ctx

    @orca.method
    async def shake_step(ctx: MethodContext) -> AsyncGenerator[ActionTemplate, None]:
        del ctx
        yield shake

    @orca.thread(labware=sample, start=pad1, end=(pad1, LEAVE_IN_PLACE))
    async def sample_journey(ctx: ThreadContext) -> AsyncGenerator[MethodTemplate, None]:
        del ctx
        yield shake_step

    @orca.thread(labware=rack, start=pad2, end=(pad2, LEAVE_IN_PLACE))
    async def rack_journey(ctx: ThreadContext) -> AsyncGenerator[IMethodTemplate, None]:
        del ctx
        yield orca.join(allows=[shake_step])

    @orca.workflow(name=WORKFLOW)
    def workflow(wf: WorkflowContext) -> None:
        wf.start(sample_journey)
        wf.thread(rack_journey)

    assert isinstance(workflow, WorkflowTemplate)
    builder = SdkToSystemBuilder(
        name="placed_ahead", description="", labwares=[sample, rack], resources_registry=registry,
        system_map=system_map, workflows=[workflow], event_bus=EventBus(), config=OrcaConfig(),
        ops_history_store=memory_ops_store(), variable_store=memory_variable_store(),
        labware_catalog=bundled_labware_catalog(), labware_service=memory_labware_service(),
        unsaved_positions=memory_unsaved_positions(),
    )
    await builder.bind_labwares()
    runtime = await memory_runtime(
        builder.get_system(), gateway_registry=NullGatewayRegistry(), connection_source=_live_connection_source(),
    )
    await runtime.start()
    return runtime


async def test_every_thread_takes_the_labware_placed_at_its_start_before_the_run() -> None:
    runtime = await _runtime()
    seen = CollectorSink()
    runtime.register_sink(seen)
    try:
        sample = await runtime.labware.register("sample", location="pad1", confirm=True)
        rack = await runtime.labware.register("vial_rack", location="pad2", confirm=True)

        record = await runtime.submit_workflow(WORKFLOW, mode=WorkflowRunMode.LIVE)
        ended = await run_to_quiescence(runtime, record.id)

        assert set(ended.values()) == {"COMPLETED"}, ended
        by_template = {t.labware_template_name: t.labware_id for t in runtime.list_threads(record.id)}
        assert by_template == {"sample": sample.id, "vial_rack": rack.id}
        assert [e.event_name for e in seen.events if "AWAITING_MANUAL_PLACE" in e.event_name] == []
    finally:
        await runtime.shutdown()
