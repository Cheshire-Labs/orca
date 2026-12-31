"""A tube or vial cannot go on a liquid handler deck. Orca refuses it and says where a tube can go."""

from collections.abc import AsyncGenerator
from unittest.mock import patch

import pytest

import orca.orca as orca
from orca.devices.devices import LiquidHandler
from orca.resource_models.device_deck_site import DeviceDeckSite
from orca.resource_models.location import Location
from orca.operations import ErrorCode
from orca.operations.operator_device import answering_for
from orca.operations.protocol import OperationError
from orca.resource_models.labware_placement import NoSidesError
from orca.resource_models.tube_on_a_deck import TubeOnADeckError
from orca.runtime.labware_store import InMemoryLabwareStore
from orca.sdk.labware import PlateTemplate, TubeTemplate
from orca.sdk.workflow import ActionContext, MethodTemplate, ThreadContext
from orca.spawn import LEAVE_IN_PLACE
from tests.labware_catalog import bundled_labware_catalog
from tests.test_adhoc_commands_are_recorded import WORKING_SITE, _operator_reach_in, running_lh_bench
from tests.test_helpers import create_test_device
from tests.test_an_operator_can_introduce_new_labware import (
    PLATE_SITE,
    RehydratingLabwareStore,
    _deck_names,
    _recorder,
    _runtime,
)

_TUBE_TYPE = "Cor_Falcon_tube_15mL_Vb"


def _locations() -> dict[str, Location]:
    handler = LiquidHandler("lh")
    return {
        "pad": Location("pad"),
        "lh/carrier-7-0": Location("lh/carrier-7-0", DeviceDeckSite("lh/carrier-7-0", handler)),
    }


def _thread(labware: PlateTemplate | TubeTemplate, start: str, end: str | tuple[str, str]):
    @orca.thread(labware=labware, start=start, end=end)
    async def journey(ctx: ThreadContext) -> AsyncGenerator[MethodTemplate, None]:
        del ctx
        return
        yield

    return journey


def test_a_thread_that_starts_a_tube_on_a_deck_site_is_refused_when_the_system_builds() -> None:
    journey = _thread(TubeTemplate("sample", labware_type=_TUBE_TYPE), "lh/carrier-7-0", "pad")

    with pytest.raises(TubeOnADeckError, match="'sample' is a tube.*'lh/carrier-7-0'.*pad or a device"):
        journey.resolve_locations(_locations().__getitem__)


def test_a_thread_that_ends_a_tube_on_a_deck_site_is_refused_when_the_system_builds() -> None:
    journey = _thread(TubeTemplate("sample", labware_type=_TUBE_TYPE), "pad", ("lh/carrier-7-0", LEAVE_IN_PLACE))

    with pytest.raises(TubeOnADeckError):
        journey.resolve_locations(_locations().__getitem__)


def test_a_plate_thread_may_still_start_on_a_deck_site() -> None:
    journey = _thread(PlateTemplate("plate", labware_type="Cor_96_wellplate_360ul_Fb"), "lh/carrier-7-0", "pad")

    journey.resolve_locations(_locations().__getitem__)


def test_an_action_that_gives_a_tube_a_deck_position_is_refused() -> None:
    tube = TubeTemplate("sample", labware_type=_TUBE_TYPE)

    with pytest.raises(TypeError, match="'sample'.*tube cannot go on a liquid handler deck"):
        @orca.action(device=LiquidHandler("lh"), inputs=[tube], deck_positions={tube: "carrier-7-0"})
        async def pipette(ctx: ActionContext) -> None:
            del ctx


def test_an_action_that_takes_a_tube_as_input_on_a_liquid_handler_is_refused() -> None:
    tube = TubeTemplate("sample", labware_type=_TUBE_TYPE)

    with pytest.raises(TypeError, match="'sample'.*tube cannot go on a liquid handler deck"):
        @orca.action(device=LiquidHandler("lh"), inputs=[tube])
        async def pipette(ctx: ActionContext) -> None:
            del ctx


