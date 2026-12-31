"""Access config, profile, manual step and history routes answer only a named refusal. A bug of ours escapes."""

from collections.abc import Awaitable, Callable
from unittest.mock import AsyncMock, MagicMock

import pytest
from cheshire_drivers.teachpoints import AccessConfig
from pydantic import BaseModel

from tests.operation_answers import answered
from orca.operations.access_config_models import CreateAccessConfigRequest, UpdateAccessConfigRequest
from orca.operations.access_configs import CreateAccessConfigOperation, UpdateAccessConfigOperation
from orca.operations.manual_step import ConfirmManualStepOperation, ListPendingManualStepsOperation
from orca.operations.manual_step_models import ConfirmManualStepRequest, ListPendingManualStepsRequest
from orca.operations.ops_history import SearchOpsHistoryOperation, SearchOpsHistoryRequest
from orca.operations.profile_models import SaveProfileRequest
from orca.operations.profiles import CreateProfileOperation, UpdateProfileOperation
from orca.runtime.errors import ExecutionNotFoundError, ManualStepNotFoundError
from orca.runtime.setup_files import SetupEntryExistsError, SetupEntryMissingError

Call = Callable[[Exception], Awaitable[BaseModel]]


def _setup_registries(store: str, method: str, error: Exception) -> MagicMock:
    registries = MagicMock()
    owner = getattr(registries, store)
    owner.get = AsyncMock(return_value=AccessConfig(name="vertical", access_type="vertical"))
    setattr(owner, method, AsyncMock(side_effect=error))
    return registries


def _create_access(error: Exception) -> Awaitable[BaseModel]:
    return CreateAccessConfigOperation(registries=_setup_registries("access_configs", "add", error)).run(
        CreateAccessConfigRequest(name="vertical", access_type="vertical"),
    )


def _update_access(error: Exception) -> Awaitable[BaseModel]:
    return UpdateAccessConfigOperation(registries=_setup_registries("access_configs", "update", error)).run(
        UpdateAccessConfigRequest(name="vertical", gripper_offset=2.0),
    )


def _create_profile(error: Exception) -> Awaitable[BaseModel]:
    return CreateProfileOperation(registries=_setup_registries("profiles", "add", error)).run(SaveProfileRequest(name="p"))


def _update_profile(error: Exception) -> Awaitable[BaseModel]:
    return UpdateProfileOperation(registries=_setup_registries("profiles", "update", error)).run(SaveProfileRequest(name="p"))


def _confirm_step(error: Exception) -> Awaitable[BaseModel]:
    runtime = MagicMock()
    runtime.submissions.confirm_manual_step = AsyncMock(side_effect=error)
    return ConfirmManualStepOperation(runtime).run(ConfirmManualStepRequest(execution_id="e1", step_id="s1"))


def _list_steps(error: Exception) -> Awaitable[BaseModel]:
    runtime = MagicMock()
    runtime.list_pending_manual_steps.side_effect = error
    return ListPendingManualStepsOperation(runtime).run(ListPendingManualStepsRequest(execution_id="e1"))


def _search_history(error: Exception) -> Awaitable[BaseModel]:
    runtime = MagicMock()
    runtime.get_execution.side_effect = error
    runtime.execution_records.contains = AsyncMock(return_value=False)
    return SearchOpsHistoryOperation(runtime).run(SearchOpsHistoryRequest(execution_id="e1"))


REFUSALS: dict[str, tuple[Call, Exception, str]] = {
    "create_access": (_create_access, SetupEntryExistsError("AccessConfig 'vertical' already registered"), "already_exists"),
    "update_access": (_update_access, SetupEntryMissingError("AccessConfig 'vertical' not found"), "access_config_not_found"),
    "create_profile": (_create_profile, SetupEntryExistsError("DeploymentProfile 'p' already registered"), "already_exists"),
    "update_profile": (_update_profile, SetupEntryMissingError("DeploymentProfile 'p' not found"), "profile_not_found"),
    "confirm_step": (_confirm_step, ManualStepNotFoundError("e1", "s1"), "manual_step_not_found"),
    "list_steps": (_list_steps, ExecutionNotFoundError("e1"), "execution_not_found"),
    "search_history": (_search_history, ExecutionNotFoundError("e1"), "execution_not_found"),
}


@pytest.mark.parametrize("bug", [KeyError("our bug"), ValueError("our bug")], ids=lambda b: type(b).__name__)
@pytest.mark.parametrize("route", sorted(REFUSALS))
async def test_a_bug_is_not_a_caller_mistake(route: str, bug: Exception) -> None:
    call, _, _ = REFUSALS[route]

    with pytest.raises(type(bug)):
        await call(bug)


@pytest.mark.parametrize("route", sorted(REFUSALS))
async def test_each_refusal_keeps_the_code_the_route_gave_it(route: str) -> None:
    call, refusal, code = REFUSALS[route]

    with answered() as caught:
        await call(refusal)

    assert caught.value.surface_code() == code
