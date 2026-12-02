"""A device of a kind Orca does not ship is assigned to an orca-client once its setup names the user's driver."""

from dataclasses import dataclass, field
from pathlib import Path
from typing import ClassVar, cast

from typing import cast
from unittest.mock import MagicMock
from orca.gateway.remote_drivers import RemoteLiquidHandlerWithProtocolDriver
import pytest
from cheshire_drivers.device_setup import DeviceSetup
from cheshire_drivers.interfaces import BaseDriver
from cheshire_drivers.stand_in_driver import StandInDriver
from pydantic import JsonValue

from orca.driver_management.device_factory_context import use_device_factory
from orca.gateway.controller.controller import DeviceController
from orca.gateway.remote_device_factory import RemoteDeviceFactory
from orca.gateway.registry.capabilities import validate_capability_for_device
from orca.gateway.remote_drivers import RemoteAnyCommandDriver
from orca.modes.run_modes import WorkflowRunMode
from orca.resource_models.devices import Device
from orca.runtime.device_assignment import (
    assign_devices,
    check_setup_fits,
    interfaces_from_setups,
    simulator_interfaces_from_setups,
)
from orca.runtime.setup_file_stores import DeviceSetupFileStore
from orca.sdk.devices import CustomDevice
from tests.gateway.mode_doubles import fixed_mode
from tests.user_driver_package import HEATER_SETUP, install_user_driver_package


class Heater(CustomDevice):
    KIND: ClassVar[str] = "heater"

    async def heat(self, celsius: float) -> None:
        await self.send("heat", celsius=celsius)

    async def temperature(self) -> JsonValue:
        return await self.send("temperature")


@dataclass
class _Controller:
    answer: JsonValue = None
    sent: list[tuple[str, str, dict[str, JsonValue] | None, WorkflowRunMode]] = field(default_factory=list)

    async def execute_command(
        self,
        device_id: str,
        command: str,
        params: dict[str, JsonValue] | None = None,
        timeout_seconds: float | None = None,
        effective_mode: WorkflowRunMode = WorkflowRunMode.LIVE,
        execution_id: str | None = None,
    ) -> JsonValue:
        self.sent.append((device_id, command, params, effective_mode))
        return self.answer


def _heater(controller: _Controller, mode: WorkflowRunMode = WorkflowRunMode.SIM) -> Heater:
    factory = RemoteDeviceFactory(controller=cast(DeviceController, controller), mode_resolver=fixed_mode(mode))
    with use_device_factory(factory):
        return Heater("heater_1")


def _store(tmp_path: Path, **files: str) -> DeviceSetupFileStore:
    directory = tmp_path / "devices"
    directory.mkdir()
    for name, text in files.items():
        (directory / f"{name}.json").write_text(text, encoding="utf-8")
    return DeviceSetupFileStore(directory, "lab_pc")