def test_an_action_on_a_device_that_is_not_a_liquid_handler_may_give_a_tube_a_site() -> None:
    tube = TubeTemplate("sample", labware_type=_TUBE_TYPE)
    station = create_test_device("station", site_names=["site-1", "site-2"])

    @orca.action(device=station, inputs=[tube], deck_positions={tube: "site-2"})
    async def incubate(ctx: ActionContext) -> None:
        del ctx

    assert incubate.deck_positions == {tube: "site-2"}


@pytest.mark.asyncio
async def test_an_operator_placing_a_tube_on_a_deck_site_is_refused_and_nothing_is_written() -> None:
    recorder = _recorder()
    runtime, build = await _runtime(recorder, wf_name="tube_on_a_deck", store=InMemoryLabwareStore())
    deck_before = await _deck_names(recorder)

    with pytest.raises(TubeOnADeckError):
        await runtime.labware.register(labware_type=_TUBE_TYPE, location=PLATE_SITE, confirm=True)

    assert build.system.system_map.get_location(PLATE_SITE).labware is None
    assert await _deck_names(recorder) == deck_before


@pytest.mark.asyncio
@pytest.mark.timeout(60)
async def test_an_operator_placing_a_held_tube_at_a_deck_site_is_refused_and_sends_nothing() -> None:
    async with running_lh_bench() as bench:
        gripper = next(m for m in bench.runtime.system.movers if m.name == f"{bench.lh_name}/gripper")
        template = TubeTemplate("sample", labware_type=_TUBE_TYPE)
        await template.bind_catalog(bundled_labware_catalog())
        await gripper.gripper_location.place_labware(await template.create_instance())
        driver = bench.runtime.system.get_device(bench.lh_name).driver

        with patch.object(driver, "move_plate", wraps=driver.move_plate) as move_plate:
            with pytest.raises(TubeOnADeckError, match="'sample-.*' is a tube"):
                await _operator_reach_in(bench, gripper.name, "place_at_coords", WORKING_SITE)

        move_plate.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_tube_read_back_from_the_store_after_a_restart_is_refused_at_a_deck_site() -> None:
    store = RehydratingLabwareStore()
    first, _ = await _runtime(_recorder(), wf_name="tube_before_restart", store=store)
    snap = await first.labware.register(labware_type=_TUBE_TYPE, confirm=True)
    await first.shutdown(confirm=True)

    second, build = await _runtime(_recorder(), wf_name="tube_after_restart", store=store)

    with pytest.raises(TubeOnADeckError):
        await second.labware.edit_location(snap.id, PLATE_SITE, confirm=True, reason="the tube was set there")
    assert build.system.system_map.get_location(PLATE_SITE).labware is None


@pytest.mark.asyncio
async def test_an_operator_moving_a_tube_to_a_deck_site_is_refused_before_any_route_is_planned() -> None:
    runtime, build = await _runtime(_recorder(), wf_name="tube_routed_to_a_deck", store=InMemoryLabwareStore())
    snap = await runtime.labware.register(labware_type=_TUBE_TYPE, location="pad", confirm=True)

    with pytest.raises(TubeOnADeckError):
        await runtime.labware.move(snap.id, PLATE_SITE, confirm=True)
    assert build.system.system_map.get_location(PLATE_SITE).labware is None


def test_the_operator_surface_answers_a_tube_on_a_deck_as_a_validation_error() -> None:
    with pytest.raises(OperationError) as answered:
        with answering_for("lh"):
            raise TubeOnADeckError("sample", _TUBE_TYPE, PLATE_SITE)

    assert answered.value.code is ErrorCode.VALIDATION_ERROR


@pytest.mark.asyncio
async def test_a_tube_read_back_from_the_store_after_a_restart_cannot_be_stated_turned() -> None:
    store = RehydratingLabwareStore()
    first, _ = await _runtime(_recorder(), wf_name="tube_turned_before_restart", store=store)
    snap = await first.labware.register(labware_type=_TUBE_TYPE, confirm=True)
    await first.shutdown(confirm=True)

    second, _ = await _runtime(_recorder(), wf_name="tube_turned_after_restart", store=store)

    with pytest.raises(NoSidesError):
        await second.labware.edit_location(snap.id, "pad", turned=True, confirm=True, reason="it was set down turned")
