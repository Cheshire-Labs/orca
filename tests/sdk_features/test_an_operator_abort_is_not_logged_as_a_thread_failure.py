"""An operator abort stops the run's entry threads; the log says they were stopped, not that they failed."""

import asyncio
import logging

import pytest

import orca.orca as orca
from tests.sdk_features.event_world import event_workflow
from tests.sdk_features.kit import build_world, close_world, new_lab, speeds, submit, wait_for_the_end
from tests.test_helpers import wait_until

pytestmark = [pytest.mark.asyncio, pytest.mark.timeout(120)]


async def test_an_aborted_entry_thread_is_logged_as_stopped(caplog: pytest.LogCaptureFixture) -> None:
    lab = new_lab()
    world = await build_world(
        lab, event_workflow(lab, asyncio.Event(), "x", lambda _: orca.on("go"), name="never_released"),
    )
    try:
        execution_id = await submit(world)
        await wait_until(lambda: speeds(world, "shaker_1") == [100.0], timeout=60)

        with caplog.at_level(logging.INFO, logger="orca"):
            await world.runtime.stop_execution(execution_id)
            await world.runtime.stop_execution(execution_id, confirm=True)
            await wait_for_the_end(world, execution_id)

        entry_lines = [r for r in caplog.records if r.getMessage().startswith("Entry thread")]
        assert entry_lines, "nothing was logged about the entry threads the abort stopped"
        assert all(r.levelno == logging.INFO and "was stopped" in r.getMessage() for r in entry_lines), [
            (r.levelname, r.getMessage()) for r in entry_lines
        ]
    finally:
        await close_world(world)
