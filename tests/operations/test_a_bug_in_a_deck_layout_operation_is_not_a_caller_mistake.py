"""A deck layout Operation answers a caller mistake only for a named refusal. A bug of ours escapes as the internal error."""

from collections.abc import Awaitable, Callable
from unittest.mock import AsyncMock, MagicMock

import pytest
from cheshire_drivers.liquid_handler_models import DeckLayoutConfig
from pydantic import BaseModel

from tests.operation_answers import answered
from orca.operations.deck_layout_models import (
    DeleteDeckLayoutRequest,
    GetDeckLayoutRequest,
    ListDeckLayoutsRequest,
    UpdateDeckLayoutRequest,
)
from orca.operations.deck_layouts import (
    DeleteDeckLayoutOperation,
    GetDeckLayoutOperation,
    ListDeckLayoutsOperation,
    UpdateDeckLayoutOperation,
)
from orca.runtime.errors import LiquidHandlerNotFoundError
from orca.runtime.setup_files import SetupEntryMissingError

EMPTY_DECK = DeckLayoutConfig(deck_type="BRAVO_96", resources=[])

Call = Callable[[MagicMock], Awaitable[BaseModel]]


def _list(runtime: MagicMock) -> Awaitable[BaseModel]:
    return ListDeckLayoutsOperation(runtime=runtime).run(ListDeckLayoutsRequest(device_id="lh"))


def _get(runtime: MagicMock) -> Awaitable[BaseModel]:
    return GetDeckLayoutOperation(runtime=runtime).run(GetDeckLayoutRequest(device_id="lh", name="main"))


def _put(runtime: MagicMock) -> Awaitable[BaseModel]:
    registries = MagicMock()
    registries.labware_catalog.list = AsyncMock(return_value=[])
    return UpdateDeckLayoutOperation(runtime=runtime, registries=registries).run(
        UpdateDeckLayoutRequest(device_id="lh", name="main", config=EMPTY_DECK),
    )


def _delete(runtime: MagicMock) -> Awaitable[BaseModel]:
    return DeleteDeckLayoutOperation(runtime=runtime).run(DeleteDeckLayoutRequest(device_id="lh", name="main"))


CALLS: dict[str, tuple[str, Call]] = {
    "list": ("list", _list),
    "get": ("get", _get),
    "put_read": ("get", _put),
    "put_write": ("update", _put),
    "delete": ("delete", _delete),
}


def _runtime_raising(name: str, error: Exception) -> MagicMock:
    runtime = MagicMock()
    runtime.deck_layouts.get = AsyncMock(return_value=EMPTY_DECK)
    setattr(runtime.deck_layouts, name, AsyncMock(side_effect=error))
    return runtime


@pytest.mark.parametrize("bug", [KeyError("our bug"), ValueError("our bug")], ids=lambda b: type(b).__name__)
@pytest.mark.parametrize("route", sorted(CALLS))
async def test_a_bug_in_a_deck_layout_route_is_not_a_caller_mistake(route: str, bug: Exception) -> None:
    name, call = CALLS[route]

    with pytest.raises(type(bug)):
        await call(_runtime_raising(name, bug))


@pytest.mark.parametrize("route", sorted(CALLS))
async def test_a_device_that_is_not_a_liquid_handler_is_not_found(route: str) -> None:
    name, call = CALLS[route]

    with answered() as caught:
        await call(_runtime_raising(name, LiquidHandlerNotFoundError("lh", "resource 'lh' is not a liquid handler")))

    assert (caught.value.code.value, caught.value.extras) == ("liquid_handler_not_found", {"device_id": "lh"})


async def test_a_layout_removed_between_the_read_and_the_write_is_a_conflict() -> None:
    with answered() as caught:
        await _put(_runtime_raising("update", SetupEntryMissingError("deck layout 'main' not found")))

    assert caught.value.code.value == "conflict"
