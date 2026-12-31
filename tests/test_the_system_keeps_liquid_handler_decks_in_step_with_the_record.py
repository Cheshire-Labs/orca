"""The system's deck reconcile, called directly: what a compare reports, what a reconcile and a one-labware
projection push onto the driver, and who hears a conflict."""

from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass

import pytest
import pytest_asyncio

from cheshire_drivers.liquid_handler_models import (
    DeckResourceState,
    DeckStateResponse,
    GetDeckStateRequest,
    InterruptedMove,
    MovePlateRequest,
    ResetDeckLabwareRequest,
)
from orca.devices.devices import LiquidHandler
from orca.resource_models.labware import LabwareInstance
from orca.resource_models.location import Location
from orca.runtime.system_runtime import SystemRuntime
from orca.system.deck_reconcile import DeckConflictReason, DeckReconcileConflict
from orca.system.system_interface import ISystem
from tests.memory_activity import memory_runtime
from tests.recording_handler import RecordingHandler
from tests.test_labware_state_reconciliation import RESERVOIR_SITE, _build

RESERVOIR_DRIVER_SITE = RESERVOIR_SITE.split("/", 1)[1]
WORKING_SITE = "carrier-7-0"

StateChange = Callable[[DeckStateResponse], DeckStateResponse]


@dataclass
class _Bench:
    runtime: SystemRuntime
    system: ISystem
    lh: LiquidHandler
    recorder: RecordingHandler
    reservoir: LabwareInstance
    lh_location: Location

    async def driver_sites(self) -> dict[str, str | None]:
        state = await self.recorder.get_deck_state(GetDeckStateRequest())
        return {item.name: item.site for item in state.labware}

    def driver_reports(self, change: StateChange) -> None:
        real = self.recorder.get_deck_state

        async def changed(request: GetDeckStateRequest) -> DeckStateResponse:
            return change(await real(request))

        setattr(self.recorder, "get_deck_state", changed)


@pytest_asyncio.fixture
async def bench() -> AsyncIterator[_Bench]:
    recorder = RecordingHandler()
    build, lh = await _build(recorder, wf_name="deck_in_step")
    runtime = await memory_runtime(build.system, event_bus=build.event_bus)
    await runtime.start()
    snapshot = await runtime.labware.register("reservoir", location=RESERVOIR_SITE, confirm=True)
    reservoir = next(lw for lw in build.system.labwares if lw.id == snapshot.id)
    try:
        yield _Bench(
            runtime, build.system, lh, recorder, reservoir, build.system.system_map.get_resource_location(lh.name),
        )
    finally:
        await runtime.shutdown()


@pytest.mark.timeout(30)
async def test_a_compare_names_a_labware_the_driver_lost_and_one_the_record_does_not_know(bench: _Bench) -> None:
    def swap_the_reservoir_for_a_stray(state: DeckStateResponse) -> DeckStateResponse:
        kept = [item for item in state.labware if item.name != bench.reservoir.name]
        stray = DeckResourceState(name="stray", type="Plate", site="carrier-7-2")
        return state.model_copy(update={"labware": [*kept, stray]})

    bench.driver_reports(swap_the_reservoir_for_a_stray)

    comparison = await bench.system.deck_reconcile.compare_lh_deck_occupancy(bench.lh_location)

    assert comparison is not None
    assert comparison.device_name == bench.lh.name
    assert (comparison.driver_deck_empty, comparison.record_deck_empty, comparison.agrees) == (False, False, False)
    assert [
        (c.reason, c.labware_id, c.labware_name, c.position_id, c.driver_site) for c in comparison.disagreements
    ] == [
        (DeckConflictReason.MISSING_FROM_DRIVER, bench.reservoir.id, bench.reservoir.name, RESERVOIR_SITE, None),
        (DeckConflictReason.UNKNOWN_TO_LEDGER, "stray", "stray", "carrier-7-2", "carrier-7-2"),
    ]


@pytest.mark.timeout(30)
async def test_a_compare_names_the_labware_of_an_interrupted_move_by_its_record_id(bench: _Bench) -> None:
    def interrupt_a_move_of_the_reservoir(state: DeckStateResponse) -> DeckStateResponse:
        move = InterruptedMove(
            labware=bench.reservoir.name, from_site=RESERVOIR_DRIVER_SITE, to_site="carrier-7-2", error="stopped",
        )
        return state.model_copy(update={"interrupted_move": move})

    bench.driver_reports(interrupt_a_move_of_the_reservoir)

    comparison = await bench.system.deck_reconcile.compare_lh_deck_occupancy(bench.lh_location)

    assert comparison is not None
    assert comparison.interrupted_move_labware == bench.reservoir.name
    [entry] = comparison.disagreements
    assert (entry.reason, entry.labware_id, entry.labware_name, entry.position_id, entry.driver_site, entry.detail) == (
        DeckConflictReason.INTERRUPTED_MOVE, bench.reservoir.id, bench.reservoir.name, RESERVOIR_SITE,
        "carrier-7-2", None,
    )


@pytest.mark.timeout(30)
async def test_a_location_that_is_not_a_liquid_handler_has_no_deck_to_compare_or_project(bench: _Bench) -> None:
    pad = bench.system.get_location("pad")

    assert await bench.system.deck_reconcile.compare_lh_deck_occupancy(pad) is None
    assert await bench.system.deck_reconcile.lh_deck_projection(pad) is None


@pytest.mark.timeout(30)
async def test_a_reconcile_puts_the_driver_deck_back_where_the_record_has_it(bench: _Bench) -> None:
    await bench.recorder.move_plate(MovePlateRequest(
        plate=bench.reservoir.name, to_position=WORKING_SITE, from_position=RESERVOIR_DRIVER_SITE,
    ))
    assert (await bench.driver_sites())[bench.reservoir.name] == WORKING_SITE

    await bench.system.deck_reconcile.reconcile_lh_deck_occupancy(bench.lh_location)

    assert (await bench.driver_sites())[bench.reservoir.name] == RESERVOIR_DRIVER_SITE
    comparison = await bench.system.deck_reconcile.compare_lh_deck_occupancy(bench.lh_location)
    assert comparison is not None and comparison.agrees


@pytest.mark.timeout(30)
async def test_projecting_one_labware_puts_it_back_on_a_driver_deck_that_lost_it(bench: _Bench) -> None:
    await bench.recorder.reset_deck_labware(ResetDeckLabwareRequest())
    assert bench.reservoir.name not in await bench.driver_sites()

    await bench.system.deck_reconcile.project_labware_on_lh_decks(bench.reservoir, bench.system.get_location(RESERVOIR_SITE))

    assert (await bench.driver_sites())[bench.reservoir.name] == RESERVOIR_DRIVER_SITE


@pytest.mark.timeout(30)
async def test_a_conflict_reaches_every_listener_in_the_order_they_were_added(bench: _Bench) -> None:
    heard: list[tuple[str, DeckReconcileConflict]] = []
    bench.system.deck_reconcile.add_deck_reconcile_conflict_listener(lambda conflict: heard.append(("first", conflict)))
    bench.system.deck_reconcile.add_deck_reconcile_conflict_listener(lambda conflict: heard.append(("second", conflict)))
    conflict = DeckReconcileConflict(
        device_name=bench.lh.name, labware_id=bench.reservoir.id, labware_name=bench.reservoir.name,
        position_id=RESERVOIR_SITE, reason=DeckConflictReason.CONTENTS_DIFFER, detail="they differ",
    )

    bench.system.deck_reconcile.notify_deck_reconcile_conflict(conflict)

    assert heard == [("first", conflict), ("second", conflict)]
