"""Guard: reservations, deadlock detection and saved positions keep to their side of plate orientation.

Two rules, checked as source TEXT.

1. Nothing under `system/reservation_manager/` names an orientation or a grip. The route search hands the planner
   position lists, so a deadlock is still a question about positions and nothing else.
2. No engine code saves a labware's position without its orientation. The store defaults it to the reference
   way, and a call that leaves it out would put a turned plate back the reference way on the next restart.

Each scan has a positive control and a negative control: a text scanner over a clean tree passes whether or not it
works.
"""

import re
from pathlib import Path

import pytest

from cheshire_source_text import code_lines, code_lines_of, python_files

_SRC = Path(__file__).resolve().parents[1] / "src" / "orca"
_RESERVATIONS = _SRC / "system" / "reservation_manager"

_NAMES_ORIENTATION = re.compile(r"orientation|PlateOrientation|PlateSide|gripper_at|ArmReach|PlateRoute", re.IGNORECASE)

# A call with exactly two arguments: the labware and the position, and no orientation.
_SAVES_NO_ORIENTATION = re.compile(r"\.update_location\(\s*[^,()]+,\s*[^,()]+,?\s*\)")

# Not engine code: the checks every labware store must pass, one of which saves a position with no orientation
# to pin that it is saved the reference way.
_NOT_THE_ENGINE = {_SRC / "store_contract.py"}


def test_reservations_and_deadlocks_never_name_an_orientation() -> None:
    offenders = [
        f"{path.relative_to(_SRC)}:{line.lineno}: {line.text.strip()}"
        for path in python_files(_RESERVATIONS)
        for line in code_lines_of(path)
        if _NAMES_ORIENTATION.search(line.text)
    ]
    assert not offenders, (
        "the reservation manager named an orientation or a grip; routes reach it as position lists, so ask the "
        "route search instead:\n" + "\n".join(offenders)
    )


def test_no_engine_code_saves_a_position_without_its_orientation() -> None:
    offenders = [
        f"{path.relative_to(_SRC)}:{line.lineno}: {line.text.strip()}"
        for path in python_files(_SRC) if path not in _NOT_THE_ENGINE
        for line in code_lines_of(path)
        if _SAVES_NO_ORIENTATION.search(line.text)
    ]
    assert not offenders, (
        "a position is saved with no orientation, which saves it the reference way; pass the labware's "
        "orientation:\n"
        + "\n".join(offenders)
    )


def test_the_scans_have_something_to_scan() -> None:
    assert python_files(_RESERVATIONS), "the reservation manager moved; this guard is scanning nothing"


@pytest.mark.parametrize("shape", [
    "if labware.orientation is PlateOrientation():",
    "reach = ArmReach(pick_through, place_through)",
    "self._gripper_at = gripper_at",
])
def test_the_reservation_scan_fires_on_the_shape_it_claims(shape: str) -> None:
    assert _NAMES_ORIENTATION.search(code_lines(shape)[0].text)


@pytest.mark.parametrize("shape", [
    "reservation = LocationReservation(location, labware)",
    "path = [source.position_id, target.position_id]",
])
def test_the_reservation_scan_leaves_position_code_alone(shape: str) -> None:
    assert not _NAMES_ORIENTATION.search(code_lines(shape)[0].text)


@pytest.mark.parametrize("shape", [
    "await self._labware_service.update_location(labware.id, at.position_id)",
    "await store.update_location(labware_id, history[-1][0],)",
])
def test_the_save_scan_fires_on_a_call_with_no_orientation(shape: str) -> None:
    assert _SAVES_NO_ORIENTATION.search(code_lines(shape)[0].text)


@pytest.mark.parametrize("shape", [
    "await self._labware_service.update_location(labware.id, at.position_id, orientation)",
    "await copy.labware.update_location(labware_id, position_id, await real.labware.get_orientation(labware_id))",
])
def test_the_save_scan_leaves_a_call_that_passes_it_alone(shape: str) -> None:
    assert not _SAVES_NO_ORIENTATION.search(code_lines(shape)[0].text)
