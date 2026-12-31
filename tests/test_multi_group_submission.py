"""T6c: multi-group submissions produce N independent lineages.

One submission with 3 LabwareGroups should spawn 3 entry threads (one per
group), each tagged with its group_id + submission_id. The group-aware
registry keys slots by (template, group_id, submission_id), so receiver
threads spawned reactively stay scoped to their originating group.
"""

from orca.config import OrcaConfig
from collections.abc import AsyncGenerator
from uuid import uuid4

import orca.orca as orca
from orca.resource_models.resource_pool import ResourcePool
from orca.workflow_models.labware_group import LabwareGroup, LabwareGroupMember
from orca.sdk.events import EventBus
from orca.sdk.system import ResourceRegistry, SystemMap
from orca.sdk.workflow import MethodTemplate, ThreadTemplate, WorkflowTemplate
from orca.system.SdkToSystemBuilder import SdkToSystemBuilder
from orca.system.system_interface import ISystem
from orca.modes.run_modes import WorkflowRunMode
from orca.spawn import BACK_TO_START
from orca.workflow_models.action_context import ActionContext
from orca.workflow_models.action_template import ActionTemplate
from orca.workflow_models.method_context import MethodContext
from orca.workflow_models.thread_context import ThreadContext
from tests.test_helpers import (
    create_test_device,
    create_test_plate_template,
    create_test_transporter,
    wait_until,
    wire_system_map,
)
from tests.memory_activity import memory_ops_store, memory_runtime, memory_variable_store
from tests.memory_activity import memory_unsaved_positions
from tests.labware_catalog import bundled_labware_catalog
from tests.memory_activity import memory_labware_service


_PADS = ("pad1", "pad2", "pad3")


async def _build_simple_system() -> tuple[ISystem, WorkflowTemplate]:
    device = create_test_device("shaker1")
    transporter = create_test_transporter("robot1", ["shaker1", *_PADS])
    plate = create_test_plate_template("sample_journey")

    registry = ResourceRegistry()
    registry.add_resource(device)
    registry.add_resource(transporter)
    pool = ResourcePool("shaker1", [device])
    registry.add_resource_pool(pool)

    system_map = SystemMap(registry)
    await wire_system_map(
        system_map, devices={"shaker1": device}, pads=list(_PADS),
    )

    @orca.action(device=pool, inputs=[plate])
    async def shake_action(ctx: ActionContext) -> None:
        await ctx.device().shake(duration=1, speed=500)

    async def _method_gen(ctx: MethodContext) -> AsyncGenerator[ActionTemplate, None]:
        yield shake_action
    method = MethodTemplate("shake", func=_method_gen)

    pads = [system_map.get_location(name) for name in _PADS]

    async def _thread_gen(ctx: ThreadContext) -> AsyncGenerator[MethodTemplate, None]:
        yield method
    thread = ThreadTemplate(
        labware_template=plate, start=pads, end=BACK_TO_START, func=_thread_gen,
    )

    workflow = WorkflowTemplate("mg_workflow")
    workflow.add_thread(thread, is_start=True)

    event_bus = EventBus()
    builder = SdkToSystemBuilder(
        name="mg_system", description="",
        labwares=[plate], resources_registry=registry, system_map=system_map,
        workflows=[workflow], event_bus=event_bus, config=OrcaConfig(), ops_history_store=memory_ops_store(), variable_store=memory_variable_store(),
        labware_catalog=bundled_labware_catalog(),
        labware_service=memory_labware_service(),
        unsaved_positions=memory_unsaved_positions(),
    )
    await builder.bind_labwares()
    return builder.get_system(), workflow


async def test_three_groups_spawn_three_entry_threads_with_distinct_ids() -> None:
    """Submitting 3 groups produces 3 entry-thread instances, each tagged
    with its group_id and the shared submission_id.
    """
    system, workflow = await _build_simple_system()
    runtime = await memory_runtime(system)
    await runtime.start()

    groups = tuple(
        LabwareGroup(
            id=str(uuid4()),
            members=(LabwareGroupMember(thread_template_name="sample_journey"),),
        )
        for _ in range(3)
    )
    submission = await runtime.submit(workflow, groups=groups, mode=WorkflowRunMode.CHECK_RUN)

    await wait_until(
        lambda: runtime._executions[submission.execution_id].executing_workflow is not None,
        timeout=10.0,
    )

    execution = runtime._executions[submission.execution_id]
    assert execution.executing_workflow is not None
    threads = execution.executing_workflow.threads
    assert len(threads) == 3, (
        f"Expected 3 entry threads (one per group); got {len(threads)}"
    )

    group_ids_seen = {t.thread_instance.group_id for t in threads}
    expected_group_ids = {g.id for g in groups}
    assert group_ids_seen == expected_group_ids

    for t in threads:
        assert t.thread_instance.submission_id == submission.id

    await runtime.shutdown()
