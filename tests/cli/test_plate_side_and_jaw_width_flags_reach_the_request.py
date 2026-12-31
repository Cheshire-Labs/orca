"""The CLI flags for which way round a plate lands, which side a teachpoint's gripper is at, and the second jaw width
reach the request body the daemon receives."""

import json
from collections.abc import Iterator
from unittest.mock import MagicMock, patch

import httpx
import pytest
from pydantic import JsonValue
from typer.testing import CliRunner

from orca.cli.app import app
from tests.cli.fake_daemon_client import FakeDaemonClient

runner = CliRunner()
_NO_BLOCKERS: dict[str, JsonValue] = {"blockers": [], "blocker_count": 0, "blockers_fingerprint": "none"}


class _Daemon:
    """Answers the few routes these commands call and keeps each body it is sent."""

    def __init__(self) -> None:
        self.bodies: list[dict[str, JsonValue]] = []

    def handle(self, request: httpx.Request) -> httpx.Response:
        if request.method == "GET" and request.url.path.endswith("/labware-instances"):
            return httpx.Response(200, json={"labware": []})
        self.bodies.append(json.loads(request.content))
        if request.url.path.endswith("/move"):
            return httpx.Response(200, json={**_NO_BLOCKERS, "labware_id": "lw-1", "path": ["pad_2", "pad_1"], "movers": ["arm"]})
        if request.url.path.endswith("/edit-location"):
            return httpx.Response(200, json={**_NO_BLOCKERS, "status": "ok", "labware_id": "lw-1"})
        if request.url.path.endswith("/reset-location"):
            return httpx.Response(200, json={"status": "ok", "labware_id": "lw-1"})
        if request.url.path.endswith("/labware-instances"):
            return httpx.Response(200, json={**_NO_BLOCKERS, "labware": {
                "id": "lw-1", "name": "plate", "template_name": "plate", "labware_type": "plate_96",
            }})
        return httpx.Response(200, json={
            "total": 1, "created": 1, "updated": 0, "summary": "saved 1 teachpoints (1 created, 0 updated)",
        })


@pytest.fixture
def daemon(monkeypatch: pytest.MonkeyPatch) -> Iterator[_Daemon]:
    answering = _Daemon()
    client = FakeDaemonClient(httpx.MockTransport(answering.handle))
    monkeypatch.setattr("orca.cli.labware.get_client", lambda: client)
    monkeypatch.setattr("orca.cli.teachpoint.get_client", lambda: client)
    yield answering


@pytest.mark.parametrize(("flags", "turned"), [(["--turned"], True), (["--not-turned"], False), ([], None)])
def test_labware_move_sends_the_way_round_asked_for(daemon: _Daemon, flags: list[str], turned: bool | None) -> None:
    result = runner.invoke(app, ["labware", "move", "lw-1", "pad_1", *flags])

    assert result.exit_code == 0, result.output
    [body] = daemon.bodies
    assert body.get("turned") == turned


@pytest.mark.parametrize("verb", ["edit-location", "reset-location"])
@pytest.mark.parametrize(("flags", "sent"), [
    (["--not-turned"], {"turned": False, "held_by": None}),
    (["--held-by", "row_last"], {"turned": None, "held_by": "ROW_LAST"}),
    ([], {"turned": None, "held_by": None}),
])
def test_a_stated_position_sends_turned_and_held_by_as_given(
    daemon: _Daemon, verb: str, flags: list[str], sent: dict[str, JsonValue],
) -> None:
    result = runner.invoke(app, ["labware", verb, "lw-1", "arm/gripper", "--reason", "by hand", *flags])

    assert result.exit_code == 0, result.output
    [body] = daemon.bodies
    assert {"turned": body.get("turned"), "held_by": body.get("held_by")} == sent


def test_labware_register_sends_the_side_held(daemon: _Daemon) -> None:
    result = runner.invoke(app, ["labware", "register", "plate", "--location", "arm/gripper", "--held-by", "ROW_A"])

    assert result.exit_code == 0, result.output
    [body] = daemon.bodies
    assert (body.get("turned"), body.get("held_by")) == (None, "ROW_A")


def test_a_held_by_that_is_not_a_plate_side_is_refused_before_anything_is_sent(daemon: _Daemon) -> None:
    result = runner.invoke(app, ["labware", "edit-location", "lw-1", "arm/gripper", "--reason", "x", "--held-by", "W"])

    assert result.exit_code != 0
    assert daemon.bodies == []


def test_teachpoints_create_sends_the_gripper_side(daemon: _Daemon) -> None:
    result = runner.invoke(app, [
        "teachpoints", "create", "arm", "pad_1", "--coord-type", "cartesian", "--orientation", "right",
        "--coords", json.dumps({"x": 1.0, "y": 2.0, "z": 3.0, "yaw": 0.0, "pitch": 90.0, "roll": 180.0}),
        "--gripper-at", "ROW_A",
    ])

    assert result.exit_code == 0, result.output
    [body] = daemon.bodies
    teachpoints = body["teachpoints"]
    assert isinstance(teachpoints, list) and isinstance(teachpoints[0], dict)
    assert teachpoints[0]["gripper_at"] == "ROW_A"


def test_teachpoints_create_refuses_a_gripper_side_that_is_not_a_plate_side(daemon: _Daemon) -> None:
    result = runner.invoke(app, [
        "teachpoints", "create", "arm", "pad_1", "--coord-type", "cartesian", "--orientation", "right",
        "--coords", json.dumps({"x": 1.0, "y": 2.0, "z": 3.0, "yaw": 0.0, "pitch": 90.0, "roll": 180.0}),
        "--gripper-at", "W",
    ])

    assert result.exit_code != 0
    assert daemon.bodies == []


def test_labware_carry_sends_the_jaw_width_for_a_grip_by_a_row_side() -> None:
    client = MagicMock()
    client.labware_list.return_value = []
    with patch("orca.cli.labware.get_client", return_value=client):
        result = runner.invoke(app, ["labware", "carry", "lw-1", "--resource-length", "118"])

    assert result.exit_code == 0, result.output
    _labware_id, sent, _cleared = client.labware_set_carry_override.call_args.args
    assert sent.model_dump(exclude_none=True) == {"resource_length": 118.0}


def test_a_teachpoints_labware_override_sends_the_jaw_width_for_a_grip_by_a_row_side() -> None:
    client = MagicMock()
    with patch("orca.cli.teachpoint.get_client", return_value=client):
        runner.invoke(app, ["teachpoints", "labware", "set", "arm", "pad_1", "plate_96", "--resource-length", "118"])

    *_names, body = client.teachpoints_set_labware_override.call_args.args
    assert body.set.model_dump(exclude_none=True) == {"resource_length": 118.0}
