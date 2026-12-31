"""A tube tracks one volume under one well, the way a trough does, and an undeclared tube reads as unknown."""

import pytest
from cheshire_drivers.liquid_handler_models import TROUGH_WELL_ID

import orca.orca as orca
from orca.resource_models.labware import LabwareInitialState, TubeInstance, TubeTemplate
from orca.config import OrcaConfig
from orca.modes.run_modes import WorkflowRunMode
from orca.resource_models.resource_pool import ResourcePool
from orca.sdk.events import EventBus
from orca.sdk.system import ResourceRegistry, SystemMap
from orca.sdk.workflow import WorkflowTemplate
from orca.system.SdkToSystemBuilder import SdkToSystemBuilder
from orca.state.contents import LabwareContentsLedger
from orca.state.ops_history import OpsHistory
from orca.state.records import DeclaredTracking, DeclaredVolumeTransfer
from orca.workflow_models.action_context import ActionContext
from orca.workflow_models.method_context import MethodContext
from orca.workflow_models.thread_context import ThreadContext
from tests.labware_catalog import bundled_labware_catalog
from tests.memory_activity import (
    memory_labware_service,
    memory_ops_store,
    memory_runtime,
    memory_unsaved_positions,
    memory_variable_store,
)
from tests.test_helpers import create_test_device, create_test_transporter, wait_until, wire_system_map
from tests.test_system_runtime import _build_simple_system

FALCON_15ML = "Cor_Falcon_tube_15mL_Vb"
EPPENDORF_1500UL = "eppendorf_tube_1500uL_Vb"

_FINAL = ("COMPLETED", "ABORTED", "STOPPED", "FAILED")

pytestmark = pytest.mark.asyncio


async def _tube_in_the_record(labware_type: str, initial_state: LabwareInitialState | None) -> TubeInstance:
    template = TubeTemplate("sample", labware_type=labware_type, initial_state=initial_state)
    await template.bind_catalog(bundled_labware_catalog())
    tube = await template.create_instance()
    await tube.enter_record(LabwareContentsLedger(OpsHistory(store=memory_ops_store())))
    return tube


async def _volumes_read(tube: TubeInstance) -> dict[str, float] | None:
    state = await tube.driver_well_state(WorkflowRunMode.SIM)
    return None if state is None else state.volumes


async def test_a_tube_declared_at_1500_ul_reads_1500_ul() -> None:
    tube = await _tube_in_the_record(FALCON_15ML, LabwareInitialState(uniform_volume=1500.0))

    assert await _volumes_read(tube) == {TROUGH_WELL_ID: 1500.0}


async def test_a_tube_filled_to_max_reads_its_maximum_volume() -> None:
    tube = await _tube_in_the_record(EPPENDORF_1500UL, LabwareInitialState(max_fill=True))

    assert await _volumes_read(tube) == {TROUGH_WELL_ID: 1500.0}


async def test_a_tube_whose_starting_volume_is_given_by_well_is_refused() -> None:
    with pytest.raises(ValueError, match="'sample'.*a tube has no wells.*uniform_volume or max_fill"):
        TubeTemplate("sample", labware_type=FALCON_15ML, initial_state=LabwareInitialState(wells={"A1": 700.0}))


async def test_an_undeclared_tube_reads_as_unknown_not_zero() -> None:
    tube = await _tube_in_the_record(FALCON_15ML, None)

    assert await _volumes_read(tube) is None


async def test_an_operator_sets_a_tubes_volume_and_the_next_read_shows_it() -> None:
    system, _ = await _build_simple_system()
    runtime = await memory_runtime(system)
    await runtime.start()
    try:
        tube = await runtime.labware.register(labware_type=FALCON_15ML, confirm=True)
        await runtime.labware.set_well_volumes(tube.id, {TROUGH_WELL_ID: 900.0}, reason="measured", confirm=True)

        assert (await runtime.labware.get_well_volumes(tube.id)).volumes == {TROUGH_WELL_ID: 900.0}
    finally:
        await runtime.shutdown()


async def test_a_volume_above_the_tubes_maximum_is_refused() -> None:
    system, _ = await _build_simple_system()
    runtime = await memory_runtime(system)
    await runtime.start()
    try:
        tube = await runtime.labware.register(labware_type=EPPENDORF_1500UL, confirm=True)

        with pytest.raises(ValueError, match="exceeds capacity 1500"):
            await runtime.labware.set_well_volumes(tube.id, {TROUGH_WELL_ID: 1501.0}, reason="measured", confirm=True)
    finally:
        await runtime.shutdown()


