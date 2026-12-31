"""What the runtime reads of the device gateway: the controller, the connection roster and signals, and the assignments."""

from collections.abc import Awaitable, Callable
from typing import Dict, List, Optional, Protocol

from cheshire_drivers.gateway_protocol import (
    AssignedDevice,
    DeviceAssignment,
    DeviceConnectInfo,
    DeviceStatusInfo,
    ResponseMessage,
)
from pydantic import JsonValue

from orca.device_commands.command_kind import CommandKind
from orca.device_commands.device_fault import DeviceFault
from orca.device_commands.snapshot import DeviceSnapshot
from orca.events.emitter import IEventEmitter
from orca.modes.run_modes import WorkflowRunMode

InterfaceSource = Callable[[str], Awaitable[Optional[frozenset[str]]]]
"""A device's name to the interfaces its commands are checked against; None when it knows no such device."""


class IDeviceController(Protocol):
    """Runs commands on connected devices, one at a time per device, and latches their faults."""

    @property
    def command_events(self) -> IEventEmitter:
        """Where each command's COMMAND events go."""
        ...

    def set_fault_listener(
        self, listener: Optional[Callable[[str, Optional[DeviceFault]], None]],
    ) -> None: ...

    def check_interfaces_with(self, source: InterfaceSource) -> None: ...

    def clear_fault_listener(
        self, listener: Callable[[str, Optional[DeviceFault]], None],
    ) -> None: ...

    def fault(self, device_id: str) -> Optional[DeviceFault]: ...

    async def clear_fault(self, device_id: str) -> Optional[DeviceFault]: ...

    def bring_up_error(self, device_id: str) -> Optional[str]: ...

    def mark_not_brought_up(self, device_id: str, error: str) -> None: ...

    async def execute_command(
        self,
        device_id: str,
        command: str,
        params: Optional[Dict[str, JsonValue]] = None,
        timeout_seconds: Optional[float] = None,
        *,
        effective_mode: WorkflowRunMode,
        effective_interfaces: Optional[frozenset[str]] = None,
        kind: CommandKind = CommandKind.ACTUATION,
        execution_id: Optional[str] = None,
        confirm: bool = False,
    ) -> JsonValue: ...

    async def on_device_disconnected(self, device_id: str) -> None: ...

    async def on_device_reconnected(self, device_id: str) -> None: ...

    async def handle_response(self, response_msg: ResponseMessage) -> None: ...

    async def await_cancels_sent(self) -> None: ...


class IDeviceConnectionTracker(Protocol):
    """The roster of devices the connected device bridges advertised."""

    async def register_client(
        self,
        client_id: str,
        site: str,
        lab: str,
        workcell: Optional[str],
        devices: List[DeviceConnectInfo],
    ) -> None: ...

    async def unregister_client(self, client_id: str) -> None: ...

    async def record_build_error(self, client_id: str, name: str, error: str) -> None: ...

    def build_error(self, name: str) -> Optional[str]: ...

    async def forget_devices(self, client_id: str, names: List[str]) -> List[str]: ...

    async def get_device(self, name: str) -> Optional[DeviceSnapshot]: ...

    async def get_client_for_device(self, name: str) -> Optional[str]: ...

    async def get_device_with_client(
        self, name: str,
    ) -> Optional[tuple[DeviceSnapshot, str]]: ...

    async def list_devices_with_clients(self) -> List[tuple[DeviceSnapshot, str]]: ...

    async def list_devices(
        self,
        device_type: Optional[str] = None,
        site: Optional[str] = None,
        lab: Optional[str] = None,
        status: Optional[str] = None,
    ) -> List[DeviceSnapshot]: ...

    async def apply_agent_report(self, client_id: str, name: str, reported: DeviceStatusInfo) -> bool: ...

    def peek_snapshot(self, name: str) -> Optional[DeviceSnapshot]: ...

    async def update_heartbeat(self, client_id: str) -> None: ...

    async def is_device_online(self, name: str) -> bool: ...


ConnectedListener = Callable[[DeviceConnectInfo, str], Awaitable[None]]
DisconnectedListener = Callable[[str], Awaitable[None]]
ReportedListener = Callable[[str, DeviceStatusInfo], Awaitable[None]]


class IConnectionEvents(Protocol):
    """Per-device connect, disconnect and report signals from the device bridges."""

    def subscribe_connected(self, listener: ConnectedListener) -> None: ...

    def subscribe_disconnected(self, listener: DisconnectedListener) -> None: ...

    def subscribe_reported(self, listener: ReportedListener) -> None: ...

    def unsubscribe_connected(self, listener: ConnectedListener) -> None: ...

    def unsubscribe_disconnected(self, listener: DisconnectedListener) -> None: ...

    def unsubscribe_reported(self, listener: ReportedListener) -> None: ...

    async def emit_connected(
        self, device: DeviceConnectInfo, client_id: str,
    ) -> None: ...

    async def emit_disconnected(self, device_id: str) -> None: ...

    async def emit_reported(
        self, device_name: str, reported: DeviceStatusInfo,
    ) -> None: ...


class IDeviceAssignments(Protocol):
    """The devices each orca-client must run, sent on connect and after each build."""

    def for_client(self, client_id: str) -> DeviceAssignment | None: ...

    async def publish(self, devices: list[AssignedDevice]) -> None: ...

    async def send_to(self, client_id: str) -> None: ...

    def is_latest(self, assignment_id: str) -> bool: ...

    def record_build(self, client_id: str, assignment_id: str, *, applied: bool) -> None: ...

    def changed_since_last_build(self, client_id: str) -> set[str]: ...

    async def wait_for_build(self, client_id: str, timeout: float) -> bool: ...

    async def wait_for_every_sent_build(self, timeout: float) -> list[str]: ...


class IDeviceGateway(Protocol):
    """The parts of the server's device gateway that code outside `gateway/` reads."""

    @property
    def controller(self) -> IDeviceController: ...

    @property
    def events(self) -> IConnectionEvents: ...

    @property
    def tracker(self) -> IDeviceConnectionTracker: ...

    @property
    def assignments(self) -> IDeviceAssignments: ...
