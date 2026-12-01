"""A tube's volume, set by an operator, is still there after an unload, a remount and a daemon restart."""

import pytest
from cheshire_drivers.liquid_handler_models import TROUGH_WELL_ID
from httpx import AsyncClient

from orca.daemon.app import create_app
from tests.daemon import vial_package
from tests.daemon.started_daemon import started_daemon

_TUBE_TYPE = "Cor_Falcon_tube_15mL_Vb"


async def _mount(client: AsyncClient) -> None:
    (await client.post("/api/runtime/mount-package", json={})).raise_for_status()


async def _volumes_of(client: AsyncClient, labware_id: str) -> dict[str, float]:
    contents = await client.get(f"/api/labware-instances/{labware_id}/contents")
    contents.raise_for_status()
    return contents.json()["volumes"]


@pytest.mark.asyncio
async def test_a_tubes_volume_survives_an_unload_and_a_daemon_restart() -> None:
    root = vial_package.write_vial_package()

    async with started_daemon(create_app(package_root=root)) as client:
        await _mount(client)
        registered = await client.post("/api/labware-instances", json={"labware_type": _TUBE_TYPE})
        registered.raise_for_status()
        tube_id = registered.json()["labware"]["id"]
        (await client.put(
            f"/api/labware-instances/{tube_id}/well-volumes",
            json={"well_volumes": {TROUGH_WELL_ID: 900.0}, "reason": "measured"},
        )).raise_for_status()
        (await client.post("/api/runtime/unload", json={})).raise_for_status()

        await _mount(client)
        assert await _volumes_of(client, tube_id) == {TROUGH_WELL_ID: 900.0}
        (await client.post("/api/runtime/unload", json={})).raise_for_status()

    async with started_daemon(create_app(package_root=root)) as client:
        await _mount(client)
        assert await _volumes_of(client, tube_id) == {TROUGH_WELL_ID: 900.0}
        (await client.post("/api/runtime/unload", json={})).raise_for_status()
