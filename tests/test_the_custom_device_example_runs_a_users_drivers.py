"""The custom_device example: a heater of a new kind and an arm, each on a driver its user wrote."""

import asyncio
import importlib
import shutil
import time
from pathlib import Path

import pytest
from cheshire_drivers.device_setup import DeviceSetup
from cheshire_drivers.driver_lookup import DriverRequest, build_real_driver
from cheshire_drivers.interfaces import ITransporterDriver
from httpx import AsyncClient
from pydantic import JsonValue

from orca.daemon.app import create_app
from tests.daemon.started_daemon import started_daemon
from tests.example_driver_package import install_example_driver_package, registered_drivers

_EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "custom_device"
_TERMINAL = frozenset({"completed", "partial_completed", "failed", "aborted"})


async def _check_run(client: AsyncClient, variables: dict[str, JsonValue]) -> str:
    submitted = await client.post(
        "/api/executions", json={"workflow_name": "heat_a_plate", "run_mode": "CHECK_RUN", "variables": variables},
    )
    assert submitted.status_code == 200, submitted.text
    execution_id = submitted.json()["execution_id"]
    deadline = time.monotonic() + 60.0
    while time.monotonic() < deadline:
        detail = (await client.get(f"/api/executions/{execution_id}")).json()
        if detail["status"] in _TERMINAL:
            assert detail["status"] == "completed", detail["error"]
            return str(execution_id)
        await asyncio.sleep(0.2)
    raise AssertionError("heat_a_plate did not finish")


async def _heated_events(
    tmp_path: Path, variables: dict[str, JsonValue], *, drivers_nobody_installed: bool = False,
) -> list[JsonValue]:
    folder = tmp_path / "custom_device"
    shutil.copytree(_EXAMPLE, folder)
    if drivers_nobody_installed:
        for setup in (folder / "devices").glob("*.json"):
            setup.write_text(setup.read_text(encoding="utf-8").replace('"my_lab_', '"not_installed_'), encoding="utf-8")
    async with started_daemon(create_app(package_root=folder)) as client:
        mounted = await client.post("/api/runtime/mount-package", json={})
        assert mounted.status_code == 200, mounted.text
        try:
            await _check_run(client, variables)
            events = (await client.get("/api/events?limit=5000")).json()
        finally:
            await client.post("/api/runtime/unload", json={})
    return [event["context"]["data"] for event in events if event["event_name"] == "CUSTOM.heated.EMITTED"]


@pytest.mark.asyncio
@pytest.mark.slow
@pytest.mark.timeout(120)
async def test_a_check_run_heats_the_plate_on_the_users_simulator_and_publishes_its_reading(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    install_example_driver_package(tmp_path, monkeypatch)
    monkeypatch.chdir(tmp_path)

    heated = await _heated_events(tmp_path, {"heat_c": 55})

    assert heated == [{"target": 55.0, "reading": {"celsius": 55.0}}]


@pytest.mark.asyncio
@pytest.mark.slow
@pytest.mark.timeout(120)
async def test_a_check_run_without_the_driver_package_completes_on_a_stand_in(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.chdir(tmp_path)

    heated = await _heated_events(tmp_path, {}, drivers_nobody_installed=True)

    assert heated == [{"target": 40.0, "reading": {}}]


def test_every_registered_name_is_a_class_in_the_driver_package(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    install_example_driver_package(tmp_path, monkeypatch)

    for target in registered_drivers().values():
        module, class_name = target.split(":")
        assert isinstance(getattr(importlib.import_module(module), class_name), type)


def test_the_arms_setup_file_builds_the_users_arm_driver(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A user's arm driver answers every command an arm has, or it could not be built."""
    install_example_driver_package(tmp_path, monkeypatch)
    setup = DeviceSetup.model_validate_json((_EXAMPLE / "devices" / "arm.json").read_text(encoding="utf-8"))

    driver = build_real_driver(DriverRequest(name="arm", kind="transporter", setup=setup))

    assert isinstance(driver, ITransporterDriver)
    assert driver.name == "arm"
