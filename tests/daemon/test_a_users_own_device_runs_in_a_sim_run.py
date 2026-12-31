"""A SIM run sends a user's own device its commands on the user's simulator, never on the user's real driver."""

import asyncio
import importlib
import time
from pathlib import Path

import pytest
from httpx import AsyncClient

from orca.daemon.app import create_app, default_client_from_env
from orca.runtime.package_import import PackageImport
from orca.runtime.startup import PackageSetupStoreFactory
from orca.sdk.events import EventBus
from orca.sdk.package import build_system_from_package
from tests.daemon import user_device_package
from tests.daemon.started_daemon import started_daemon
from tests.memory_activity import memory_daemon_system, memory_labware_service, memory_ops_store, memory_unsaved_positions
from tests.real_device_path import the_real_device_path
from tests.user_driver_package import HEATER_SETUP, install_user_driver_package

_HEATER_ON_A_LAB_PC = HEATER_SETUP.replace('{"real"', '{"client": "lab_pc", "real"', 1)

_TERMINAL = frozenset({"completed", "partial_completed", "failed", "aborted"})


pytestmark = [pytest.mark.slow, pytest.mark.timeout(120)]


async def _status_at_the_end(client: AsyncClient, execution_id: str) -> str:
    deadline = time.monotonic() + 60.0
    while time.monotonic() < deadline:
        detail = await client.get(f"/api/executions/{execution_id}")
        assert detail.status_code == 200, detail.text
        status: str = detail.json()["status"]
        if status in _TERMINAL:
            return status
        await asyncio.sleep(0.2)
    raise AssertionError(f"sim run {execution_id} did not finish")


@pytest.mark.asyncio
async def test_a_sim_run_sends_a_users_commands_to_the_users_simulator(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    install_user_driver_package(tmp_path, monkeypatch)
    user_device_package.READINGS.clear()
    root = user_device_package.write_user_device_package(_HEATER_ON_A_LAB_PC)
    package = PackageImport(root)
    package.open()
    try:
        build = await build_system_from_package(
            package.name, PackageSetupStoreFactory(root, default_client=default_client_from_env()), memory_ops_store(),
            the_real_device_path().device_factory, event_bus=EventBus(),
            labware_service=memory_labware_service(), unsaved_positions=memory_unsaved_positions(),
        )
        injected = await memory_daemon_system(build.system)
        await injected.runtime.start()
        try:
            async with started_daemon(create_app(injected=injected)) as client:
                submitted = await client.post(
                    "/api/executions", json={"workflow_name": "heat_one_plate", "run_mode": "SIM", "sim_speedup": 1000.0},
                )
                assert submitted.status_code == 200, submitted.text
                status = await _status_at_the_end(client, submitted.json()["execution_id"])
        finally:
            await injected.runtime.shutdown(confirm=True)
    finally:
        package.close()

    drivers = importlib.import_module("bench_heater_package")
    assert status == "completed"
    assert drivers.SIM_COMMANDS == ["heat 40.0", "temperature"]
    assert drivers.REAL_COMMANDS == []
    assert user_device_package.READINGS == [{"celsius": 40.0}]
