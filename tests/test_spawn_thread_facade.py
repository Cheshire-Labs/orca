"""Tests for ThreadFacade.spawn_thread / SystemRuntime.spawn_thread_in_execution.

An operator spawns a thread from a named template into a running execution.
These tests drive the facade directly.
"""

from orca.config import OrcaConfig
import asyncio
from collections.abc import AsyncGenerator
from typing import Any

import pytest

import orca.orca as orca
from orca.events.event_bus import EventBus
from orca.runtime.danger import ConfirmationRequired
from orca.resource_models.labware import LabwareInstance
from orca.runtime.labware_service import LabwareService
from orca.runtime.labware_store import InMemoryLabwareStore
from orca.runtime.system_runtime import SystemRuntime
from orca.system.SdkToSystemBuilder import SdkToSystemBuilder
from orca.sdk.system import SystemMap
from orca.resource_models.resource_registry import ResourceRegistry
from orca.modes.run_modes import WorkflowRunMode
from orca.workflow_models.action_context import ActionContext
from orca.workflow_models.action_template import ActionTemplate
from orca.workflow_models.method_context import MethodContext
from orca.workflow_models.method_template import IMethodTemplate
from orca.workflow_models.thread_context import ThreadContext
from orca.workflow_models.workflow_context import WorkflowContext
from tests.mock import UniversalMockDevice
from tests.test_helpers import (
    execution_outcome,
    create_test_plate_template,
    create_test_transporter,
    wait_until,
    wire_system_map,
)
from tests.memory_activity import memory_ops_store, memory_runtime, memory_variable_store
from tests.memory_activity import memory_unsaved_positions
from tests.labware_catalog import bundled_labware_catalog
from tests.memory_activity import memory_labware_service
from orca.runtime.routed_move import RoutedMove
from orca.system.plate_routes import PlateRoutes
from orca.runtime.system_event_bus import SystemEventBus


async def _build_spawn_system() -> tuple[SystemRuntime, Any, str]:
    dev = UniversalMockDevice("shaker1")
    transporter = create_test_transporter("robot1", ["shaker1", "pad1", "pad2"])
    plate_main = create_test_plate_template("plate_main")
    plate_spawned = create_test_plate_template("plate_spawned")

    registry = ResourceRegistry()
    registry.add_resource(dev)
    registry.add_resource(transporter)
    from orca.resource_models.resource_pool import ResourcePool
    pool = ResourcePool("shaker1", [dev])
    registry.add_resource_pool(pool)
    system_map = SystemMap(registry)
    await wire_system_map(system_map, devices={"shaker1": dev}, pads=["pad1", "pad2"])

    @orca.action(device=pool, inputs=[plate_main])
    async def main_action(ctx: ActionContext) -> None:
        await ctx.device().shake(duration=1, speed=500)

    @orca.action(device=pool, inputs=[plate_spawned])
    async def spawned_action(ctx: ActionContext) -> None:
        await ctx.device().shake(duration=1, speed=500)

    @orca.method
    async def main_method(ctx: MethodContext) -> AsyncGenerator[ActionTemplate, None]:
        yield main_action

    @orca.method
    async def spawned_method(ctx: MethodContext) -> AsyncGenerator[ActionTemplate, None]:
        yield spawned_action

    pad1 = system_map.get_location("pad1")
    pad2 = system_map.get_location("pad2")

    @orca.thread(labware=plate_main, start=pad1, end=pad1)
    async def main_thread(ctx: ThreadContext) -> AsyncGenerator[IMethodTemplate, None]:
        yield main_method

    @orca.thread(labware=plate_spawned, start=pad2, end=pad2)
    async def spawned_thread(ctx: ThreadContext) -> AsyncGenerator[IMethodTemplate, None]:
        yield spawned_method

    @orca.workflow(name="spawn_test_workflow")
    def workflow(wf: WorkflowContext) -> None:
        wf.start(main_thread)
        wf.thread(spawned_thread)

    event_bus = EventBus()
    builder = SdkToSystemBuilder(
        name="spawn_test_system", description="",
        labwares=[plate_main, plate_spawned],
        resources_registry=registry,
        system_map=system_map,
        workflows=[workflow],
        event_bus=event_bus, config=OrcaConfig(), ops_history_store=memory_ops_store(), variable_store=memory_variable_store(),
        labware_catalog=bundled_labware_catalog(),
        labware_service=memory_labware_service(),
        unsaved_positions=memory_unsaved_positions(),
    )
    await builder.bind_labwares()
    system = builder.get_system()
    runtime = await memory_runtime(system, event_bus=event_bus)
    return runtime, workflow, "spawned_thread"


