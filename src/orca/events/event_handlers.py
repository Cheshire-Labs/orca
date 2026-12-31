from collections.abc import Callable

from orca.events.event_handler_interface import IEventHandler
from orca.events.execution_context import ExecutionContext


class OneExecutionHandler(IEventHandler):
    """Passes on to `wrapped` only the events of one execution."""

    def __init__(self, execution_id: str, handler: IEventHandler | Callable[[str, ExecutionContext], None]) -> None:
        self._execution_id = execution_id
        self.wrapped = handler

    def handle(self, event: str, context: ExecutionContext) -> None:
        if context.execution_id != self._execution_id:
            return
        if isinstance(self.wrapped, IEventHandler):
            self.wrapped.handle(event, context)
        else:
            self.wrapped(event, context)
