"""A labware journey whose operation history cannot be read answers the generic internal error, never the cause's text."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from orca.operations.error_mapping import answer_for
from orca.operations.labware import GetLabwareJourneyOperation
from orca.operations.labware_models import GetLabwareJourneyRequest


async def test_a_failed_history_search_sends_no_text_of_its_cause() -> None:
    runtime = MagicMock()
    runtime.labware.get_by_id = AsyncMock(return_value=SimpleNamespace(name="plate_1"))
    runtime.labware.get_history = AsyncMock(return_value=[])
    runtime.ops_history.search = AsyncMock(side_effect=RuntimeError("connection to db-host:5432 refused"))

    with pytest.raises(RuntimeError) as failed:
        await GetLabwareJourneyOperation(runtime).run(GetLabwareJourneyRequest(labware_id="lw-1"))

    assert answer_for(failed.value) is None
