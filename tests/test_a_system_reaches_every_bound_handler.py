from unittest.mock import MagicMock

from orca.events.event_bus import EventBus
from orca.events.execution_context import ExecutionContext, WorkflowExecutionContext
from orca.system.bound_events import SystemBoundEventBus, SystemBoundEventHandler


class _Recorder(SystemBoundEventHandler):
    def __init__(self) -> None:
        self.heard: list[str] = []

    def handle(self, event: str, context: ExecutionContext) -> None:
        if isinstance(context, WorkflowExecutionContext):
            self.heard.append(context.execution_id)


def _context(execution_id: str) -> WorkflowExecutionContext:
    return WorkflowExecutionContext(execution_id=execution_id, workflow_name="w")


def _bound_bus() -> tuple[EventBus, SystemBoundEventBus]:
    inner = EventBus()
    return inner, SystemBoundEventBus(inner)


def test_a_handler_subscribed_before_the_bind_receives_the_system() -> None:
    inner, bus = _bound_bus()
    handler = _Recorder()
    inner.subscribe("E", handler)
    system = MagicMock()

    bus.bind_system(system)

    assert handler.system is system


def test_a_handler_subscribed_after_the_bind_receives_the_system() -> None:
    _, bus = _bound_bus()
    system = MagicMock()
    bus.bind_system(system)
    handler = _Recorder()

    bus.subscribe("E", handler)

    assert handler.system is system


def test_a_one_execution_handler_receives_the_system_whether_subscribed_before_or_after_the_bind() -> None:
    inner, bus = _bound_bus()
    before, after = _Recorder(), _Recorder()
    inner.subscribe_to_one_execution("E", "x1", before)
    system = MagicMock()

    bus.bind_system(system)
    bus.subscribe_to_one_execution("E", "x1", after)

    assert before.system is system
    assert after.system is system


def test_a_one_execution_wrapper_around_a_wrapper_passes_the_system_to_the_innermost_handler() -> None:
    inner, bus = _bound_bus()
    handler = _Recorder()
    middle = inner.subscribe_to_one_execution("E", "x1", handler)
    inner.subscribe_to_one_execution("E", "x1", middle)
    system = MagicMock()

    bus.bind_system(system)

    assert handler.system is system


def test_a_one_execution_wrapper_passes_on_only_the_events_of_its_own_execution() -> None:
    inner, _ = _bound_bus()
    handler = _Recorder()
    inner.subscribe_to_one_execution("E", "x1", handler)

    inner.emit("E", _context("x2"))
    inner.emit("E", _context("x1"))

    assert handler.heard == ["x1"]
