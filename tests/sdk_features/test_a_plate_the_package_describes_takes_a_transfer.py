"""A plate described by geometry in `labware/<name>.json` takes an aspirate and a dispense, and its record keeps each well's volume."""

import json

import pytest

import orca.orca as orca
from orca.devices.device_interfaces import ILiquidHandler
from orca.runtime.store_factory import default_package_root
from orca.sdk.labware import PlateTemplate
from orca.resource_models.labware import LabwareInitialState
from orca.spawn import DISPENSE
from orca.workflow_models.action_context import ActionContext
from orca.workflow_models.method_context import MethodContext
from orca.workflow_models.thread_context import ThreadContext
from orca.workflow_models.workflow_context import WorkflowContext
from tests.daemon.described_plate_package import PLATE_FILE, PLATE_TYPE
from tests.sdk_features.kit import (
    PLATE_SITE,
    TIP_SITE,
    build_world,
    close_world,
    commands,
    labware_of,
    new_lab,
    plate_record,
    run_to_end,
    tips_template,
    tips_thread,
    wells_named,
)

pytestmark = [pytest.mark.asyncio, pytest.mark.timeout(120), pytest.mark.slow]


async def test_a_transfer_between_two_wells_of_a_described_plate_moves_the_volume_in_the_record() -> None:
    folder = default_package_root() / "labware"
    folder.mkdir()
    (folder / f"{PLATE_TYPE}.json").write_text(json.dumps(PLATE_FILE), encoding="utf-8")
    lab = new_lab()
    plate = PlateTemplate("culture", labware_type=PLATE_TYPE, initial_state=LabwareInitialState(uniform_volume=100.0))
    tips = tips_template()

    @orca.action(device=lab.lh, inputs=[plate, tips], deck_positions={plate: PLATE_SITE, tips: TIP_SITE})
    async def transfer(ctx: ActionContext) -> None:
        lh = ctx.device(ILiquidHandler)
        culture = ctx.plate("culture")
        await lh.pick_up_tips(await ctx.next_tips("tips", 1))
        await lh.aspirate([culture.well("A1")], [50.0])
        await lh.dispense([culture.well("B1")], [50.0])
        await lh.discard_tips()

    @orca.method
    async def transfer_method(ctx: MethodContext):
        yield transfer

    @orca.thread(labware=plate, start=("stacker", DISPENSE), end="waste")
    async def culture_journey(ctx: ThreadContext):
        yield transfer_method

    tips_journey = tips_thread(tips, [transfer_method])

    @orca.workflow(name="transfer_on_a_described_plate")
    def workflow(wf: WorkflowContext) -> None:
        wf.start(culture_journey)
        wf.thread(tips_journey)

    world = await build_world(lab, workflow)
    try:
        execution_id, ended = await run_to_end(world)
        assert set(ended.values()) == {"COMPLETED"}, ended

        [plate_id] = labware_of(world, execution_id, "culture")
        record = await plate_record(world, plate_id)
        [aspirate] = commands(world, "lh", "aspirate")
        [dispense] = commands(world, "lh", "dispense")
        assert [well for _plate_name, well in wells_named(aspirate)] == ["A1"]
        assert [well for _plate_name, well in wells_named(dispense)] == ["B1"]
        assert record.volumes["A1"] == 50.0
        assert record.volumes["B1"] == 150.0
        assert record.volumes["A2"] == 100.0
    finally:
        await close_world(world)
