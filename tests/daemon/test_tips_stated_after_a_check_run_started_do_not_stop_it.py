"""A check run reads the copy of the record made when it started, so a head stated later does not reach it."""

import asyncio
import shutil
import time
from pathlib import Path

import pytest
from httpx import AsyncClient
from pydantic import JsonValue

from orca.daemon.app import create_app
from orca.operations.execution_models import GetExecutionDetailResponse
from tests.daemon.started_daemon import started_daemon

pytestmark = [pytest.mark.slow, pytest.mark.timeout(120)]

_EXAMPLE = Path(__file__).resolve().parents[2] / "examples" / "index_plate_pairing"
_RUN: dict[str, JsonValue] = {"workflow_name": "index_plate_pairing", "run_mode": "CHECK_RUN"}


async def _detail(client: AsyncClient, execution_id: str) -> GetExecutionDetailResponse:
    answer = await client.get(f"/api/executions/{execution_id}")
    assert answer.status_code == 200, answer.text
    return GetExecutionDetailResponse.model_validate(answer.json())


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


async def test_tips_stated_after_a_check_run_started_do_not_stop_it(tmp_path: Path) -> None:
    shutil.copytree(_EXAMPLE, tmp_path / "pkg")
    async with started_daemon(create_app(package_root=tmp_path / "pkg")) as client:
        assert (await client.post("/api/runtime/mount-package", json={})).status_code == 200
        try:
            first = await _start(client)
            stated = await client.put("/api/liquid-handlers/tag_station/mounted-tips", json={
                "mounted": [{"channel": 0, "tip_rack": "tips", "position": "A1"}],
            })
            assert stated.status_code == 200, stated.text

            assert await _status_at_the_end(client, first) == "completed"
        finally:
            await client.post("/api/runtime/unload", json={})