@pytest.fixture(autouse=True)
def user_driver_package(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    installed = tmp_path / "installed"
    installed.mkdir()
    install_user_driver_package(installed, monkeypatch)


@pytest.mark.asyncio
async def test_a_users_device_sends_its_own_commands_by_name_in_the_mode_in_force() -> None:
    controller = _Controller(answer={"celsius": 40.0})
    heater = _heater(controller, WorkflowRunMode.LIVE)

    await heater.heat(40.0)
    reading = await heater.temperature()

    assert isinstance(heater.driver, RemoteAnyCommandDriver)
    assert controller.sent == [
        ("heater_1", "heat", {"celsius": 40.0}, WorkflowRunMode.LIVE),
        ("heater_1", "temperature", {}, WorkflowRunMode.LIVE),
    ]
    assert reading == {"celsius": 40.0}


def test_a_users_device_is_assigned_to_a_client_with_its_own_kind_and_setup(tmp_path: Path) -> None:
    store = _store(tmp_path, heater_1=HEATER_SETUP)

    assigned = assign_devices([_heater(_Controller())], store)

    assert [(device.name, device.kind, device.setup.client) for device in assigned] == [("heater_1", "heater", "lab_pc")]
    assert assigned[0].setup.sim.driver == "bench_heater_sim"


def test_the_server_expects_the_interfaces_of_the_users_driver(tmp_path: Path) -> None:
    store = _store(tmp_path, heater_1=HEATER_SETUP)

    assert interfaces_from_setups(store)("heater", "heater_1", False) == frozenset({"IDevice"})


def test_a_setup_naming_a_driver_this_server_does_not_have_is_accepted_and_its_interfaces_are_unknown(tmp_path: Path) -> None:
    on_the_lab_pc = '{"client": "lab_pc", "real": {"type": "custom", "driver": "on_the_lab_pc"}, "sim": {"driver": "on_the_lab_pc_sim"}}'
    store = _store(tmp_path, heater_1=on_the_lab_pc)

    assigned = assign_devices([_heater(_Controller())], store)
    check_setup_fits([_heater(_Controller())], "heater_1", assigned[0].setup, "lab_pc")

    assert assigned[0].setup.real is not None and assigned[0].setup.real.driver == "on_the_lab_pc"
    assert interfaces_from_setups(store)("heater", "heater_1", False) is None


def test_a_check_run_expects_the_stand_ins_interfaces_for_a_simulator_this_server_does_not_have(tmp_path: Path) -> None:
    store = _store(tmp_path, heater_1='{"client": "lab_pc", "sim": {"driver": "on_the_lab_pc_sim"}}')

    assert simulator_interfaces_from_setups(store)("heater", "heater_1", False) == StandInDriver.interfaces


def test_a_setup_naming_a_registered_class_that_is_not_a_driver_is_refused_before_it_is_written() -> None:
    setup = DeviceSetup.model_validate({"real": {"type": "custom", "driver": "not_a_driver"}, "sim": {"driver": "bench_heater_sim"}})

    with pytest.raises(ValueError, match=r"heater_1.*not_a_driver"):
        check_setup_fits([_heater(_Controller())], "heater_1", setup, "lab_pc")


def test_a_setup_for_a_users_kind_of_device_that_names_no_simulator_is_refused_before_it_is_written() -> None:
    with pytest.raises(ValueError, match=r"heater_1.*simulator"):
        check_setup_fits([_heater(_Controller())], "heater_1", DeviceSetup(), "lab_pc")


def test_a_stand_in_is_sent_any_command_and_a_real_device_only_its_own() -> None:
    assert validate_capability_for_device(StandInDriver.interfaces, frozenset(), "heat")
    assert not validate_capability_for_device(frozenset({"IDevice"}), frozenset(), "heat")
    assert validate_capability_for_device(frozenset({"IDevice"}), frozenset({"heat"}), "heat")


class _HeaterBuiltInTheTopology(Device[BaseDriver]):
    KIND: ClassVar[str] = "heater"


class _RealHeaterDriver(BaseDriver):
    @property
    def is_initialized(self) -> bool:
        return True

    async def initialize(self) -> None:
        return None

    async def open(self) -> None:
        return None

    async def close(self) -> None:
        return None


def test_a_driver_object_handed_to_a_device_in_the_topology_is_refused_naming_the_device(tmp_path: Path) -> None:
    built_in_the_topology = _HeaterBuiltInTheTopology("heater_1", _RealHeaterDriver())

    with pytest.raises(ValueError, match=r"heater_1.*_RealHeaterDriver.*topology\.py.*devices/heater_1\.json"):
        assign_devices([built_in_the_topology], _store(tmp_path))


def test_a_users_device_with_no_setup_file_is_refused_and_told_to_name_its_simulator() -> None:
    with pytest.raises(ValueError, match=r"heater_1.*no simulator for kind 'heater'.*sim\.driver"):
        Heater("heater_1")


def test_a_liquid_handler_whose_driver_the_server_does_not_have_forwards_its_protocol_commands() -> None:
    """The server cannot read what an uninstalled driver implements, so orca-client's advertisement decides."""
    factory = RemoteDeviceFactory(
        controller=cast(DeviceController, MagicMock()),
        mode_resolver=fixed_mode(WorkflowRunMode.LIVE),
        profile_source=lambda _kind, _name, _deck_modeling: None,
    )

    assert isinstance(factory.build_driver("liquid_handler", "my_handler"), RemoteLiquidHandlerWithProtocolDriver)
