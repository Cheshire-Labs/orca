"""The value types and builder interfaces that RuntimeHolder and CheckRuns take.

Concrete implementations are chosen in `runtime/startup.py`, which the servers pass in.
"""

from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from typing import Protocol

from cheshire_drivers.gateway_protocol import AssignedDevice
from orca.driver_management.device_factory_protocol import IDeviceDriverProvider
from orca.events.emitter import IEventEmitter, IEventSink, IServerEvents
from orca.events.event_bus_interface import IEventBus
from orca.device_commands.gateway_interfaces import IDeviceGateway
from orca.modes.device_modes import IDeviceModes
from orca.plugins.async_offloading import AsyncOffloadingPlugin
from orca.plugins.base import OrcaPlugin
from orca.resource_models.labware_placement import IUnsavedPositions
from orca.resource_models.labware_service_interface import ILabwareService
from orca.modes.sim_pacing import DefaultSimSpeedup
from orca.runtime.runtime_state import LastStop
from orca.runtime.event_saves import EventSaves
from orca.runtime.execution_record_service import IExecutionRecordService
from orca.runtime.incident_service import IIncidentService
from orca.runtime.registry_protocols import IDeviceConnectionSource, IGatewayRegistry
from orca.runtime.runtime_interface import ISystemRuntime
from orca.runtime.store_factory import IRuntimeStoreFactory
from orca.runtime.system_build import SystemBuild
from orca.runtime.unsaved_record import IUnsavedRecordReporter
from orca.state.ops_store import IOpsHistoryStore


@dataclass(frozen=True)
class RuntimeSettings:
    """How a server runs its runtime. Each server builds one at startup from its own config."""

    default_sim_speedup: DefaultSimSpeedup
    start_timeout: float
    # None turns the stall detector off.
    stall_check_interval: float | None
    stall_required_stable_ticks: int


class IActivityServices(Protocol):
    """What the lab does: plates, incidents, run records, the operation record and each device's sim or live setting."""

    @property
    def labware(self) -> ILabwareService: ...

    @property
    def incidents(self) -> IIncidentService: ...

    @property
    def execution_records(self) -> IExecutionRecordService: ...

    @property
    def ops_history(self) -> IOpsHistoryStore: ...

    @property
    def device_modes(self) -> IDeviceModes: ...

    @property
    def unsaved_records(self) -> IUnsavedRecordReporter: ...

    @property
    def event_saves(self) -> EventSaves: ...


class ConfiguredPlugins:
    """The plugins a server's config declares.

    Each is a sink of the server's event hub from `start` to `stop`, so it hears every event the server sends,
    with or without a runtime. Each runtime the server builds lists them.
    """

    def __init__(self, plugins: Sequence[AsyncOffloadingPlugin] = ()) -> None:
        self._plugins = tuple(plugins)
        self._events: IServerEvents | None = None

    @property
    def plugins(self) -> Sequence[AsyncOffloadingPlugin]:
        return self._plugins

    def start(self, events: IServerEvents) -> None:
        for plugin in self._plugins:
            plugin.start()
            events.add_sink(plugin)
        self._events = events

    async def stop(self) -> None:
        events, self._events = self._events, None
        for plugin in self._plugins:
            if events is not None:
                events.remove_sink(plugin)
            await plugin.stop()


@dataclass(frozen=True)
class DeviceConnections:
    """Which device bridges are connected, as the runtime's gateway and registry read it, and the gateway that drives them."""

    gateway_registry: IGatewayRegistry
    connection_source: IDeviceConnectionSource
    gateway: IDeviceGateway


# Builds the package over the bus the runtime will share and the labware record its placer saves to.
BuildStep = Callable[[IEventBus, ILabwareService, IUnsavedPositions], Awaitable[SystemBuild]]


@dataclass(frozen=True)
class StartedRuntime:
    build: SystemBuild
    runtime: ISystemRuntime


class IStartRuntime(Protocol):
    def __call__(
        self,
        build_step: BuildStep,
        /,
        *,
        setup: IRuntimeStoreFactory,
        activity: IActivityServices,
        connections: DeviceConnections,
        sinks: Sequence[IEventSink],
        labware_events: IEventEmitter,
        plugins: Sequence[OrcaPlugin],
        settings: RuntimeSettings,
        last_stop: LastStop = LastStop.RESTART,
    ) -> Awaitable[StartedRuntime]:
        """Run `build_step`, build the runtime over its result, register every sink and plugin, and start it."""
        ...


class IBuildPackage(Protocol):
    def __call__(
        self,
        package_name: str,
        setup: IRuntimeStoreFactory,
        ops_history: IOpsHistoryStore,
        device_factory: IDeviceDriverProvider,
        labware: ILabwareService,
        unsaved: IUnsavedPositions,
        /,
        *,
        event_bus: IEventBus,
    ) -> Awaitable[SystemBuild]:
        """Import the package and build the system its files declare."""
        ...


class ICheckRunClient(Protocol):
    """The orca-client a check run runs its simulators in."""

    async def run(self, devices: list[AssignedDevice]) -> None: ...

    def stand_ins(self) -> list[str]: ...

    async def aclose(self) -> None: ...


class ICheckRunDevices(Protocol):
    """A check run's devices: its own gateway, the factory that wires devices to it, and the client behind it."""

    @property
    def connections(self) -> DeviceConnections: ...

    @property
    def device_factory(self) -> IDeviceDriverProvider: ...

    @property
    def client(self) -> ICheckRunClient: ...


class IBuildCheckRunDevices(Protocol):
    def __call__(
        self,
        setup: IRuntimeStoreFactory,
        current_system: Callable[[], ISystemRuntime | None],
        events: IEventEmitter,
        /,
    ) -> ICheckRunDevices: ...


@dataclass
class RuntimeBuilders:
    """The functions that build a runtime and a check run's devices. A server passes the real ones in."""

    start_runtime: IStartRuntime
    build_package: IBuildPackage
    build_check_run_devices: IBuildCheckRunDevices
