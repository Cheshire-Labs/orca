"""A run's held command that is cancelled with no decision closes its timeout incident, and changes no labware."""

import asyncio

import pytest

from orca.runtime.incident_store import IncidentCategory
from orca.runtime.labware_service import LabwareService
from orca.runtime.labware_store import InMemoryLabwareStore
from orca.state.confirm_refusals import WorkLostError
from orca.state.provenance import Provenance
from orca.state.records import ObservationGapCause
from tests.ephemeral_ops_store import EphemeralOpsHistoryStore
from tests.memory_activity import memory_runtime
from tests.test_labware_contents_are_ledger_owned import _build_system


async def _never_answers() -> None:
    await asyncio.Event().wait()


@pytest.mark.timeout(30)
async def test_cancelling_a_held_command_closes_its_incident_and_leaves_the_flagged_plate_flagged() -> None:
    system = await _build_system(EphemeralOpsHistoryStore(), labware_service=LabwareService(InMemoryLabwareStore()))
    runtime = await memory_runtime(system)
    await runtime.start()
    try:
        registered = await runtime.labware.register("plate_96", location="pad1", confirm=True)
        plate = next(labware for labware in system.labwares if labware.id == registered.id)
        await plate.note_observation_gap(ObservationGapCause.OPERATIONS_DROPPED)

        held = asyncio.ensure_future(
            runtime.recoverable_timeout_coordinator.run_with_timeout("exec-1", "shaker1", "shake", 0.05, _never_answers)
        )
        timeouts: list[str] = []

        async def _filed() -> bool:
            timeouts[:] = [
                incident.id
                for incident in await runtime.incidents.list(category=IncidentCategory.RECOVERABLE_TIMEOUT)
            ]
            return bool(timeouts)

        while not await _filed():
            await asyncio.sleep(0.01)
        held.cancel()
        with pytest.raises(asyncio.CancelledError):
            await held

        still_open = await runtime.incidents.list(
            unacknowledged_only=True, category=IncidentCategory.RECOVERABLE_TIMEOUT,
        )
        with pytest.raises(WorkLostError):
            await runtime.labware.confirm_well_volumes(registered.id, confirm=True)
        provenance = (await system.labware_contents.of(plate.ref)).provenance
    finally:
        await runtime.shutdown()

    assert len(timeouts) == 1
    assert still_open == []
    assert provenance is Provenance.STALE
