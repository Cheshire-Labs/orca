"""A thread that owns a method whose action does not take its plate pauses instead of deadlocking.

Plate `sample` owns `read_method`. Its action `read` takes only plate `assay`. The sample has nothing to do
there: moved onto the reader, it would hold a site the assay needs, and the assay would wait for it. So the
sample pauses at CO_LABWARE_LOST naming its plate and the action. It stays for such an action only when its
plate already sits on the action's device and the device still has a site for every plate the action takes.
"""

import asyncio
from collections.abc import AsyncGenerator

import pytest

import orca.orca as orca
from orca.config import OrcaConfig
from orca.events.event_bus import EventBus
from orca.modes.run_modes import WorkflowRunMode
from orca.resource_models.resource_pool import ResourcePool
from orca.runtime.status_models import ThreadSnapshot
from orca.runtime.system_runtime import ExecutionState, SystemRuntime
from orca.sdk.system import ResourceRegistry, SystemMap
from orca.system.SdkToSystemBuilder import SdkToSystemBuilder
from orca.workflow_models.action_context import ActionContext
from orca.workflow_models.action_template import ActionTemplate
from orca.workflow_models.method_context import MethodContext
from orca.workflow_models.method_template import IMethodTemplate
from orca.workflow_models.status_enums import PauseSite
from orca.workflow_models.thread_context import ThreadContext
from orca.workflow_models.workflow_context import WorkflowContext
from tests.labware_catalog import bundled_labware_catalog
from tests.memory_activity import (
    memory_labware_service,
    memory_ops_store,
    memory_runtime,
    memory_unsaved_positions,
    memory_variable_store,
)
from tests.mock import UniversalMockDevice
from tests.test_helpers import (
    create_test_plate_template,
    create_test_transporter,
    wait_for_runtime_condition,
    wire_system_map,
)


async def _a_sample_that_owns_a_read_of_the_assay(steps: list[str], other_sites: int = 1) -> tuple[SystemRuntime, str]:
    """Steps name the method's actions: `combine` (sample and assay, two-site reader), `read` (assay, reader),
    `read_other` (assay, the other device), `warm_other` (sample, the other device)."""
    reader = UniversalMockDevice("reader", site_names=["site-1", "site-2"])
    other = UniversalMockDevice("other", site_names=[f"site-{i}" for i in range(1, other_sites + 1)])
    transporter = create_test_transporter("robot1", ["reader", "other", "pad1", "pad2"])
    sample = create_test_plate_template("sample")
    assay = create_test_plate_template("assay")
    registry = ResourceRegistry()
    registry.add_resource(reader)
    registry.add_resource(other)
    registry.add_resource(transporter)
    readers = ResourcePool("reader", [reader])
    others = ResourcePool("other", [other])
    registry.add_resource_pool(readers)
    registry.add_resource_pool(others)
    system_map = SystemMap(registry)
    await wire_system_map(system_map, devices={"reader": reader, "other": other}, pads=["pad1", "pad2"])

    @orca.action(device=readers, inputs=[sample, assay])
    async def combine(ctx: ActionContext) -> None:
        await ctx.device().shake(duration=1, speed=100)

    @orca.action(device=readers, inputs=[assay])
    async def read(ctx: ActionContext) -> None:
        await ctx.device().shake(duration=1, speed=200)

    @orca.action(device=others, inputs=[assay])
    async def read_other(ctx: ActionContext) -> None:
        await ctx.device().shake(duration=1, speed=300)

    @orca.action(device=others, inputs=[sample])
    async def warm_other(ctx: ActionContext) -> None:
        await ctx.device().shake(duration=1, speed=400)

    actions: dict[str, ActionTemplate] = {
        "combine": combine, "read": read, "read_other": read_other, "warm_other": warm_other,
    }

    @orca.method
    async def read_method(ctx: MethodContext) -> AsyncGenerator[ActionTemplate, None]:
        for step in steps:
            yield actions[step]

    pad1 = system_map.get_location("pad1")
    pad2 = system_map.get_location("pad2")

    @orca.thread(labware=sample, start=pad1, end=pad1)
    async def sample_journey(ctx: ThreadContext) -> AsyncGenerator[IMethodTemplate, None]:
        yield read_method

    @orca.thread(labware=assay, start=pad2, end=pad2)
    async def assay_journey(ctx: ThreadContext) -> AsyncGenerator[IMethodTemplate, None]:
        yield orca.join(allows=[read_method])

    @orca.workflow(name="sample_owns_the_read")
    def workflow(wf: WorkflowContext) -> None:
        wf.start(sample_journey)
        wf.thread(assay_journey)

    event_bus = EventBus()
    builder = SdkToSystemBuilder(
        name="sample_owns_the_read", description="", labwares=[sample, assay], resources_registry=registry,
        system_map=system_map, workflows=[workflow], event_bus=event_bus, config=OrcaConfig(),
        ops_history_store=memory_ops_store(), variable_store=memory_variable_store(),
        labware_catalog=bundled_labware_catalog(),
        labware_service=memory_labware_service(), unsaved_positions=memory_unsaved_positions(),
    )
    await builder.bind_labwares()
    runtime = await memory_runtime(builder.get_system(), event_bus=event_bus)
    await runtime.start()
    submission = await runtime.submit(workflow, mode=WorkflowRunMode.CHECK_RUN)
    return runtime, submission.execution_id


