"""Tests for Event System Redesign + Sinks.

Integration tests defining the SystemRuntime event API:
event_bus wiring, sinks, system-scoped plugin delivery,
concurrent-workflow isolation, and entity resolution.
"""

import pytest
from orca.config import OrcaConfig
import json
import logging
from collections.abc import AsyncGenerator

import orca.orca as orca
from orca.events.event_bus import EventBus
from orca.events.execution_context import (
    ThreadExecutionContext,
    WorkflowExecutionContext,
)
from orca.plugins.base import OrcaPlugin
from orca.resource_models.resource_pool import ResourcePool
from orca.events.runtime_event import RuntimeEvent
from orca.runtime.sinks import CollectorSink, LogSink
from orca.system.SdkToSystemBuilder import SdkToSystemBuilder
from orca.sdk.system import ResourceRegistry, SystemMap
from orca.sdk.workflow import WorkflowTemplate
from orca.system.system_interface import ISystem
from orca.workflow_models.action_context import ActionContext
from orca.workflow_models.action_template import ActionTemplate
from orca.workflow_models.method_context import MethodContext
from orca.workflow_models.method_template import IMethodTemplate
from orca.workflow_models.thread_context import ThreadContext
from orca.modes.run_modes import WorkflowRunMode
from tests.thread_recorder import ThreadRecorder
from tests.test_helpers import (
    execution_outcome,
    create_test_device,
    create_test_plate_template,
    create_test_transporter,
    wire_system_map,
)
from tests.memory_activity import memory_ops_store, memory_runtime, memory_variable_store
from tests.memory_activity import memory_unsaved_positions
from tests.labware_catalog import bundled_labware_catalog
from tests.memory_activity import memory_labware_service


