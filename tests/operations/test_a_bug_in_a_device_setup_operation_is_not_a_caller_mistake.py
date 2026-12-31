"""A device setup route answers only a named refusal, with its own code. A bug of ours escapes as the internal error."""

from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest
from cheshire_drivers.device_setup import DeviceSetup

from tests.operation_answers import answered
from orca.operations.device_setup_models import GetDeviceSetupRequest, PutDeviceSetupRequest
from orca.operations.device_setups import GetDeviceSetupOperation, PutDeviceSetupOperation
from orca.runtime.device_assignment import DeviceSetupRefusedError
from orca.runtime.setup_files import SetupFileError, SetupNameRefusedError


def _registries(*, read: Exception | None = None, put: Exception | None = None) -> MagicMock:
    registries = MagicMock()
    registries.device_setups.read = MagicMock(side_effect=read)
    registries.device_setups.put = AsyncMock(side_effect=put)
    return registries


async def _get(error: Exception) -> None:
    await GetDeviceSetupOperation(registries=_registries(read=error)).run(GetDeviceSetupRequest(device_id="shk1"))


async def _put(error: Exception) -> None:
    await PutDeviceSetupOperation(registries=_registries(put=error), system=None).run(
        PutDeviceSetupRequest(device_id="shk1", setup=DeviceSetup()),
    )


@pytest.mark.parametrize("bug", [ValueError("our bug"), KeyError("our bug")], ids=lambda b: type(b).__name__)
async def test_a_bug_reading_or_writing_a_setup_is_not_a_caller_mistake(bug: Exception) -> None:
    for call in (_get, _put):
        with pytest.raises(type(bug)):
            await call(bug)


@pytest.mark.parametrize(("refusal", "code"), [
    (SetupNameRefusedError("Device '../x' cannot be a file name"), "validation_error"),
    (SetupFileError(Path("devices/shk1.json"), "not JSON"), "setup_file_invalid"),
])
async def test_a_read_refusal_keeps_its_code_and_names_the_device(refusal: Exception, code: str) -> None:
    with answered("shk1") as caught:
        await _get(refusal)

    assert caught.value.surface_code() == code
    assert caught.value.extras is not None and caught.value.extras["device_id"] == "shk1"


async def test_a_setup_the_next_load_would_refuse_is_a_validation_error() -> None:
    with answered() as caught:
        await _put(DeviceSetupRefusedError("devices/shk1.json names no device in the topology."))

    assert caught.value.surface_code() == "validation_error"
