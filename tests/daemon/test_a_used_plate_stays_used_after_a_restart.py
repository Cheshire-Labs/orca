"""A plate a run took stays used after the daemon restarts, so the next run does not take it as new."""

import shutil
from pathlib import Path

import pytest
from httpx import AsyncClient

from orca.daemon.app import create_app
from orca.resource_models.labware import LabwareInstance
from orca.runtime.system_runtime import SystemRuntime
from tests.daemon.started_daemon import started_daemon

_PACKAGE = Path(__file__).resolve().parents[2] / "examples" / "simple_venus_example"
_START = "plate_pad_1"


async def _mounted(client: AsyncClient) -> None:
    (await client.post("/api/runtime/mount-package", json={})).raise_for_status()


@pytest.mark.slow
async def test_a_plate_a_run_took_is_not_offered_to_the_next_run_after_a_restart(tmp_path: Path) -> None:
    package = tmp_path / "simple_venus_example"
    shutil.copytree(_PACKAGE, package)
    plate = LabwareInstance("sample_plate", "Thermo_Nunc_96_well_plate_1300uL_Rb")

    first = create_app(package_root=package)
    async with started_daemon(first) as client:
        activity = first.state.daemon.activity
        await activity.labware.register(plate)
        await activity.labware.update_location(plate.id, _START)
        await activity.labware.mark_used_by(plate, "an-earlier-run")

    second = create_app(package_root=package)
    async with started_daemon(second) as client:
        await _mounted(client)
        runtime: SystemRuntime = second.state.daemon.holder.runtime
        start = runtime.system.system_map.get_location(_START)
        assert start.labware is not None and start.labware.id == plate.id
        assert start.labware.used_by_execution_id == "an-earlier-run"
        assert runtime._admission.an_unused_plate_at(start, "sample_plate") is None
        read = (await client.get(f"/api/labware-instances/{plate.id}")).raise_for_status().json()
        assert read["labware"]["used_by_execution_id"] == "an-earlier-run"
        (await client.post("/api/runtime/unload", json={})).raise_for_status()