@pytest.mark.asyncio
@pytest.mark.slow
@pytest.mark.timeout(120)
async def test_spawn_thread_creates_and_starts_thread() -> None:
    """spawn_thread adds a new executing thread that runs to completion."""
    runtime, workflow, template_name = await _build_spawn_system()
    await runtime.start()

    submission = await runtime.submit(workflow, mode=WorkflowRunMode.CHECK_RUN)
    execution_id = submission.execution_id
    await wait_until(lambda: len(runtime.list_threads(execution_id)) >= 1, timeout=15.0)

    before = {t.id for t in runtime.list_threads(execution_id)}
    snap = await runtime.threads.spawn_thread(
        execution_id, template_name, confirm=True,
    )
    assert snap.id not in before, "spawn_thread must return a fresh thread id"

    after = {t.id for t in runtime.list_threads(execution_id)}
    assert snap.id in after, "spawned thread must appear in list_threads"

    await execution_outcome(runtime, submission, timeout=15.0)
    await runtime.shutdown()


@pytest.mark.asyncio
@pytest.mark.slow
@pytest.mark.timeout(120)
async def test_spawn_thread_finds_the_template_by_its_labware_name() -> None:
    runtime, workflow, _function_name = await _build_spawn_system()
    await runtime.start()

    submission = await runtime.submit(workflow, mode=WorkflowRunMode.CHECK_RUN)
    await wait_until(lambda: len(runtime.list_threads(submission.execution_id)) >= 1, timeout=15.0)
    snap = await runtime.threads.spawn_thread(submission.execution_id, "plate_spawned", confirm=True)

    assert snap.name.startswith("plate_spawned")
    await execution_outcome(runtime, submission, timeout=15.0)
    await runtime.shutdown()


@pytest.mark.asyncio
async def test_spawn_thread_requires_confirm() -> None:
    """spawn_thread refuses without confirm=True, raising ConfirmationRequired."""
    runtime, workflow, template_name = await _build_spawn_system()
    await runtime.start()

    submission = await runtime.submit(workflow, mode=WorkflowRunMode.CHECK_RUN)
    await wait_until(lambda: len(runtime.list_threads(submission.execution_id)) >= 1, timeout=10.0)

    with pytest.raises(ConfirmationRequired):
        await runtime.threads.spawn_thread(
            submission.execution_id, template_name,
        )
    await runtime.shutdown()


@pytest.mark.asyncio
async def test_spawn_thread_unknown_template_raises_keyerror() -> None:
    """Unknown template name -> KeyError (surfaced as 404 at the HTTP edge)."""
    runtime, workflow, _ = await _build_spawn_system()
    await runtime.start()

    submission = await runtime.submit(workflow, mode=WorkflowRunMode.CHECK_RUN)
    await wait_until(lambda: len(runtime.list_threads(submission.execution_id)) >= 1, timeout=10.0)

    with pytest.raises(KeyError):
        await runtime.threads.spawn_thread(
            submission.execution_id, "no_such_template", confirm=True,
        )
    await runtime.shutdown()


@pytest.mark.asyncio
async def test_spawn_thread_unknown_execution_raises_keyerror() -> None:
    runtime, _, template_name = await _build_spawn_system()
    await runtime.start()

    with pytest.raises(KeyError):
        await runtime.threads.spawn_thread(
            "no-such-execution", template_name, confirm=True,
        )
    await runtime.shutdown()


