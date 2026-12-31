"""Which orca-client runs each device: the package's device setups matched against its topology."""

from collections.abc import Callable, Iterable

from cheshire_drivers.device_setup import DeviceSetup
from cheshire_drivers.driver_lookup import (
    SIM_DRIVER_CLASS_BY_KIND,
    check_device_setup,
    check_run_simulator_interfaces,
    driver_interfaces,
    names_a_custom_driver,
    sim_driver_interfaces,
)
from cheshire_drivers.custom_drivers import CustomDriverNotInstalledError
from cheshire_drivers.sims import BaseSimDriver
from cheshire_drivers.gateway_protocol import AssignedDevice
from pydantic import ValidationError

from orca.device_commands.gateway_backed_driver import GatewayBackedDriver
from orca.operator_error import ErrorCode, InvalidRequestError
from orca.resource_models.devices import Device
from orca.resource_models.site_rack import SiteRack
from orca.resource_models.transporter import Transporter
from orca.resource_models.store_interfaces import IDeviceSetupStore

class DeviceSetupRefusedError(InvalidRequestError, ValueError):
    """A device setup the package load refuses."""

    code = ErrorCode.VALIDATION_ERROR


def _refuse_rack_setup(rack: SiteRack) -> None:
    raise DeviceSetupRefusedError(f"Rack {rack.name!r} has no driver, so it takes no setup file; remove devices/{rack.name}.json.")


def _with_client(name: str, setup: DeviceSetup, default_client: str) -> DeviceSetup:
    """A setup naming no client goes to the default client, and is checked again as that client's."""
    if setup.client is not None:
        return setup
    try:
        return DeviceSetup.model_validate({**setup.model_dump(exclude_unset=True), "client": default_client})
    except ValidationError as refused:
        raise DeviceSetupRefusedError(f"devices/{name}.json names no client, so it goes to {default_client!r}, which cannot run it: {refused}") from refused


def _runs_on_a_client(kind: str, setup: DeviceSetup) -> bool:
    """True for a kind Orca ships a simulator for, and for any kind whose setup names a user's own driver."""
    return kind in SIM_DRIVER_CLASS_BY_KIND or names_a_custom_driver(setup)


def _refuse_a_driver_built_in_the_topology(device: Device | Transporter) -> None:
    """A driver object handed to a device in topology.py runs in every run mode, so a check run would reach the instrument.

    A cheshire-drivers simulator moves nothing in any mode, so it is let through. The test suite's mock device is one.
    """
    if isinstance(device.driver, GatewayBackedDriver | BaseSimDriver):
        return
    raise DeviceSetupRefusedError(
        f"Device {device.name!r} was handed a {type(device.driver).__name__} object in topology.py. That driver would run in "
        f"every run mode, a check run included. Register the driver class from your own package and name it in "
        f"devices/{device.name}.json with \"type\": \"custom\", and build the device without a driver argument."
    )


def assign_devices(
    resources: Iterable[Device | Transporter | SiteRack], store: IDeviceSetupStore,
) -> list[AssignedDevice]:
    """One assignment per device with commands. Refuses a setup the topology or the driver cannot honour."""
    resources = list(resources)
    devices = [resource for resource in resources if isinstance(resource, Device | Transporter)]
    racks = {resource.name: resource for resource in resources if isinstance(resource, SiteRack)}
    declared = {resource.name for resource in devices}
    for name in store.names():
        if name in racks:
            _refuse_rack_setup(racks[name])
        if name not in declared:
            raise DeviceSetupRefusedError(f"devices/{name}.json names no device in the topology.")

    assigned: list[AssignedDevice] = []
    for device in devices:
        _refuse_a_driver_built_in_the_topology(device)
        setup = store.read(device.name)
        if not _runs_on_a_client(device.KIND, setup):
            continue
        setup = _with_client(device.name, setup, store.default_client)
        check_device_setup(device.name, device.KIND, setup)
        deck_modeling = isinstance(device, Device) and device.deck_modeling
        assigned.append(AssignedDevice(name=device.name, kind=device.KIND, deck_modeling=deck_modeling, setup=setup))
    return assigned


def check_setup_fits(
    resources: Iterable[Device | Transporter | SiteRack], name: str, setup: DeviceSetup, default_client: str,
) -> None:
    """Refuse a setup for `name` that the next package load would refuse."""
    resource = next((r for r in resources if r.name == name), None)
    if resource is None:
        raise DeviceSetupRefusedError(f"devices/{name}.json names no device in the topology.")
    if isinstance(resource, SiteRack):
        _refuse_rack_setup(resource)
    elif _runs_on_a_client(resource.KIND, setup) or isinstance(resource.driver, GatewayBackedDriver):
        try:
            check_device_setup(name, resource.KIND, _with_client(name, setup, default_client))
        except DeviceSetupRefusedError:
            raise
        except ValueError as refused:
            raise DeviceSetupRefusedError(str(refused)) from refused


def _checked_setup(store: IDeviceSetupStore, kind: str, name: str) -> DeviceSetup:
    setup = store.read(name)
    check_device_setup(name, kind, setup)
    return setup


def interfaces_from_setups(store: IDeviceSetupStore) -> Callable[[str, str, bool], frozenset[str] | None]:
    """What a device's driver will implement, read from its setup before any orca-client has connected.

    An always_sim device only ever runs on its simulator, so it gets the simulator's interfaces.
    Any other device with a real driver gets the real driver's, whatever its sim or live setting.
    None for a custom driver whose package is not installed here: its orca-client says what it implements.
    """

    def interfaces(kind: str, name: str, deck_modeling: bool) -> frozenset[str] | None:
        setup = _checked_setup(store, kind, name)
        try:
            if setup.always_sim:
                return sim_driver_interfaces(kind, setup, deck_modeling)
            return driver_interfaces(kind, setup, deck_modeling)
        except CustomDriverNotInstalledError:
            return None

    return interfaces


def simulator_interfaces_from_setups(store: IDeviceSetupStore) -> Callable[[str, str, bool], frozenset[str]]:
    """What a device's simulator will implement, for a check run, which runs every device on its simulator."""

    def interfaces(kind: str, name: str, deck_modeling: bool) -> frozenset[str]:
        return check_run_simulator_interfaces(kind, _checked_setup(store, kind, name), deck_modeling)

    return interfaces