async def test_a_well_the_tube_does_not_have_is_refused() -> None:
    system, _ = await _build_simple_system()
    runtime = await memory_runtime(system)
    await runtime.start()
    try:
        tube = await runtime.labware.register(labware_type=FALCON_15ML, confirm=True)

        with pytest.raises(ValueError, match="has no well 'B7'"):
            await runtime.labware.set_well_volumes(tube.id, {"B7": 10.0}, reason="measured", confirm=True)
    finally:
        await runtime.shutdown()


@pytest.mark.timeout(120)
@pytest.mark.slow
async def test_an_action_declaring_a_200_ul_transfer_between_two_tubes_moves_it_in_the_record() -> None:
    source = TubeTemplate(
        "source", labware_type=FALCON_15ML, initial_state=LabwareInitialState(uniform_volume=1500.0),
    )
    target = TubeTemplate(
        "target", labware_type=FALCON_15ML, initial_state=LabwareInitialState(uniform_volume=100.0),
    )
    station = create_test_device("station", site_names=["site-1", "site-2"])
    registry = ResourceRegistry()
    registry.add_resource(station)
    registry.add_resource(create_test_transporter("robot1", ["source_pad", "target_pad", "station"]))
    pool = ResourcePool("station", [station])
    registry.add_resource_pool(pool)
    system_map = SystemMap(registry)
    await wire_system_map(system_map, devices={"station": station}, pads=["source_pad", "target_pad"])
    declared = DeclaredTracking(volume_transferred=[DeclaredVolumeTransfer(
        source="source", target="target", volume_ul=200.0,
    )])

    @orca.action(device=pool, inputs=[source, target], declares=declared)
    async def move_200_ul(ctx: ActionContext) -> None:
        await ctx.device().shake(duration=1, speed=100)

    @orca.method
    async def transfer_method(ctx: MethodContext):
        yield move_200_ul

    @orca.thread(
        labware=source, start=system_map.get_location("source_pad"), end=system_map.get_location("source_pad"),
        uses=["target"],
    )
    async def source_journey(ctx: ThreadContext):
        yield transfer_method

    @orca.thread(
        labware=target, start=system_map.get_location("target_pad"), end=system_map.get_location("target_pad"),
    )
    async def target_journey(ctx: ThreadContext):
        while ctx.has_more_work():
            yield orca.join(allows=[transfer_method])

    workflow = WorkflowTemplate("tube_transfer")
    workflow.add_thread(source_journey, is_start=True)
    workflow.add_thread(target_journey)
    workflow.register_auto_spawn(target_journey)

    event_bus = EventBus()
    builder = SdkToSystemBuilder(
        name="tube_transfer_system", description="", labwares=[source, target], resources_registry=registry,
        system_map=system_map, workflows=[workflow], event_bus=event_bus, config=OrcaConfig(),
        ops_history_store=memory_ops_store(), variable_store=memory_variable_store(),
        labware_catalog=bundled_labware_catalog(), labware_service=memory_labware_service(),
        unsaved_positions=memory_unsaved_positions(),
    )
    await builder.bind_labwares()
    runtime = await memory_runtime(builder.get_system(), event_bus=event_bus)
    await runtime.start()
    try:
        submission = await runtime.submit(workflow, mode=WorkflowRunMode.CHECK_RUN)

        def statuses() -> dict[str, str]:
            return {t.name: t.status for t in runtime.list_threads(submission.execution_id)}

        await wait_until(
            lambda: bool(statuses()) and all(s in _FINAL for s in statuses().values()),
            timeout=60.0, message="the run never ended",
        )
        assert set(statuses().values()) == {"COMPLETED"}, statuses()

        threads = runtime.list_threads(submission.execution_id)
        [source_id] = [t.labware_id for t in threads if t.labware_template_name == "source" and t.labware_id]
        [target_id] = [t.labware_id for t in threads if t.labware_template_name == "target" and t.labware_id]
        assert (await runtime.labware.get_well_volumes(source_id)).volumes == {TROUGH_WELL_ID: 1300.0}
        assert (await runtime.labware.get_well_volumes(target_id)).volumes == {TROUGH_WELL_ID: 300.0}
    finally:
        await runtime.shutdown(confirm=True)