@pytest.mark.asyncio
async def test_spawn_thread_rejects_wrong_type_labware() -> None:
    """Passing a labware_id whose template doesn't match the thread
    template's expected labware_template raises ValueError.

    The recovery path is where operators are most likely to grab the
    wrong labware id (e.g. pinning a tip rack to a sample-plate thread).
    The ValueError stops the mix-up before the wrong-typed instance
    reaches action dispatch."""
    runtime, workflow, template_name = await _build_spawn_system()
    # Reset the labware service explicitly so register() persists and
    # spawn_thread can look the instance up by id.
    runtime._labware_service = LabwareService(InMemoryLabwareStore())
    from orca.runtime.facades.labware import LabwareFacade
    runtime._labware = LabwareFacade(
        runtime.system, runtime._labware_service, runtime,
        RoutedMove(runtime.system, SystemEventBus(), runtime.operator_sim_pacer, PlateRoutes(runtime.system.system_map)),
    )
    await runtime.start()

    submission = await runtime.submit(workflow, mode=WorkflowRunMode.CHECK_RUN)
    execution_id = submission.execution_id
    await wait_until(lambda: len(runtime.list_threads(execution_id)) >= 1, timeout=10.0)

    # Register a labware of the WRONG template for the `spawned_thread`
    # target (spawned_thread expects plate_spawned; we register one of
    # plate_main instead).
    snap = await runtime.labware.register(
        template_name="plate_main",
        barcode="MISPICK",
        confirm=True,
    )

    with pytest.raises(ValueError, match="incompatible"):
        await runtime.threads.spawn_thread(
            execution_id, template_name,
            labware_id=snap.id,
            confirm=True,
        )
    await runtime.shutdown()


@pytest.mark.asyncio
@pytest.mark.slow
@pytest.mark.timeout(120)
async def test_spawn_thread_takes_a_labware_whose_template_has_the_same_name_as_the_threads() -> None:
    """A second workflow file that declares the same labware name holds another template object of that name."""
    runtime, workflow, template_name = await _build_spawn_system()
    runtime._labware_service = LabwareService(InMemoryLabwareStore())
    from orca.runtime.facades.labware import LabwareFacade
    runtime._labware = LabwareFacade(
        runtime.system, runtime._labware_service, runtime,
        RoutedMove(runtime.system, SystemEventBus(), runtime.operator_sim_pacer, PlateRoutes(runtime.system.system_map)),
    )
    same_name = create_test_plate_template("plate_spawned")
    await same_name.bind_catalog(runtime.system.labware_catalog)
    runtime.system.add_labware_template(same_name)
    await runtime.start()
    submission = await runtime.submit(workflow, mode=WorkflowRunMode.CHECK_RUN)
    await wait_until(lambda: len(runtime.list_threads(submission.execution_id)) >= 1, timeout=10.0)
    plate = await runtime.labware.register(template_name="plate_spawned", confirm=True)

    snap = await runtime.threads.spawn_thread(submission.execution_id, template_name, labware_id=plate.id, confirm=True)

    assert snap.labware_id == plate.id
    await runtime.shutdown()


@pytest.mark.asyncio
@pytest.mark.slow
@pytest.mark.timeout(120)
async def test_spawn_thread_refuses_a_stored_labware_that_carries_no_template() -> None:
    """A database store returns a copy with the template's name and no template. A thread never starts on one."""
    runtime, workflow, template_name = await _build_spawn_system()
    store = InMemoryLabwareStore()
    runtime._labware_service = LabwareService(store)
    await runtime.start()
    submission = await runtime.submit(workflow, mode=WorkflowRunMode.CHECK_RUN)
    await wait_until(lambda: len(runtime.list_threads(submission.execution_id)) >= 1, timeout=10.0)
    stored_copy = LabwareInstance(template_name="plate_spawned", labware_type="plate")
    await store.register(stored_copy)

    with pytest.raises(ValueError, match="without its template") as refused:
        await runtime.threads.spawn_thread(submission.execution_id, template_name, labware_id=stored_copy.id, confirm=True)
    assert "incompatible" not in str(refused.value)
    await runtime.shutdown()
