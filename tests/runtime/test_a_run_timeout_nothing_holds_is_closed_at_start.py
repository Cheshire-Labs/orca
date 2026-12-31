"""A run's timeout incident that nothing holds any more is closed when a runtime starts.

A run holds its timed-out command in memory, so a restart loses the hold and extend, mark complete
and abort can no longer reach it. A command no run holds is settled from the incident itself, so its
incident stays open. Closing an incident changes no labware.
"""

import pytest

from orca.resource_models.unheld_command import UnheldCommand
from orca.runtime.db import create_memory_engine
from orca.runtime.incident_service import IncidentService
from orca.runtime.incident_store import (
    DeviceInitFailedDetail,
    IncidentCategory,
    IncidentSeverity,
    RecoverableTimeoutContext,
    RecoveryAction,
    SystemIncident,
)
from orca.runtime.labware_service import LabwareService
from orca.runtime.labware_store import InMemoryLabwareStore
from orca.runtime.sqlite_incident_store import SqliteIncidentStore
from orca.runtime.system_runtime import SystemRuntime
from orca.state.confirm_refusals import WorkLostError
from orca.state.ops_store import IOpsHistoryStore
from orca.state.provenance import Provenance
from orca.state.records import ObservationGapCause
from orca.system.system_interface import ISystem
from tests.ephemeral_ops_store import EphemeralOpsHistoryStore
from tests.memory_activity import memory_runtime
from tests.test_labware_contents_are_ledger_owned import _build_system, _RowMintingStore


async def _incidents() -> IncidentService:
    service = IncidentService(SqliteIncidentStore(create_memory_engine()))
    await service.ensure_schema()
    service.start_drain_task()
    return service


def _timeout(incidents: IncidentService, unheld: UnheldCommand | None) -> SystemIncident:
    return incidents.record(
        category=IncidentCategory.RECOVERABLE_TIMEOUT,
        severity=IncidentSeverity.WARNING,
        message="shake on shaker1 has run past its limit",
        detail=RecoverableTimeoutContext(
            device_id="shaker1", command="shake", command_id="c-1", elapsed_seconds=2.0, max_seconds=1.0,
            unheld=unheld,
        ),
        recovery_action=RecoveryAction.NONE,
        execution_id="exec-1",
    )


async def _started(
    incidents: IncidentService, labware_store: InMemoryLabwareStore, ops_store: IOpsHistoryStore,
) -> tuple[ISystem, SystemRuntime]:
    system = await _build_system(ops_store, labware_service=LabwareService(labware_store))
    runtime = await memory_runtime(system, incident_service=incidents)
    await runtime.start()
    return system, runtime


async def _open_ids(runtime: SystemRuntime) -> set[str]:
    return {incident.id for incident in await runtime.incidents.list(unacknowledged_only=True)}


@pytest.mark.timeout(30)
async def test_a_run_timeout_the_last_process_left_open_is_closed_and_other_incidents_stay_open() -> None:
    incidents = await _incidents()
    held_by_a_run = _timeout(incidents, unheld=None)
    held_by_nothing = _timeout(incidents, unheld=UnheldCommand(device_name="shaker1", motion=None, site=None))
    another_kind = incidents.record(
        category=IncidentCategory.DEVICE_INIT_FAILED,
        severity=IncidentSeverity.ERROR,
        message="shaker1 did not come up",
        detail=DeviceInitFailedDetail(device_name="shaker1", driver_error="off"),
        recovery_action=RecoveryAction.RESUBMIT,
    )

    _system, runtime = await _started(incidents, InMemoryLabwareStore(), EphemeralOpsHistoryStore())
    try:
        still_open = await _open_ids(runtime)
        closed = await runtime.incidents.get(held_by_a_run.id)
    finally:
        await runtime.shutdown()
        await incidents.aclose()

    assert still_open == {held_by_nothing.id, another_kind.id}
    assert closed.acknowledged


@pytest.mark.timeout(30)
async def test_closing_it_leaves_the_plate_its_command_flagged_still_flagged() -> None:
    incidents = await _incidents()
    labware_store, ops_store = _RowMintingStore(), EphemeralOpsHistoryStore()
    system_a, runtime_a = await _started(incidents, labware_store, ops_store)
    try:
        registered = await runtime_a.labware.register("plate_96", location="pad1", confirm=True)
        plate = next(labware for labware in system_a.labwares if labware.id == registered.id)
        await plate.note_observation_gap(ObservationGapCause.OPERATIONS_DROPPED)
        timed_out = _timeout(incidents, unheld=None)
    finally:
        await runtime_a.shutdown()

    system_b, runtime_b = await _started(incidents, labware_store, ops_store)
    try:
        still_open = await _open_ids(runtime_b)
        plate = next(labware for labware in system_b.labwares if labware.id == registered.id)
        with pytest.raises(WorkLostError):
            await runtime_b.labware.confirm_well_volumes(registered.id, confirm=True)
        provenance = (await system_b.labware_contents.of(plate.ref)).provenance
    finally:
        await runtime_b.shutdown()
        await incidents.aclose()

    assert timed_out.id not in still_open
    assert provenance is Provenance.STALE
