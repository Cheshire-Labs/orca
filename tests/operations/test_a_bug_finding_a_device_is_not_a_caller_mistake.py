"""Looking up a device or its teachpoint answers only a named refusal. A bug of ours escapes as the internal error."""

from unittest.mock import AsyncMock, MagicMock

import pytest

from tests.operation_answers import answered
from orca.device_commands.exceptions import DeviceUnknownError
from orca.operations.operator_device import DeviceKind, _resolved, require_kind

BUGS = [RuntimeError("our bug"), KeyError("our bug"), ValueError("our bug")]


@pytest.mark.parametrize("bug", BUGS, ids=lambda b: type(b).__name__)
async def test_a_bug_looking_up_a_device_is_not_an_auth_error(bug: Exception) -> None:
    devices = MagicMock()
    devices.device = AsyncMock(side_effect=bug)

    with pytest.raises(type(bug)):
        await require_kind(devices, "arm_1", DeviceKind.TRANSPORTER)


@pytest.mark.parametrize("bug", BUGS, ids=lambda b: type(b).__name__)
async def test_a_bug_resolving_a_teachpoint_is_not_a_missing_device(bug: Exception) -> None:
    runtime = MagicMock()
    runtime.teachpoints.get = AsyncMock(side_effect=bug)

    with pytest.raises(type(bug)):
        await _resolved(runtime, "arm_1", "nest_1")


async def test_resolving_a_teachpoint_on_an_unknown_device_is_not_found() -> None:
    runtime = MagicMock()
    runtime.teachpoints.get = AsyncMock(side_effect=DeviceUnknownError("Device 'arm_1' not found"))

    with answered("arm_1") as caught:
        await _resolved(runtime, "arm_1", "nest_1")

    assert (caught.value.surface_code(), caught.value.extras) == ("device_not_found", {"device_id": "arm_1"})
