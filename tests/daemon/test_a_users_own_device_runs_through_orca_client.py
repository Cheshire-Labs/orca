"""A device of a kind Orca does not ship, with a driver the user wrote, runs like a shipped one.

Its setup file names the user's driver and simulator. A check run sends the workflow's commands to the
simulator through the same path a shipped device takes, and never reaches the real driver.
"""

import asyncio
import importlib
import time
from pathlib import Path

import pytest
from httpx import AsyncClient

from orca.daemon.app import create_app
from tests.daemon import user_device_package
from tests.daemon.started_daemon import started_daemon
from tests.user_driver_package import HEATER_ON_THE_LAB_PC_SETUP, install_user_driver_package

_TERMINAL = frozenset({"completed", "partial_completed", "failed", "aborted"})


async def _status_at_the_end(client: AsyncClient, execution_id: str) -> str:
    deadline = time.monotonic() + 60.0
    while time.monotonic() < deadline:
        detail = await client.get(f"/api/executions/{execution_id}")
        assert detail.status_code == 200, detail.text
        status: str = detail.json()["status"]
        if status in _TERMINAL:
            return status
        await asyncio.sleep(0.2)
    raise AssertionError(f"check run {execution_id} did not finish")


@pytest.mark.asyncio
@pytest.mark.slow
@pytest.mark.timeout(120)
async def test_a_check_run_sends_a_users_commands_to_the_users_simulator(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    install_user_driver_package(tmp_path, monkeypatch)
    user_device_package.READINGS.clear()
    root = user_device_package.write_user_device_package()

    async with started_daemon(create_app(package_root=root)) as client:
        mounted = await client.post("/api/runtime/mount-package", json={})
        assert mounted.status_code == 200, mounted.text
        try:
            submitted = await client.post("/api/executions", json={"workflow_name": "heat_one_plate", "run_mode": "CHECK_RUN"})
            assert submitted.status_code == 200, submitted.text
            status = await _status_at_the_end(client, submitted.json()["execution_id"])
        finally:
            await client.post("/api/runtime/unload")

    drivers = importlib.import_module("bench_heater_package")
    assert status == "completed"
    assert drivers.SIM_COMMANDS == ["heat 40.0", "temperature"]
    assert drivers.REAL_COMMANDS == []
    assert user_device_package.READINGS == [{"celsius": 40.0}]


@pytest.mark.asyncio
async def test_the_device_list_shows_a_users_device_with_its_own_kind(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    install_user_driver_package(tmp_path, monkeypatch)
    root = user_device_package.write_user_device_package()

    async with started_daemon(create_app(package_root=root)) as client:
        mounted = await client.post("/api/runtime/mount-package", json={})
        assert mounted.status_code == 200, mounted.text
        try:
            listed = await client.get("/api/devices")
        finally:
            await client.post("/api/runtime/unload")

    assert listed.status_code == 200, listed.text
    cards = {device["name"]: device["topology_card"] for device in listed.json()["devices"]}
    assert cards["heater"]["declared_kind"] == "heater"
    assert cards["heater"]["declared_interfaces"] == ["IDevice"]


@pytest.mark.asyncio
@pytest.mark.slow
@pytest.mark.timeout(120)
async def test_a_check_run_on_a_server_without_the_users_package_runs_the_device_on_a_stand_in() -> None:
    """The package is only on the lab PC. The check run still runs to the end, and one event says which device stood in."""
    user_device_package.READINGS.clear()
    root = user_device_package.write_user_device_package(HEATER_ON_THE_LAB_PC_SETUP)

    async with started_daemon(create_app(package_root=root)) as client:
        mounted = await client.post("/api/runtime/mount-package", json={})
        assert mounted.status_code == 200, mounted.text
        try:
            submitted = await client.post("/api/executions", json={"workflow_name": "heat_one_plate", "run_mode": "CHECK_RUN"})
            assert submitted.status_code == 200, submitted.text
            status = await _status_at_the_end(client, submitted.json()["execution_id"])
            events = (await client.get("/api/events?limit=5000")).json()
        finally:
            await client.post("/api/runtime/unload")

    assert status == "completed"
    assert user_device_package.READINGS == [{}]
    assert [event["event_name"] for event in events if event["status"] == "ON_A_STAND_IN"] == ["DEVICE.heater.ON_A_STAND_IN"]
