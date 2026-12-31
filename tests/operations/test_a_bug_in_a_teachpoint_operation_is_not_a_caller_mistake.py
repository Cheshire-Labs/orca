"""A teachpoint Operation answers a caller mistake only for a named refusal. A bug of ours escapes as the internal error.

Each named refusal keeps the code the route used to give it, and names the device.
"""

from collections.abc import Awaitable, Callable
from unittest.mock import AsyncMock, MagicMock

import pytest
from pydantic import BaseModel

from tests.operation_answers import answered
from orca.device_commands.exceptions import DeviceUnknownError
from orca.operations.error_mapping import answer_for
from orca.operations.teachpoint_models import (
    ClearLabwareOverrideRequest,
    DeleteTeachpointRequest,
    GetTeachpointRequest,
    ListTeachpointsRequest,
    SetLabwareOverrideRequest,
)
from orca.operations.teachpoint_transfer import CreateTeachpointsOperation
from orca.operations.teachpoint_transfer_models import CreateTeachpointsRequest
from orca.operations.teachpoints import (
    ClearLabwareOverrideOperation,
    DeleteTeachpointOperation,
    GetTeachpointOperation,
    GripperAtOnAWaypointError,
    ListTeachpointsOperation,
    SetLabwareOverrideOperation,
    TeachpointRefusedError,
    build_from_wire,
)
from orca.runtime.errors import NotATransporterError, TeachpointNotFoundError
from orca.runtime.teachpoint_wire import InvalidTeachpointCoordsError, validate_coords
from orca.runtime.setup_file_stores import TeachpointAccessConfigMissingError

BUGS = [ValueError("our bug"), KeyError("our bug"), RuntimeError("our bug")]

Call = Callable[[MagicMock], Awaitable[BaseModel]]

CALLS: dict[str, tuple[str, Call]] = {
    "list": ("list", lambda r: ListTeachpointsOperation(runtime=r).run(ListTeachpointsRequest(device_id="arm"))),
    "get": ("get", lambda r: GetTeachpointOperation(runtime=r).run(GetTeachpointRequest(device_id="arm", name="p"))),
    "set_override": ("apply_labware_override", lambda r: SetLabwareOverrideOperation(runtime=r).run(
        SetLabwareOverrideRequest(device_id="arm", name="p", labware_type="plate", clear=["speed"]))),
    "clear_override": ("clear_labware_override", lambda r: ClearLabwareOverrideOperation(runtime=r).run(
        ClearLabwareOverrideRequest(device_id="arm", name="p", labware_type="plate"))),
    "delete": ("delete", lambda r: DeleteTeachpointOperation(runtime=r, setup_stores=MagicMock()).run(
        DeleteTeachpointRequest(device_id="arm", name="p"))),
    "create": ("list", lambda r: CreateTeachpointsOperation(runtime=r, registries=MagicMock()).run(
        CreateTeachpointsRequest(device_id="arm", teachpoints=[]))),
}


def _runtime_raising(facade_method: str, error: Exception) -> MagicMock:
    runtime = MagicMock()
    setattr(runtime.teachpoints, facade_method, AsyncMock(side_effect=error))
    return runtime


@pytest.mark.parametrize("bug", BUGS, ids=lambda b: type(b).__name__)
@pytest.mark.parametrize("route", sorted(CALLS))
async def test_a_bug_in_a_teachpoint_route_is_not_a_caller_mistake(route: str, bug: Exception) -> None:
    facade_method, call = CALLS[route]

    with pytest.raises(type(bug)):
        await call(_runtime_raising(facade_method, bug))


@pytest.mark.parametrize(("refusal", "status", "code"), [
    (DeviceUnknownError("Device 'arm' not found"), 404, "device_not_found"),
    (NotATransporterError("arm"), 422, "validation_error"),
    (TeachpointNotFoundError("arm", "p"), 404, "teachpoint_not_found"),
], ids=["unknown_device", "not_a_transporter", "no_teachpoint"])
async def test_a_named_refusal_keeps_its_code_and_names_the_device(refusal: Exception, status: int, code: str) -> None:
    with answered("arm") as refused:
        await GetTeachpointOperation(runtime=_runtime_raising("get", refusal)).run(
            GetTeachpointRequest(device_id="arm", name="p"),
        )

    assert (refused.value.http_status, refused.value.surface_code()) == (status, code)
    assert refused.value.extras is not None and refused.value.extras["device_id"] == "arm"


def _wire(exc: Exception) -> tuple[int, str]:
    answer = answer_for(exc)
    assert answer is not None, f"{type(exc).__name__} is answered as our bug"
    return answer.http_status, answer.surface_code()


@pytest.mark.parametrize("refusal", [
    InvalidTeachpointCoordsError("Field 'x' must be a number"),
    GripperAtOnAWaypointError(["p"]),
    TeachpointRefusedError("Cartesian teachpoint 'p' must specify orientation (left/right)"),
    TeachpointAccessConfigMissingError("p", "side"),
], ids=lambda e: type(e).__name__)
def test_a_teachpoint_that_cannot_be_saved_is_a_validation_error(refusal: Exception) -> None:
    assert _wire(refusal) == (422, "validation_error")


def test_coords_missing_an_axis_are_a_named_refusal() -> None:
    with pytest.raises(InvalidTeachpointCoordsError):
        validate_coords("cartesian", {"x": 1.0})


async def test_a_teachpoint_the_driver_model_refuses_is_a_named_refusal() -> None:
    with pytest.raises(TeachpointRefusedError, match="orientation"):
        await build_from_wire(
            MagicMock(), position_id="p", coord_type="cartesian",
            coords={"x": 0, "y": 0, "z": 0, "yaw": 0, "pitch": 0, "roll": 0},
            access_config_name=None, gateway=None, orientation=None,
        )


async def test_an_access_config_that_does_not_exist_is_a_named_refusal() -> None:
    access_configs = MagicMock()
    access_configs.get = AsyncMock(return_value=None)

    with pytest.raises(TeachpointRefusedError, match="AccessConfig 'side' not found"):
        await build_from_wire(
            access_configs, position_id="p", coord_type="joint",
            coords={"rail": 0, "base": 0, "shoulder": 0, "elbow": 0, "wrist": 0, "gripper": 0},
            access_config_name="side", gateway=None, orientation=None,
        )


def test_a_missing_teachpoint_names_the_device_and_the_teachpoint() -> None:
    answer = answer_for(TeachpointNotFoundError("arm", "nest_1"))
    assert answer is not None and answer.extras == {"device_id": "arm", "position_id": "nest_1"}
