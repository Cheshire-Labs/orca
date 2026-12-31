"""The server's default sim speed-up is read and set over REST, with or without a system mounted."""

import pytest
from httpx import AsyncClient

from orca.daemon.app import create_app
from tests.daemon.fixture_package import write_package
from tests.daemon.started_daemon import started_daemon

ROUTE = "/api/runtime/sim-speedup"


@pytest.fixture(autouse=True)
def _no_configured_default(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ORCA_SIM_SPEEDUP", raising=False)


async def test_the_default_reads_as_the_configured_one_before_anything_is_mounted(empty_client: AsyncClient) -> None:
    resp = await empty_client.get(ROUTE)
    assert resp.status_code == 200, resp.text
    assert resp.json() == {"sim_speedup": 100.0, "message": "100x faster than real time"}


async def test_a_set_default_is_the_one_read_back(empty_client: AsyncClient) -> None:
    changed = await empty_client.put(ROUTE, json={"sim_speedup": 0.5})
    assert changed.status_code == 200, changed.text
    assert changed.json() == {"sim_speedup": 0.5, "message": "2x slower than real time"}
    assert (await empty_client.get(ROUTE)).json()["sim_speedup"] == 0.5


@pytest.mark.parametrize("sent", ["60", "60.0", 60])
async def test_a_number_sent_as_text_or_as_a_whole_number_sets_the_default(empty_client: AsyncClient, sent: str | int) -> None:
    changed = await empty_client.put(ROUTE, json={"sim_speedup": sent})
    assert changed.status_code == 200, changed.text
    assert changed.json() == {"sim_speedup": 60.0, "message": "60x faster than real time"}


@pytest.mark.parametrize("off", ["off", "OFF", "Off"])
async def test_off_in_any_case_sets_the_default_to_no_waiting(empty_client: AsyncClient, off: str) -> None:
    changed = await empty_client.put(ROUTE, json={"sim_speedup": off})
    assert changed.status_code == 200, changed.text
    assert changed.json() == {"sim_speedup": None, "message": "does not wait"}


@pytest.mark.parametrize("body", [{"sim_speedup": 0}, {"sim_speedup": 1001}, {"sim_speedup": True}, {"sim_speedup": None}, {"sim_speedup": "fast"}, {"sim_speedup": "nan"}, {"sim_speedup": "5000"}, {}])
async def test_a_default_outside_the_range_is_refused_and_nothing_changes(empty_client: AsyncClient, body: dict[str, float | str | None]) -> None:
    resp = await empty_client.put(ROUTE, json=body)
    assert resp.status_code == 422, resp.text
    assert (await empty_client.get(ROUTE)).json()["sim_speedup"] == 100.0


async def test_a_set_default_paces_the_mounted_runtimes_operator_commands() -> None:
    app = create_app()
    write_package()
    async with started_daemon(app) as client:
        assert (await client.post("/api/runtime/mount-package", json={})).status_code == 200
        runtime = app.state.daemon.holder.runtime

        assert (await client.put(ROUTE, json={"sim_speedup": 0.5})).status_code == 200
        assert runtime.operator_sim_pacer().speedup == 0.5
        assert (await client.put(ROUTE, json={"sim_speedup": "off"})).status_code == 200
        assert runtime.operator_sim_pacer().speedup is None

        await client.post("/api/runtime/unload")
