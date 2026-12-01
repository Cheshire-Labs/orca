"""A check run of a vial workflow, on an arm whose setup file says it holds only plates, pauses at the first move and says why.

No device is sent a command first: not the arm, and not the devices at either end of the move.
"""

import asyncio
import json
import time

import pytest

from orca.daemon.app import create_app
from tests.daemon import vial_package as package
from tests.daemon.started_daemon import started_daemon


@pytest.mark.asyncio
async def test_the_vials_thread_pauses_at_its_first_move_with_the_arms_grip_range() -> None:
    package.RAN.clear()
    root = package.write_vial_package()
    (root / "devices").mkdir(exist_ok=True)
    (root / "devices" / "robot1.json").write_text(
        json.dumps({"grip_range": {"min_mm": 60, "max_mm": 130}}), encoding="utf-8",
    )

    async with started_daemon(create_app(package_root=root)) as client:
        mounted = await client.post("/api/runtime/mount-package", json={})
        assert mounted.status_code == 200, mounted.text
        try:
            submitted = await client.post("/api/executions", json={"workflow_name": "mix_a_vial", "run_mode": "CHECK_RUN"})
            assert submitted.status_code == 200, submitted.text
            execution_id = submitted.json()["execution_id"]
            deadline = time.monotonic() + 60.0
            threads: list[dict[str, str | None]] = []
            while time.monotonic() < deadline and not any(thread["status"] == "PAUSED" for thread in threads):
                threads = (await client.get(f"/api/executions/{execution_id}")).json()["threads"]
                await asyncio.sleep(0.2)
            events = (await client.get("/api/events?limit=5000")).json()
        finally:
            await client.post("/api/runtime/unload")

    [thread] = threads
    assert thread["status"] == "PAUSED"
    assert thread["pause_site"] == "MOVE"
    assert thread["current_location"] == "pad1"
    assert thread["last_error"] == (
        "Arm 'robot1' cannot hold vial_2mL_12x32: it is gripped at 12 mm, and the gripper holds 60 to 130 mm "
        "(grip_range in devices/robot1.json). If the width is wrong, set resource_width in the labware's grip profile."
    )
    assert package.RAN == []
    commands = [
        event["event_name"] for event in events
        if event["entity_type"] == "COMMAND" and event["execution_id"] == execution_id
    ]
    assert commands == []
