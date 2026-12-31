"""A thread's labware can be a plate the package describes by geometry in `labware/<name>.json`, with no PyLabRobot definition."""

import asyncio
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import pytest
from httpx import AsyncClient

from orca.daemon.app import create_app
from tests.daemon import described_plate_package as package
from tests.daemon.started_daemon import started_daemon

_TERMINAL = frozenset({"completed", "partial_completed", "failed", "aborted"})


@asynccontextmanager
async def _daemon_on_the_described_plate_package() -> AsyncIterator[AsyncClient]:
    package.RAN.clear()
    package.WELL_B3_HOLDS.clear()
    root = package.write_described_plate_package()
    async with started_daemon(create_app(package_root=root)) as client:
        mounted = await client.post("/api/runtime/mount-package", json={})
        assert mounted.status_code == 200, mounted.text
        try:
            yield client
        finally:
            await client.post("/api/runtime/unload")


async def _run_to_the_end(client: AsyncClient) -> None:
    submitted = await client.post("/api/executions", json={"workflow_name": "mix_a_culture_plate", "run_mode": "CHECK_RUN"})
    assert submitted.status_code == 200, submitted.text
    execution_id = submitted.json()["execution_id"]
    deadline = time.monotonic() + 60.0
    while time.monotonic() < deadline:
        detail = (await client.get(f"/api/executions/{execution_id}")).json()
        if detail["status"] in _TERMINAL:
            assert detail["status"] == "completed", detail["error"]
            return
        await asyncio.sleep(0.2)
    raise AssertionError("mix_a_culture_plate did not finish")


@pytest.mark.asyncio
@pytest.mark.slow
@pytest.mark.timeout(120)
async def test_a_check_run_moves_a_described_plate_to_a_shaker_and_on_to_its_end_pad() -> None:
    async with _daemon_on_the_described_plate_package() as client:
        await _run_to_the_end(client)

    assert package.RAN == ["mix"]


@pytest.mark.asyncio
@pytest.mark.slow
@pytest.mark.timeout(120)
async def test_an_action_reads_a_well_of_the_described_plate() -> None:
    async with _daemon_on_the_described_plate_package() as client:
        await _run_to_the_end(client)

    assert package.WELL_B3_HOLDS == [3400.0]


@pytest.mark.asyncio
async def test_the_catalog_lists_the_packages_plate_as_an_operator_plate() -> None:
    async with _daemon_on_the_described_plate_package() as client:
        entry = (await client.get(f"/api/labware-catalog/{package.PLATE_TYPE}")).json()

    assert entry["category"] == "plate"
    assert entry["source"] == "operator_custom"
