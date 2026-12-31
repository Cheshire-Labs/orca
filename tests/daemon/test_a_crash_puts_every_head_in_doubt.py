"""A daemon that starts after the last one stopped with a run going puts every head in doubt; a plain restart does not."""

import shutil
from collections.abc import Awaitable, Callable
from datetime import datetime, timezone
from pathlib import Path

import pytest

from orca.daemon.app import ActivityDatabase, create_app
from orca.runtime.activity_database import state_db_path
from orca.runtime.runtime_interface import ISystemRuntime
from orca.state.records import ObservationGapCause
from tests.daemon.started_daemon import started_daemon

pytestmark = pytest.mark.timeout(120)

_EXAMPLE = Path(__file__).resolve().parents[2] / "examples" / "simple_venus_example"


async def _mounted(package: Path, then: Callable[[ISystemRuntime], Awaitable[None]]) -> None:
    app = create_app(package_root=package)
    async with started_daemon(app) as client:
        assert (await client.post("/api/runtime/mount-package", json={})).status_code == 200
        try:
            await then(app.state.daemon.holder.runtime)
        finally:
            await client.post("/api/runtime/unload")


async def _a_daemon_stated_the_head_empty(package: Path) -> None:
    async def _state_it(runtime: ISystemRuntime) -> None:
        await runtime.system.mounted_tips.assert_mounted("ml_star", {})

    await _mounted(package, _state_it)


async def _it_left_a_run_going(package: Path) -> None:
    activity = ActivityDatabase(state_db_path(package))
    await activity.open()
    activity.execution_records.record_running("exec-1", "example_workflow", datetime.now(timezone.utc))
    await activity.execution_records.flush_pending()
    await activity.aclose()


async def _head_gaps_in_the_next_daemon(package: Path) -> frozenset[ObservationGapCause]:
    gaps: list[frozenset[ObservationGapCause]] = []

    async def _read(runtime: ISystemRuntime) -> None:
        gaps.append((await runtime.system.mounted_tips.of("ml_star")).gaps)

    await _mounted(package, _read)
    return gaps[0]


@pytest.fixture
def package(tmp_path: Path) -> Path:
    return Path(shutil.copytree(_EXAMPLE, tmp_path / "pkg"))


async def test_a_start_after_a_crash_puts_the_head_in_doubt(package: Path) -> None:
    await _a_daemon_stated_the_head_empty(package)
    await _it_left_a_run_going(package)

    assert await _head_gaps_in_the_next_daemon(package) == {ObservationGapCause.RUNTIME_CRASHED}


async def test_a_plain_restart_leaves_the_head_only_unwatched(package: Path) -> None:
    await _a_daemon_stated_the_head_empty(package)

    assert await _head_gaps_in_the_next_daemon(package) == {ObservationGapCause.RUNTIME_RESTART}
