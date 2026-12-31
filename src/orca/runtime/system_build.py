"""What building a system returns, and the physical layout it is built from."""

from dataclasses import dataclass, field
from typing import Mapping, TypeVar

from cheshire_drivers.gateway_protocol import AssignedDevice
from orca.config import OrcaConfig
from orca.events.event_bus_interface import IEventBus
from orca.resource_models.devices import Device
from orca.resource_models.labware_placeable_interface import ILabwarePlaceable
from orca.resource_models.resource_pool import ResourcePool
from orca.resource_models.site_rack import SiteRack
from orca.resource_models.transporter import Transporter
from orca.system.system import System
from orca.workflow_models.workflow_templates import WorkflowTemplate


# Devices and passive placeables are both valid location values; Device is
# not an ILabwarePlaceable on its own -- build_system wraps it in a
# LabwareStagingBridge at runtime. We accept either shape here.
LocationValue = Device | ILabwarePlaceable | SiteRack

_DeviceT = TypeVar("_DeviceT", bound=LocationValue)


@dataclass
class Topology:
    """Physical layout of the lab: locations, transporters, and device pools.

    Separating topology from workflow lets one topology serve many workflows
    (and one workflow run on different topologies, e.g. sim vs hardware).

    Args:
        locations: Named physical positions that can hold labware. Values are
            devices (auto-wrapped in a gateway), passive pads, or plate hotels,
            whose shelves are each a pad at ``<hotel>/shelf_<n>``.
        transporters: Robotic arms and translators that move labware between
            locations.
        pools: Multi-device resource pools (e.g. a bank of 10 shakers treated
            as one addressable pool). Single-device pools are created
            automatically from actions that reference a device directly.
    """
    locations: Mapping[str, LocationValue]
    transporters: list[Transporter]
    pools: list[ResourcePool] = field(default_factory=list)

    def device(self, name: str, expected_type: type[_DeviceT]) -> _DeviceT:
        """Fetch a location's resource, narrowed to ``expected_type``.

        Lets workflow authors write ``t.device("bravo_96", LiquidHandler)``
        and get a properly-typed reference for ``@orca.action(device=...)``
        without losing type information through dict lookups.
        """
        if name not in self.locations:
            available = ", ".join(sorted(self.locations.keys()))
            raise KeyError(f"No location named {name!r}. Available: {available}")
        placeable = self.locations[name]
        if not isinstance(placeable, expected_type):
            raise TypeError(
                f"Location {name!r} is {type(placeable).__name__}, "
                f"expected {expected_type.__name__}"
            )
        return placeable

    def pool(self, name: str) -> ResourcePool:
        """Fetch a multi-device pool by name."""
        for candidate in self.pools:
            if candidate.name == name:
                return candidate
        available = ", ".join(p.name for p in self.pools)
        raise KeyError(f"No pool named {name!r}. Available: {available}")


@dataclass
class SystemBuild:
    """Top-level result of `build_system`.

    `workflow` is the workflow passed to `build_system`, or None. Servers pass
    none and register each workflow with `add_workflow_template`.

    `topology` is the Topology passed in, so a workflow registered after the
    build can call `build_workflow(topology)` against the same devices.

    `config` is the settings the system was built with.
    """
    system: System
    workflow: WorkflowTemplate | None
    event_bus: IEventBus
    topology: Topology | None = None
    device_assignment: list[AssignedDevice] = field(default_factory=list)
    config: OrcaConfig = field(default_factory=OrcaConfig)
