"""A thread's labware can be one vial that the package describes by size and volume in `labware/<name>.json`."""

import asyncio
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import pytest
from httpx import AsyncClient

from orca.daemon.app import create_app
from tests.daemon import vial_package as package
from tests.daemon.started_daemon import started_daemon

_TERMINAL = frozenset({"completed", "partial_completed", "failed", "aborted"})


@asynccontextmanager
async def _daemon_on_the_vial_package() -> AsyncIterator[AsyncClient]:
    package.RAN.clear()
    package.VIAL_HOLDS.clear()
    root = package.write_vial_package()
    async with started_daemon(create_app(package_root=root)) as client:
        mounted = await client.post("/api/runtime/mount-package", json={})
        assert mounted.status_code == 200, mounted.text
        try:
            yield client
        finally:
            await client.post("/api/runtime/unload")


async def _run_to_the_end(client: AsyncClient, run_mode: str) -> None:
    submitted = await client.post("/api/executions", json={"workflow_name": "mix_a_vial", "run_mode": run_mode})
    assert submitted.status_code == 200, submitted.text
    execution_id = submitted.json()["execution_id"]
    deadline = time.monotonic() + 60.0
    while time.monotonic() < deadline:
        detail = (await client.get(f"/api/executions/{execution_id}")).json()
        if detail["status"] in _TERMINAL:
            assert detail["status"] == "completed", detail["error"]
            return
        await asyncio.sleep(0.2)
    raise AssertionError("mix_a_vial did not finish")


@pytest.mark.asyncio
@pytest.mark.slow
@pytest.mark.timeout(120)
async def test_a_check_run_moves_a_vial_to_a_device_and_on_to_its_end_pad() -> None:
    async with _daemon_on_the_vial_package() as client:
        await _run_to_the_end(client, "CHECK_RUN")

    assert package.RAN == ["mix"]


@pytest.mark.asyncio
@pytest.mark.slow
@pytest.mark.timeout(120)
async def test_an_action_reads_its_vial_through_ctx_tube() -> None:
    async with _daemon_on_the_vial_package() as client:
        await _run_to_the_end(client, "CHECK_RUN")

    assert package.VIAL_HOLDS == [2000.0]


@pytest.mark.asyncio
async def test_the_catalog_lists_the_packages_vial_as_a_tube() -> None:
    async with _daemon_on_the_vial_package() as client:
        entry = (await client.get(f"/api/labware-catalog/{package.VIAL_TYPE}")).json()

    assert entry["category"] == "tube"
    assert entry["source"] == "operator_custom"
    assert entry["geometry"]["max_volume"] == 2000.0


@pytest.mark.asyncio
async def test_an_operator_adds_a_vial_by_size_and_volume() -> None:
    scintillation_vial = {
        "category": "tube", "labware_type": "vial_20mL_28x61", "display_name": "20 mL scintillation vial",
        "size_x": 28.0, "size_y": 28.0, "size_z": 61.0, "max_volume": 20000.0,
    }
    async with _daemon_on_the_vial_package() as client:
        added = await client.post("/api/labware-catalog", json={
            "labware_type": "vial_20mL_28x61", "display_name": "20 mL scintillation vial",
            "category": "tube", "geometry": scintillation_vial,
        })
        read = await client.get("/api/labware-catalog/vial_20mL_28x61")

    assert added.status_code == 201, added.text
    assert read.json()["category"] == "tube"
    assert read.json()["geometry"] == scintillation_vial


@pytest.mark.asyncio
async def test_a_vial_with_no_volume_is_refused_when_it_is_added() -> None:
    async with _daemon_on_the_vial_package() as client:
        added = await client.post("/api/labware-catalog", json={
            "labware_type": "bad_vial", "display_name": "No volume", "category": "tube",
            "geometry": {
                "category": "tube", "labware_type": "bad_vial", "display_name": "No volume",
                "size_x": 12.0, "size_y": 12.0, "size_z": 32.0,
            },
        })

    assert added.status_code == 422, added.text