async def _build_simple_system_with_event_bus() -> tuple[ISystem, WorkflowTemplate, EventBus]:
    """Build a minimal sim system and return (system, workflow, event_bus)."""
    device = create_test_device("shaker1")
    transporter = create_test_transporter("robot1", ["shaker1", "pad1"])
    plate = create_test_plate_template("plate_96")

    registry = ResourceRegistry()
    registry.add_resource(device)
    registry.add_resource(transporter)

    pool = ResourcePool("shaker1", [device])
    registry.add_resource_pool(pool)

    system_map = SystemMap(registry)
    await wire_system_map(system_map, devices={"shaker1": device}, pads=["pad1"])

    @orca.action(device=pool, inputs=[plate])
    async def shake_action(ctx: ActionContext) -> None:
        await ctx.device().shake(duration=1, speed=500)

    @orca.method
    async def shake_method(ctx: MethodContext) -> AsyncGenerator[ActionTemplate, None]:
        del ctx
        yield shake_action

    pad_loc = system_map.get_location("pad1")

    @orca.thread(labware=plate, start=pad_loc, end=pad_loc)
    async def plate_thread(ctx: ThreadContext) -> AsyncGenerator[IMethodTemplate, None]:
        del ctx
        yield shake_method

    workflow = WorkflowTemplate("simple_workflow")
    workflow.add_thread(plate_thread, is_start=True)

    event_bus = EventBus()
    builder = SdkToSystemBuilder(
        name="test_system",
        description="",
        labwares=[plate],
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
    return system, workflow, event_bus


async def _build_concurrent_system_with_event_bus() -> tuple[ISystem, WorkflowTemplate, WorkflowTemplate, EventBus]:
    """Build a sim system with two pads so two workflows can run concurrently."""
    device = create_test_device("shaker1")
    transporter = create_test_transporter("robot1", ["shaker1", "pad1", "pad2"])
    plate1 = create_test_plate_template("plate_96")
    plate2 = create_test_plate_template("plate_97")

    registry = ResourceRegistry()
    registry.add_resource(device)
    registry.add_resource(transporter)

    pool = ResourcePool("shaker1", [device])
    registry.add_resource_pool(pool)

    system_map = SystemMap(registry)
    await wire_system_map(system_map, devices={"shaker1": device}, pads=["pad1", "pad2"])

    @orca.action(device=pool, inputs=[plate1])
    async def shake_action1(ctx: ActionContext) -> None:
        await ctx.device().shake(duration=1, speed=500)

    @orca.action(device=pool, inputs=[plate2])
    async def shake_action2(ctx: ActionContext) -> None:
        await ctx.device().shake(duration=1, speed=500)

    @orca.method
    async def shake_method_1(ctx: MethodContext) -> AsyncGenerator[ActionTemplate, None]:
        del ctx
        yield shake_action1

    @orca.method
    async def shake_method_2(ctx: MethodContext) -> AsyncGenerator[ActionTemplate, None]:
        del ctx
        yield shake_action2

    pad1_loc = system_map.get_location("pad1")
    pad2_loc = system_map.get_location("pad2")

    @orca.thread(labware=plate1, start=pad1_loc, end=pad1_loc)
    async def thread1(ctx: ThreadContext) -> AsyncGenerator[IMethodTemplate, None]:
        del ctx
        yield shake_method_1

    @orca.thread(labware=plate2, start=pad2_loc, end=pad2_loc)
    async def thread2(ctx: ThreadContext) -> AsyncGenerator[IMethodTemplate, None]:
        del ctx
        yield shake_method_2

    workflow1 = WorkflowTemplate("workflow_1")
    workflow1.add_thread(thread1, is_start=True)
    workflow2 = WorkflowTemplate("workflow_2")
    workflow2.add_thread(thread2, is_start=True)

    event_bus = EventBus()
    builder = SdkToSystemBuilder(
        name="test_system",
        description="",
        labwares=[plate1, plate2],
        resources_registry=registry,
        system_map=system_map,
        workflows=[workflow1, workflow2],
        event_bus=event_bus, config=OrcaConfig(), ops_history_store=memory_ops_store(), variable_store=memory_variable_store(),
        labware_catalog=bundled_labware_catalog(),
        labware_service=memory_labware_service(),
        unsaved_positions=memory_unsaved_positions(),
    )
    await builder.bind_labwares()
    system = builder.get_system()
    return system, workflow1, workflow2, event_bus


class TestSystemRuntimeEventWiring:
    """Integration tests defining the SystemRuntime event API contract."""

    @pytest.mark.slow
    @pytest.mark.timeout(120)
    async def test_collector_sink_captures_execution_events(self) -> None:
        """register_sink() wires a sink to the SystemEventBus.
        Events from workflow execution flow through to the sink."""
        system, workflow, event_bus = await _build_simple_system_with_event_bus()
        runtime = await memory_runtime(system, event_bus=event_bus)
        collector = CollectorSink()
        runtime.register_sink(collector)

        await runtime.start()
        submission = await runtime.submit(workflow, mode=WorkflowRunMode.CHECK_RUN)
        await execution_outcome(runtime, submission, timeout=30.0)
        await runtime.shutdown()

        assert len(collector.events) > 0
        assert all(isinstance(e, RuntimeEvent) for e in collector.events)
        # Bringing the devices up happens before the run exists, so it is recorded as the system's.
        run_events = [e for e in collector.events if e.execution_id != "_system"]
        assert run_events
        assert all(e.execution_id == submission.execution_id for e in run_events)

    @pytest.mark.slow
    @pytest.mark.timeout(120)
    async def test_unregister_sink_stops_delivery(self) -> None:
        """unregister_sink() detaches a sink so later events skip it, while a
        still-registered sink keeps receiving them."""
        system, workflow, event_bus = await _build_simple_system_with_event_bus()
        runtime = await memory_runtime(system, event_bus=event_bus)
        detached = CollectorSink()
        kept = CollectorSink()
        runtime.register_sink(detached)
        runtime.register_sink(kept)

        await runtime.start()
        first = await runtime.submit(workflow, mode=WorkflowRunMode.CHECK_RUN)
        await execution_outcome(runtime, first, timeout=30.0)

        assert len(detached.events) > 0
        runtime.unregister_sink(detached)
        count_at_detach = len(detached.events)

        second = await runtime.submit(workflow, mode=WorkflowRunMode.CHECK_RUN)
        await execution_outcome(runtime, second, timeout=30.0)
        await runtime.shutdown()

        assert any(e.execution_id == second.execution_id for e in kept.events)
        assert len(detached.events) == count_at_detach
        assert all(e.execution_id != second.execution_id for e in detached.events)

    @pytest.mark.slow
    @pytest.mark.timeout(120)
    async def test_terminal_execution_event_reaches_sink(self) -> None:
        """A registered sink must receive the terminal EXECUTION.{id}.COMPLETED
        event, not just the during-run THREAD/METHOD events. Regression for the
        forwarder unregistering the execution before _on_task_done emits."""
        system, workflow, event_bus = await _build_simple_system_with_event_bus()
        runtime = await memory_runtime(system, event_bus=event_bus)
        collector = CollectorSink()
        runtime.register_sink(collector)

        await runtime.start()
        submission = await runtime.submit(workflow, mode=WorkflowRunMode.CHECK_RUN)
        await execution_outcome(runtime, submission, timeout=30.0)
        await runtime.shutdown()

        names = [e.event_name for e in collector.events]
        assert f"EXECUTION.{submission.execution_id}.COMPLETED" in names, (
            f"terminal EXECUTION event missing from sink; got: {sorted(set(names))}"
        )
        assert f"SUBMISSION.{submission.id}.COMPLETED" in names

    @pytest.mark.slow
    @pytest.mark.timeout(120)
    async def test_a_runs_events_carry_its_execution_id(self) -> None:
        """Every event a run sends to a sink names the run's execution id."""
        system, workflow, event_bus = await _build_simple_system_with_event_bus()
        runtime = await memory_runtime(system, event_bus=event_bus)
        collector = CollectorSink()
        runtime.register_sink(collector)

        await runtime.start()
        submission = await runtime.submit(workflow, mode=WorkflowRunMode.CHECK_RUN)
        await execution_outcome(runtime, submission, timeout=30.0)
        await runtime.shutdown()

        thread_events = [e for e in collector.events if e.entity_type == "THREAD"]
        assert len(thread_events) > 0
        assert all(e.execution_id == submission.execution_id for e in thread_events)

    @pytest.mark.slow
    @pytest.mark.timeout(120)
    async def test_system_scoped_plugin_receives_events(self) -> None:
        """A plugin registered on the runtime sees thread events
        without being manually registered on the workflow."""
        system, workflow, event_bus = await _build_simple_system_with_event_bus()
        runtime = await memory_runtime(system, event_bus=event_bus)

        recorder = ThreadRecorder()
        runtime.register_plugin(recorder)

        await runtime.start()
        submission = await runtime.submit(workflow, mode=WorkflowRunMode.CHECK_RUN)
        await execution_outcome(runtime, submission, timeout=30.0)
        await runtime.shutdown()

        assert len(recorder.thread_names) > 0

    @pytest.mark.slow
    @pytest.mark.timeout(120)
    async def test_runtime_without_event_bus_still_works(self) -> None:
        """Backward compat: SystemRuntime works without event_bus param."""
        system, workflow, _ = await _build_simple_system_with_event_bus()
        runtime = await memory_runtime(system)

        await runtime.start()
        submission = await runtime.submit(workflow, mode=WorkflowRunMode.CHECK_RUN)
        status = await execution_outcome(runtime, submission, timeout=30.0)
        await runtime.shutdown()

        assert status.status == "completed"

    @pytest.mark.slow
    @pytest.mark.timeout(120)
    async def test_events_contain_structured_fields(self) -> None:
        """Captured events have parsed entity_type, entity_id, status."""
        system, workflow, event_bus = await _build_simple_system_with_event_bus()
        runtime = await memory_runtime(system, event_bus=event_bus)
        collector = CollectorSink()
        runtime.register_sink(collector)

        await runtime.start()
        submission = await runtime.submit(workflow, mode=WorkflowRunMode.CHECK_RUN)
        await execution_outcome(runtime, submission, timeout=30.0)
        await runtime.shutdown()

        thread_events = [e for e in collector.events if e.entity_type == "THREAD"]
        assert len(thread_events) > 0

        # Verify structured parsing: 3-part events have entity_id (UUID), status
        three_part = [e for e in thread_events if e.entity_id]
        assert len(three_part) > 0
        for e in three_part:
            assert len(e.entity_id) > 0
            assert len(e.status) > 0
            assert e.event_name == f"THREAD.{e.entity_id}.{e.status}"

    @pytest.mark.slow
    @pytest.mark.timeout(120)
    async def test_log_sink_emits_valid_json(self) -> None:
        """LogSink logs each event as a valid JSON line. default=str handles any
        non-serializable context fields without raising."""
        system, workflow, event_bus = await _build_simple_system_with_event_bus()
        runtime = await memory_runtime(system, event_bus=event_bus)
        sink = LogSink()
        runtime.register_sink(sink)

        log_records: list[str] = []

        class _Capture(logging.Handler):
            def emit(self, record: logging.LogRecord) -> None:
                log_records.append(record.getMessage())

        handler = _Capture()
        log = logging.getLogger("orca.events")
        original_level = log.level
        log.setLevel(logging.INFO)
        log.addHandler(handler)
        try:
            await runtime.start()
            submission = await runtime.submit(workflow, mode=WorkflowRunMode.CHECK_RUN)
            await execution_outcome(runtime, submission, timeout=30.0)
            await runtime.shutdown()
        finally:
            log.removeHandler(handler)
            log.setLevel(original_level)

        assert len(log_records) > 0
        for line in log_records:
            parsed = json.loads(line)
            assert "event_name" in parsed
            assert "execution_id" in parsed
            assert "timestamp" in parsed

    @pytest.mark.slow
    @pytest.mark.timeout(120)
    async def test_concurrent_workflows_no_plugin_collision(self) -> None:
        """Two concurrent workflows produce separate events and plugin state.
        Events for exec1 must not contain thread_ids from exec2 and vice versa."""
        system, workflow1, workflow2, event_bus = await _build_concurrent_system_with_event_bus()
        runtime = await memory_runtime(system, event_bus=event_bus)
        collector = CollectorSink()
        runtime.register_sink(collector)

        recorder = ThreadRecorder()
        runtime.register_plugin(recorder)

        await runtime.start()
        submission1 = await runtime.submit(workflow1, mode=WorkflowRunMode.CHECK_RUN)
        submission2 = await runtime.submit(workflow2, mode=WorkflowRunMode.CHECK_RUN)
        await execution_outcome(runtime, submission1, timeout=30.0)
        await execution_outcome(runtime, submission2, timeout=30.0)
        await runtime.shutdown()

        exec1_events = [e for e in collector.events if e.execution_id == submission1.execution_id]
        exec2_events = [e for e in collector.events if e.execution_id == submission2.execution_id]
        assert len(exec1_events) > 0
        assert len(exec2_events) > 0

        # Each execution tracked its own threads (keyed by thread_id, no collision)
        assert len(recorder.thread_names) >= 2

        # Thread ids seen in exec1 must not appear in exec2's events and vice versa
        exec1_thread_ids = {
            e.context.thread_id
            for e in exec1_events
            if isinstance(e.context, ThreadExecutionContext)
        }
        exec2_thread_ids = {
            e.context.thread_id
            for e in exec2_events
            if isinstance(e.context, ThreadExecutionContext)
        }
        assert exec1_thread_ids.isdisjoint(exec2_thread_ids), (
            f"Thread id overlap between executions: {exec1_thread_ids & exec2_thread_ids}"
        )

    @pytest.mark.slow
    @pytest.mark.timeout(120)
    async def test_thread_names_have_hash_suffix(self) -> None:
        """Thread names in events carry an id-prefix suffix (the labware
        instance name shape from ``instance_name_for``)."""
        system, workflow, event_bus = await _build_simple_system_with_event_bus()
        runtime = await memory_runtime(system, event_bus=event_bus)
        recorder = ThreadRecorder()
        runtime.register_plugin(recorder)

        await runtime.start()
        submission = await runtime.submit(workflow, mode=WorkflowRunMode.CHECK_RUN)
        await execution_outcome(runtime, submission, timeout=30.0)
        await runtime.shutdown()

        for thread_id, thread_name in recorder.thread_names.items():
            assert "-" in thread_name, f"Thread name '{thread_name}' missing hash suffix"
            suffix = thread_name.rsplit("-", 1)[-1]
            assert thread_id.startswith(suffix), (
                f"Thread name suffix '{suffix}' doesn't match id prefix '{thread_id[:4]}'"
            )


class _CountingPlugin(OrcaPlugin):
    """Counts every RuntimeEvent it receives."""

    def __init__(self) -> None:
        self.count = 0

    def handle_runtime_event(self, event: RuntimeEvent) -> None:
        del event
        self.count += 1


def _synthetic_event() -> RuntimeEvent:
    return RuntimeEvent.from_event_bus(
        "SYSTEM.TEST",
        "exec-test",
        WorkflowExecutionContext(execution_id="exec-test", workflow_name="w"),
    )


class TestPluginUnregister:
    """unregister_plugin must actually drop the bus subscription."""

    async def test_unregister_stops_event_delivery(self) -> None:
        system, _workflow, event_bus = await _build_simple_system_with_event_bus()
        runtime = await memory_runtime(system, event_bus=event_bus)
        plugin = _CountingPlugin()
        runtime.register_plugin(plugin)

        runtime._system_event_bus.emit(_synthetic_event())
        assert plugin.count == 1

        runtime.unregister_plugin(_CountingPlugin)

        runtime._system_event_bus.emit(_synthetic_event())
        assert plugin.count == 1, "plugin kept receiving events after unregister"

    async def test_unregister_drops_every_instance_of_the_type(self) -> None:
        system, _workflow, event_bus = await _build_simple_system_with_event_bus()
        runtime = await memory_runtime(system, event_bus=event_bus)
        first = _CountingPlugin()
        second = _CountingPlugin()
        runtime.register_plugin(first)
        runtime.register_plugin(second)

        runtime._system_event_bus.emit(_synthetic_event())
        assert first.count == 1 and second.count == 1

        runtime.unregister_plugin(_CountingPlugin)

        runtime._system_event_bus.emit(_synthetic_event())
        assert first.count == 1 and second.count == 1
