"""A run's reservation list holds what its own threads hold. A hold no run owns is listed once, under no run."""
import asyncio
from typing import AsyncGenerator

import pytest

import orca.orca as orca
from orca.config import OrcaConfig
from orca.modes.run_modes import WorkflowRunMode
from orca.operations.runtime_read_models import ListReservationsRequest
from orca.operations.runtime_reads import ListReservationsOperation
from orca.resource_models.resource_pool import ResourcePool
from orca.sdk.events import EventBus
from orca.sdk.system import ResourceRegistry, SystemMap
from orca.sdk.workflow import WorkflowTemplate
from orca.system.SdkToSystemBuilder import SdkToSystemBuilder
from orca.system.reservation_manager.location_reservation import ReservationPriority
from orca.workflow_models.action_context import ActionContext
from orca.workflow_models.action_template import ActionTemplate
from orca.workflow_models.method_context import MethodContext
from orca.workflow_models.method_template import IMethodTemplate
from orca.workflow_models.thread_context import ThreadContext
from tests.labware_catalog import bundled_labware_catalog
from tests.memory_activity import (
    memory_labware_service,
    memory_ops_store,
    memory_runtime,
    memory_unsaved_positions,
    memory_variable_store,
)
from tests.mock import UniversalMockDevice
from tests.runtime.test_resident_serves_a_second_execution import _build_resident_system
from tests.test_helpers import create_test_plate_template, create_test_transporter, run_to_quiescence, wire_system_map


def _workflow_holding(shaker: ResourcePool, pad_name: str, system_map: SystemMap, holding: asyncio.Event, name: str) -> WorkflowTemplate:
    plate = create_test_plate_template(f"plate_{name}")

    @orca.action(device=shaker, inputs=[plate])
    async def hold(ctx: ActionContext) -> None:
        holding.set()
        await asyncio.Event().wait()

    @orca.method(name=f"held_{name}")
    async def held(ctx: MethodContext) -> AsyncGenerator[ActionTemplate, None]:
        yield hold

    pad = system_map.get_location(pad_name)

    @orca.thread(labware=plate, start=pad, end=pad, name=f"journey_{name}")
    async def journey(ctx: ThreadContext) -> AsyncGenerator[IMethodTemplate, None]:
        yield held

    workflow = WorkflowTemplate(name)
    workflow.add_thread(journey, is_start=True)
    return workflow


@pytest.mark.asyncio
async def test_each_hold_is_listed_once_under_the_run_that_owns_it_or_under_no_run() -> None:
    devices = {name: UniversalMockDevice(name) for name in ("shaker_1", "shaker_2")}
    registry = ResourceRegistry()
    pools: dict[str, ResourcePool] = {}
    for name, device in devices.items():
        registry.add_resource(device)
        pools[name] = ResourcePool(name, [device])
        registry.add_resource_pool(pools[name])
    registry.add_resource(create_test_transporter("robot1", ["shaker_1", "shaker_2", "pad1", "pad2"]))
    system_map = SystemMap(registry)
    await wire_system_map(system_map, devices=devices, pads=["pad1", "pad2"])
    first_holds, second_holds = asyncio.Event(), asyncio.Event()
    first = _workflow_holding(pools["shaker_1"], "pad1", system_map, first_holds, "first")
    second = _workflow_holding(pools["shaker_2"], "pad2", system_map, second_holds, "second")
    event_bus = EventBus()
    builder = SdkToSystemBuilder(
        name="test_system", description="", labwares=[t.labware_template for w in (first, second) for t in w.thread_templates],
        resources_registry=registry, system_map=system_map, workflows=[first, second], event_bus=event_bus,
        config=OrcaConfig(), ops_history_store=memory_ops_store(), variable_store=memory_variable_store(),
        labware_catalog=bundled_labware_catalog(), labware_service=memory_labware_service(),
        unsaved_positions=memory_unsaved_positions(),
    )
    await builder.bind_labwares()
    runtime = await memory_runtime(builder.get_system(), event_bus=event_bus)
    await runtime.start()
    try:
        run_1 = (await runtime.submit(first, mode=WorkflowRunMode.CHECK_RUN)).execution_id
        run_2 = (await runtime.submit(second, mode=WorkflowRunMode.CHECK_RUN)).execution_id
        await asyncio.wait_for(asyncio.gather(first_holds.wait(), second_holds.wait()), timeout=30)

        held_by_1 = {r.position_id for r in runtime.list_reservations(run_1)}
        held_by_2 = {r.position_id for r in runtime.list_reservations(run_2)}

        assert "shaker_1" in held_by_1 and "shaker_2" not in held_by_1
        assert "shaker_2" in held_by_2 and "shaker_1" not in held_by_2

        system = builder.get_system()
        hand_move = await system.position_claims.try_acquire_placement_reservation(
            "operator-move-1", system.labwares[0], system_map.get_location("pad1"), priority=ReservationPriority.ORDINARY,
        )
        assert hand_move is not None

        no_run = runtime.reservations_of_no_run()
        assert [(r.position_id, r.thread_id, r.execution_id) for r in no_run] == [("pad1", None, None)]
        assert "pad1" not in {r.position_id for r in (*runtime.list_reservations(run_1), *runtime.list_reservations(run_2))}

        rows = (await ListReservationsOperation(runtime).run(ListReservationsRequest())).root
        assert sorted(r.reservation_id for r in rows) == sorted({r.reservation_id for r in rows})
        owner = {r.position_id: r.execution_id for r in rows}
        assert (owner["shaker_1"], owner["shaker_2"], owner["pad1"]) == (run_1, run_2, None)
    finally:
        await runtime.shutdown(confirm=True)


@pytest.mark.positions_bound_by_the_build
@pytest.mark.asyncio
async def test_a_reused_residents_hold_is_listed_once_under_the_latest_run_that_has_it() -> None:
    build = await _build_resident_system()
    runtime = await memory_runtime(build.system, event_bus=build.event_bus)
    template = build.system.get_workflow_template("resident_wf")
    await runtime.start()
    try:
        run_1 = (await runtime.submit(template, mode=WorkflowRunMode.CHECK_RUN)).execution_id
        await run_to_quiescence(runtime, run_1, timeout=60.0)
        run_2 = (await runtime.submit(template, mode=WorkflowRunMode.CHECK_RUN)).execution_id
        await run_to_quiescence(runtime, run_2, timeout=60.0)
        resident = next(t for t in runtime.list_threads(run_2) if t.name.startswith("reservoir-"))
        assert resident.id in {t.id for t in runtime.list_threads(run_1)}, "both runs must hold the one resident thread id"

        hold = await build.system.position_claims.try_acquire_placement_reservation(
            resident.id, build.system.labwares[0], build.system.system_map.get_location("pad"),
            priority=ReservationPriority.ORDINARY,
        )
        assert hold is not None

        rows = (await ListReservationsOperation(runtime).run(ListReservationsRequest())).root
        assert [(r.position_id, r.execution_id) for r in rows] == [("pad", run_2)]
        assert runtime.list_reservations(run_1) == []
        with pytest.raises(KeyError):
            runtime.cancel_reservation(run_1, hold.id)
        runtime.cancel_reservation(run_2, hold.id)
        assert (await ListReservationsOperation(runtime).run(ListReservationsRequest())).root == []
    finally:
        await runtime.shutdown(confirm=True)
