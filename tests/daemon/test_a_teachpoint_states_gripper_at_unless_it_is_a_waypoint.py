"""Every teachpoint Orca saves states gripper_at, but a waypoint has none, and one mover has at most one teachpoint
per gripper_at per elbow side at a site."""

import logging
from collections.abc import AsyncIterator

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient, Response
from pydantic import JsonValue

from cheshire_drivers.plate_side import PlateSide
from cheshire_drivers.teachpoints import AccessConfig, CartesianCoordinates, Teachpoint
from orca.daemon.app import create_app
from orca.sdk.system import ResourceRegistry, SystemMap
from orca.resource_models.location import Location
from orca.resource_models.plate_pad import PlatePad
from tests.memory_activity import memory_daemon_system
from tests.setup_package import package_stores, with_teachpoints, write_teachpoints
from tests.test_helpers import make_transporter_with_driver
from tests.test_system_runtime import _build_simple_system
from cheshire_drivers import SimTransporterDriver

_COORDS = {"x": 1.0, "y": 2.0, "z": 3.0, "yaw": 0.0, "pitch": 90.0, "roll": 180.0}


def _row(name: str, **over: JsonValue) -> dict[str, JsonValue]:
    row: dict[str, JsonValue] = {
        "position_id": name, "coord_type": "cartesian", "coords": dict(_COORDS),
        "access_config_name": "vert_a", "orientation": "right",
    }
    row.update(over)
    return row


async def _create(client: AsyncClient, *rows: dict[str, JsonValue]) -> Response:
    return await client.post("/api/teachpoints/robot1", json={"teachpoints": list(rows)})


@pytest_asyncio.fixture
async def client() -> AsyncIterator[AsyncClient]:
    """robot1 reaches the sites pad1, pad2 and shaker1."""
    system, _ = await _build_simple_system()
    injected = await memory_daemon_system(system)
    runtime = injected.runtime
    await runtime.start()
    try:
        async with AsyncClient(transport=ASGITransport(app=create_app(injected=injected)), base_url="http://d") as c:
            await c.post("/api/access-configs", json={
                "name": "vert_a", "access_type": "vertical", "gripper_offset": 20.0,
                "vertical_clearance": 20.0, "horizontal_clearance": 100.0,
            })
            yield c
    finally:
        if runtime.state.name == "RUNNING":
            await runtime.shutdown(confirm=True)


async def _read(client: AsyncClient, name: str) -> dict[str, JsonValue]:
    got = await client.get(f"/api/teachpoints/robot1/{name}")
    assert got.status_code == 200, got.text
    body = got.json()
    assert isinstance(body, dict)
    return body


async def test_a_teachpoint_at_a_site_reads_back_its_gripper_at(client: AsyncClient) -> None:
    assert (await _create(client, _row("pad1_flipped", site="pad1", gripper_at="COLUMN_LAST"))).status_code == 201

    assert (await _read(client, "pad1_flipped"))["gripper_at"] == "COLUMN_LAST"


async def test_a_waypoint_reads_back_no_gripper_at(client: AsyncClient) -> None:
    assert (await _create(client, _row("above_the_deck"))).status_code == 201

    assert (await _read(client, "above_the_deck"))["gripper_at"] is None


async def test_a_gripper_at_given_for_a_waypoint_is_refused(client: AsyncClient) -> None:
    refused = await _create(client, _row("above_the_deck", gripper_at="COLUMN_1"))

    assert refused.status_code == 422
    assert "waypoint" in refused.text
    assert (await client.get("/api/teachpoints/robot1/above_the_deck")).status_code == 404


async def test_a_second_teachpoint_for_one_grip_and_elbow_side_at_a_site_is_refused_naming_the_first(
    client: AsyncClient,
) -> None:
    assert (await _create(client, _row("pad1_a", site="pad1", gripper_at="ROW_A"))).status_code == 201

    refused = await _create(client, _row("pad1_b", site="pad1", gripper_at="ROW_A"))

    assert refused.status_code == 422
    assert "'pad1_a'" in refused.text


async def test_the_same_grip_on_the_other_elbow_side_is_saved(client: AsyncClient) -> None:
    assert (await _create(client, _row("pad1_a", site="pad1", gripper_at="ROW_A"))).status_code == 201

    saved = await _create(client, _row("pad1_b", site="pad1", gripper_at="ROW_A", orientation="left"))

    assert saved.status_code == 201, saved.text


async def test_an_update_that_moves_a_teachpoint_onto_a_taken_grip_is_refused(client: AsyncClient) -> None:
    assert (await _create(client, _row("pad1_a", site="pad1", gripper_at="ROW_A"))).status_code == 201
    assert (await _create(client, _row("pad1_b", site="pad1", gripper_at="ROW_LAST"))).status_code == 201

    refused = await client.put("/api/teachpoints/robot1/pad1_b", json={
        "coords": _COORDS, "gripper_at": "ROW_A", "update_gripper_at": True,
    })

    assert refused.status_code == 422, refused.text
    assert "'pad1_a'" in refused.text


def _taught(name: str, *, gripper_at: PlateSide, elbow: str | None, site: str = "pad_1") -> Teachpoint:
    return Teachpoint(
        position_id=name, coordinates=CartesianCoordinates(x=1.0, y=0.0, z=50.0, yaw=0.0, pitch=90.0, roll=0.0),
        orientation=elbow or "left", access=AccessConfig(name="default_vertical", access_type="vertical"),
        gripper_at=gripper_at, site=site,
    )


async def test_a_file_edited_by_hand_with_two_teachpoints_for_one_grip_loads_and_warns_once_for_the_site(
    caplog: pytest.LogCaptureFixture,
) -> None:
    stores = package_stores()
    arm = with_teachpoints(
        make_transporter_with_driver("arm", SimTransporterDriver("arm")),
        write_teachpoints(stores, "arm", [
            _taught("pad_1_a", gripper_at=PlateSide.COLUMN_1, elbow="left"),
            _taught("pad_1_b", gripper_at=PlateSide.COLUMN_1, elbow="left"),
            _taught("pad_1_c", gripper_at=PlateSide.COLUMN_1, elbow="right"),
        ]),
    )
    registry = ResourceRegistry()
    registry.add_resource(arm)
    system_map = SystemMap(registry)
    await system_map.add_location(Location("pad_1", PlatePad("pad_1")))

    with caplog.at_level(logging.WARNING, logger="orca"):
        await system_map.initialize_transporters()

    warnings = [r.getMessage() for r in caplog.records if "same gripper_at and elbow side" in r.getMessage()]
    assert warnings == [
        "Teachpoints: arm has more than one teachpoint with the same gripper_at and elbow side at pad_1: "
        "pad_1_a, pad_1_b. Orca uses the first of each by name; give the others another gripper_at or elbow side, "
        "or delete them."
    ]
    assert tuple(system_map.gripper_sides("arm", "pad_1")) == (PlateSide.COLUMN_1,)

