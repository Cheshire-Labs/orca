"""A thread's code after `yield method` runs when that method has finished, so it can pick the next method
from what the method's action found."""

import asyncio
import time

import pytest

from orca.daemon.app import create_app
from tests.daemon import decide_in_the_thread_package as package
from tests.daemon.started_daemon import started_daemon

_TERMINAL = frozenset({"completed", "partial_completed", "failed", "aborted"})


pytestmark = [pytest.mark.slow, pytest.mark.timeout(120)]


@pytest.mark.asyncio
async def test_a_thread_picks_its_second_method_from_what_the_first_methods_action_found() -> None:
    package.FOUND.clear()
    package.RAN.clear()
    root = package.write_decide_in_the_thread_package()

    async with started_daemon(create_app(package_root=root)) as client:
        mounted = await client.post("/api/runtime/mount-package", json={})
        assert mounted.status_code == 200, mounted.text
        try:
            submitted = await client.post("/api/executions", json={"workflow_name": "decide_in_the_thread", "run_mode": "CHECK_RUN"})
            assert submitted.status_code == 200, submitted.text
            execution_id = submitted.json()["execution_id"]
            deadline = time.monotonic() + 60.0
            status = ""
            while status not in _TERMINAL and time.monotonic() < deadline:
                status = (await client.get(f"/api/executions/{execution_id}")).json()["status"]
                await asyncio.sleep(0.2)
        finally:
            await client.post("/api/runtime/unload")

    assert status == "completed"
    assert package.RAN == ["long_shake"]
