from orca.events.event_bus_interface import EventHandlerType, IEventBus
from orca.events.event_handler_interface import IEventHandler
from orca.events.event_handlers import OneExecutionHandler
from orca.events.execution_context import ExecutionContext
from orca.system.system_interface import ISystem


class SystemBoundEventHandler(IEventHandler):
    def set_system(self, system: ISystem) -> None:
        self.system: ISystem = system

    def handle(self, event: str, context: ExecutionContext) -> None:
        raise NotImplementedError("Event handler must implement handle method")


def _takes_a_system(handler: EventHandlerType) -> bool:
    return isinstance(handler, (SystemBoundEventHandler, OneExecutionHandler))


def _give_system(handler: EventHandlerType, system: ISystem) -> None:
    if isinstance(handler, OneExecutionHandler):
        _give_system(handler.wrapped, system)
    elif isinstance(handler, SystemBoundEventHandler):
        handler.set_system(system)


class SystemBoundEventBus(IEventBus):
    def __init__(self, event_bus: IEventBus) -> None:
        super().__init__()
        self._event_bus = event_bus

    def bind_system(self, system: ISystem) -> None:
        self._system = system
        for handler_list in self._event_bus.subscribers.values():
            for handler in handler_list:
                _give_system(handler, system)

    def subscribe(self, event_name: str, handler: EventHandlerType) -> None:
        if _takes_a_system(handler) and self._system is not None:
            _give_system(handler, self._system)
        self._event_bus.subscribe(event_name, handler)

    def unsubscribe(self, event_name: str, handler: EventHandlerType) -> None:
        self._event_bus.unsubscribe(event_name, handler)

    def subscribe_to_one_execution(
        self, event_name: str, execution_id: str, handler: EventHandlerType,
    ) -> EventHandlerType:
        one_execution = OneExecutionHandler(execution_id, handler)
        self.subscribe(event_name, one_execution)
        return one_execution

    def subscribe_all(self, handler: EventHandlerType) -> None:
        self._event_bus.subscribe_all(handler)

    def emit(self, event_name: str, context: ExecutionContext) -> None:
        self._event_bus.emit(event_name, context)
