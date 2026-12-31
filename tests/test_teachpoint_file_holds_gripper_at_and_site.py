"""A teachpoint file entry states its grip and the position it reaches."""

import json
from pathlib import Path

import pytest

from cheshire_drivers.plate_side import PlateSide
from cheshire_drivers.teachpoints import AccessConfig, CartesianCoordinates, Teachpoint

from orca.runtime.setup_file_stores import TeachpointFileStore
from orca.runtime.setup_files import SetupFileError
from tests.setup_package import fresh_teachpoints

_ACCESS = AccessConfig(
    name="default_vertical", access_type="vertical",
    gripper_offset=20.0, vertical_clearance=20.0, horizontal_clearance=100.0,
)


def _teachpoint(name: str, *, gripper_at: PlateSide = PlateSide.COLUMN_1, site: str | None = None) -> Teachpoint:
    return Teachpoint(
        position_id=name,
        coordinates=CartesianCoordinates(x=1.0, y=2.0, z=3.0, yaw=0.0, pitch=0.0, roll=0.0),
        orientation="left", access=_ACCESS, gripper_at=gripper_at, site=site,
    )


def _file_of(store: TeachpointFileStore) -> Path:
    return store._path


async def test_grip_and_site_are_read_back_as_written() -> None:
    store = fresh_teachpoints([_ACCESS])
    await store.add(_teachpoint("pad_1_landscape", gripper_at=PlateSide.ROW_LAST, site="pad_1"))

    read = await store.get("pad_1_landscape")

    assert read is not None
    assert read.gripper_at is PlateSide.ROW_LAST
    assert read.site == "pad_1"
    assert read.reaches == "pad_1"


async def test_every_teachpoint_orca_saves_states_its_gripper_at_even_column_1() -> None:
    store = fresh_teachpoints([_ACCESS])
    await store.add(_teachpoint("pad_1"))

    entry = json.loads(_file_of(store).read_text())["pad_1"]

    assert entry["gripper_at"] == "COLUMN_1"
    assert "site" not in entry


async def test_a_waypoint_is_saved_with_no_gripper_at() -> None:
    store = fresh_teachpoints([_ACCESS])
    await store.add(_teachpoint("above_the_deck"), waypoint=True)
    await store.update(_teachpoint("above_the_deck"), waypoint=True)

    entry = json.loads(_file_of(store).read_text())["above_the_deck"]

    assert "gripper_at" not in entry


async def test_an_entry_with_no_gripper_at_written_by_hand_reads_as_column_1() -> None:
    store = fresh_teachpoints([_ACCESS])
    await store.add(_teachpoint("pad_1"))
    path = _file_of(store)
    entries = json.loads(path.read_text())
    del entries["pad_1"]["gripper_at"]
    path.write_text(json.dumps(entries))

    read = await store.get("pad_1")

    assert read is not None
    assert read.gripper_at is PlateSide.COLUMN_1


async def test_an_entry_with_no_gripper_at_is_column_1_and_reaches_its_own_name() -> None:
    store = fresh_teachpoints([_ACCESS])
    await store.add(_teachpoint("pad_1"))

    read = await store.get("pad_1")

    assert read is not None
    assert read.gripper_at is PlateSide.COLUMN_1
    assert read.reaches == "pad_1"


async def test_a_gripper_at_that_is_not_one_of_the_four_refuses_the_file() -> None:
    store = fresh_teachpoints([_ACCESS])
    await store.add(_teachpoint("pad_1"))
    path = _file_of(store)
    entries = json.loads(path.read_text())
    entries["pad_1"]["gripper_at"] = "NW"
    path.write_text(json.dumps(entries))

    with pytest.raises(SetupFileError, match="gripper_at"):
        await store.get("pad_1")
