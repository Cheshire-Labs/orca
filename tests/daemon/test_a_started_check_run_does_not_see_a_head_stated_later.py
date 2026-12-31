"""A check run reads the copy of the record made when it started, so a head stated later reaches only the next check run.

A check run stops at a vendor method only when its copy says tips are on the head, and its refusal says to start it again.
"""

import asyncio
import shutil
import time
from pathlib import Path

import pytest
from httpx import AsyncClient
from pydantic import JsonValue

from orca.daemon.app import create_app
from orca.operations.events import EventListResponse
from orca.operations.execution_models import GetExecutionDetailResponse
from orca.operations.wire_models import ThreadSnapshotResponse
from tests.daemon.started_daemon import started_daemon

pytestmark = [pytest.mark.slow, pytest.mark.timeout(120)]

_EXAMPLE = Path(__file__).resolve().parents[2] / "examples" / "index_plate_pairing"
_RUN: dict[str, JsonValue] = {"workflow_name": "index_plate_pairing", "run_mode": "CHECK_RUN"}


async def _detail(client: AsyncClient, execution_id: str) -> GetExecutionDetailResponse:
    answer = await client.get(f"/api/executions/{execution_id}")
    assert answer.status_code == 200, answer.text
    return GetExecutionDetailResponse.model_validate(answer.json())


async def _until(client: AsyncClient, execution_id: str, event_name: str, times: int = 1) -> None:
    """Poll the run's events until `event_name` has been sent `times` times."""
    deadline = time.monotonic() + 60.0
    while time.monotonic() < deadline:
        events = await client.get("/api/events", params={"execution_id": execution_id, "limit": 1000})
        assert events.status_code == 200, events.text
        if [event.event_name for event in EventListResponse.model_validate(events.json()).root].count(event_name) >= times:
            return
        await asyncio.sleep(0.3)
    raise AssertionError(f"{event_name} was not sent {times} time(s)")


async def _status_at_the_end(client: AsyncClient, execution_id: str) -> str:
    deadline = time.monotonic() + 60.0
    while time.monotonic() < deadline:
        status = (await _detail(client, execution_id)).status
        if status in ("completed", "partial_completed", "failed", "aborted"):
            return status
        await asyncio.sleep(0.3)
    raise AssertionError(f"{execution_id} did not finish")


async def _start(client: AsyncClient) -> str:
    submitted = await client.post("/api/executions", json=_RUN)
    assert submitted.status_code == 200, submitted.text
    return str(submitted.json()["execution_id"])


async def _stopped_at_the_head(client: AsyncClient, execution_id: str) -> str:
    deadline = time.monotonic() + 60.0
    stopped: list[ThreadSnapshotResponse] = []
    while not stopped and time.monotonic() < deadline:
        await asyncio.sleep(0.3)
        detail = await _detail(client, execution_id)
        stopped = [t for t in detail.threads if "the record says tips are on it" in (t.last_error or "")]
    assert len(stopped) == 1, stopped
    assert "abort that run and start it again" in (stopped[0].last_error or "")
    return stopped[0].id


async def test_a_head_stated_after_a_check_run_started_reaches_only_the_next_check_run(tmp_path: Path) -> None:
    shutil.copytree(_EXAMPLE, tmp_path / "pkg")
    async with started_daemon(create_app(package_root=tmp_path / "pkg")) as client:
        assert (await client.post("/api/runtime/mount-package", json={})).status_code == 200
        try:
            tips = await client.put("/api/liquid-handlers/tag_station/mounted-tips", json={
                "mounted": [{"channel": 0, "tip_rack": "tips", "position": "A1"}],
            })
            assert tips.status_code == 200, tips.text
            first = await _start(client)
            thread_id = await _stopped_at_the_head(client, first)

            stated = await client.put("/api/liquid-handlers/tag_station/mounted-tips", json={"mounted": []})
            assert stated.status_code == 200, stated.text
            retried = await client.post(
                f"/api/executions/{first}/threads/{thread_id}/recover", json={"decision": "RETRY"},
            )
            assert retried.status_code == 200, retried.text
            await _until(client, first, f"THREAD.{thread_id}.PAUSED", times=2)

            for confirm in (False, True):
                stop = await client.post(f"/api/executions/{first}/stop", json={"confirm": confirm})
                assert stop.status_code == 200, stop.text
            second = await _start(client)
            assert await _status_at_the_end(client, second) == "completed"
        finally:
            await client.post("/api/runtime/unload", json={})