def _sample(runtime: SystemRuntime, execution_id: str) -> list[ThreadSnapshot]:
    return [t for t in runtime.get_execution_detail(execution_id).threads if t.name.startswith("sample")]


async def _the_sample_pauses_at_the_action(runtime: SystemRuntime, execution_id: str, action: str) -> None:
    await wait_for_runtime_condition(
        runtime,
        lambda: bool(_sample(runtime, execution_id)) and _sample(runtime, execution_id)[0].pause_reason == "error",
        timeout=10.0, message="the sample to pause for an action that does not take it",
    )
    [sample] = _sample(runtime, execution_id)

    assert sample.pause_site == PauseSite.CO_LABWARE_LOST, sample
    assert sample.honoured_decisions == ("ABORT_ACTION", "ABORT_THREAD"), sample
    message = sample.last_error or ""
    assert "'sample'" in message and f"'{action}'" in message and "'read_method'" in message, message


async def test_the_owner_pauses_naming_its_plate_and_the_action() -> None:
    runtime, execution_id = await _a_sample_that_owns_a_read_of_the_assay(["read"])
    try:
        await _the_sample_pauses_at_the_action(runtime, execution_id, "read")
    finally:
        await runtime.shutdown()


@pytest.mark.slow
@pytest.mark.timeout(120)
async def test_a_later_action_on_the_device_the_owner_sits_on_still_runs() -> None:
    runtime, execution_id = await _a_sample_that_owns_a_read_of_the_assay(["combine", "read"])
    try:
        final = await asyncio.wait_for(runtime.wait(execution_id), timeout=10.0)

        assert final.status is ExecutionState.COMPLETED, final
    finally:
        await runtime.shutdown()


async def test_a_later_action_on_another_one_site_device_pauses_instead_of_hanging() -> None:
    runtime, execution_id = await _a_sample_that_owns_a_read_of_the_assay(["combine", "read_other"], other_sites=1)
    try:
        await _the_sample_pauses_at_the_action(runtime, execution_id, "read_other")
    finally:
        await runtime.shutdown()


async def test_a_later_action_on_another_two_site_device_pauses_rather_than_carry_the_owner_there() -> None:
    runtime, execution_id = await _a_sample_that_owns_a_read_of_the_assay(["combine", "read_other"], other_sites=2)
    try:
        await _the_sample_pauses_at_the_action(runtime, execution_id, "read_other")
    finally:
        await runtime.shutdown()


async def test_a_later_action_on_the_one_site_device_the_owner_fills_pauses() -> None:
    runtime, execution_id = await _a_sample_that_owns_a_read_of_the_assay(["warm_other", "read_other"], other_sites=1)
    try:
        await _the_sample_pauses_at_the_action(runtime, execution_id, "read_other")
    finally:
        await runtime.shutdown()
