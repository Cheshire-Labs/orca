"""Cherry pick from a sample plate, dilute, shake, read, and seal the plate if it passes QC.

A tour of what a workflow can do: pipetting, a workflow variable, an event that one
action sends and another waits for, a branch, and an event handler.

Read this file top to bottom: labware, actions, methods, threads, workflow.
"""

import csv
import logging
from pathlib import Path
from typing import cast

import orca.orca as orca

from orca.sdk.build import Topology
from orca.sdk.devices import ILiquidHandler, LiquidHandler, Reader, Sealer
from orca.sdk.events import ExecutionContext, LocationActionExecutionContext, SystemBoundEventHandler
from orca.sdk.labware import LabwareInitialState, PlateTemplate, TipRackTemplate, TroughTemplate
from orca.sdk.workflow import (
    DISPENSE,
    LEAVE_IN_PLACE,
    REUSE_EXISTING,
    ActionContext,
    FailurePolicy,
    MethodContext,
    ThreadContext,
    VariableDefinition,
    WorkflowContext,
    WorkflowTemplate,
)

log = logging.getLogger("orca")


# ---------------------------------------------------------------- Labware

PLATE_96 = "Cor_Falcon_96_wellplate_340ul_Fb_Black"

sample_plate = PlateTemplate("sample_plate", labware_type=PLATE_96)
dest_plate = PlateTemplate("dest_plate", labware_type=PLATE_96)
tips = TipRackTemplate("tips", labware_type="hamilton_96_tiprack_10uL_filter", with_tips=True)
reagent_trough = TroughTemplate(
    "reagent_trough",
    labware_type="hamilton_1_trough_200ml_Vb",
    initial_state=LabwareInitialState(max_fill=True, replenished=True),
)

# Sites on the liquid handler's deck. topology.py declares them.
SAMPLE_PLATE_SITE = "carrier-7-0"
DEST_PLATE_SITE = "carrier-7-1"
TIPS_SITE = "carrier-15-0"
TROUGH_SITE = "liquid_handler/carrier-25-0"

# Diluent put in each well of the dilution row, in uL.
DILUENT_UL = 90.0


# ---------------------------------------------------------------- Helpers

WORKLIST = Path(__file__).resolve().parent.parent / "cherry_pick_worklist.csv"


def cherry_picks() -> list[tuple[str, str, float]]:
    """Each row of the worklist: source well, destination well, volume in uL."""
    with open(WORKLIST, newline="") as f:
        return [(row["src_well"], row["dest_well"], float(row["volume"])) for row in csv.DictReader(f)]


class QCLogger(SystemBoundEventHandler):
    """Logs each QC evaluation as it completes."""

    def handle(self, event: str, context: ExecutionContext) -> None:
        if isinstance(context, LocationActionExecutionContext) and "evaluate_qc" in (context.action_name or ""):
            log.info(
                "QC evaluation observed by handler: action=%s status=%s",
                context.action_name, context.action_status,
            )


def build_workflow(topology: Topology) -> WorkflowTemplate:
    liquid_handler = topology.device("liquid_handler", LiquidHandler)
    reader = topology.device("reader", Reader)
    sealer = topology.device("sealer", Sealer)
    shakers = topology.pool("shaker_pool")

    # ------------------------------------------------------------ Actions
    # An action is one step on one device. Its body is the commands the device runs.

    @orca.action(
        device=liquid_handler,
        inputs=[sample_plate, dest_plate, tips],
        deck_positions={sample_plate: SAMPLE_PLATE_SITE, dest_plate: DEST_PLATE_SITE, tips: TIPS_SITE},
    )
    async def cherry_pick(ctx: ActionContext):
        """Move each well on the worklist from the sample plate to the destination plate."""
        lh = ctx.device(ILiquidHandler)
        source = ctx.plate("sample_plate")
        destination = ctx.plate("dest_plate")
        rack = ctx.tip_rack("tips")

        await lh.pick_up_tips([rack.tip_spot("A1")])
        for source_well, destination_well, volume in cherry_picks():
            await lh.aspirate([source.well(source_well)], [volume], flow_rates=[10.0], offsets_z=[1.0])
            await lh.dispense([destination.well(destination_well)], [volume], flow_rates=[15.0], offsets_z=[0.5])
        await lh.drop_tips([rack.tip_spot("A1")])

    @orca.action(
        device=liquid_handler,
        inputs=[dest_plate, reagent_trough, tips],
        deck_positions={dest_plate: DEST_PLATE_SITE, tips: TIPS_SITE},
    )
    async def add_diluent(ctx: ActionContext):
        """Add the diluent from the trough to B2, B3 and B4."""
        lh = ctx.device(ILiquidHandler)
        plate = ctx.plate("dest_plate")
        diluent = ctx.trough("reagent_trough")
        rack = ctx.tip_rack("tips")

        await lh.pick_up_tips([rack.tip_spot("C1")])
        for well in ["B2", "B3", "B4"]:
            await lh.aspirate(diluent, [DILUENT_UL], flow_rates=[50.0])
            await lh.dispense([plate.well(well)], [DILUENT_UL], flow_rates=[50.0])
        await lh.drop_tips([rack.tip_spot("C1")])

    @orca.action(
        device=liquid_handler,
        inputs=[dest_plate, tips],
        deck_positions={dest_plate: DEST_PLATE_SITE, tips: TIPS_SITE},
    )
    async def serial_dilute(ctx: ActionContext):
        """Dilute B1 down the row: B1 to B2, B2 to B3, B3 to B4. Each well already holds the diluent."""
        lh = ctx.device(ILiquidHandler)
        plate = ctx.plate("dest_plate")
        rack = ctx.tip_rack("tips")
        factor = await ctx.param("dilution_factor", float)
        transfer_volume = DILUENT_UL / (factor - 1)

        # A new tip for each dilution.
        for source_well, destination_well, tip in [("B1", "B2", "D1"), ("B2", "B3", "E1"), ("B3", "B4", "F1")]:
            await lh.pick_up_tips([rack.tip_spot(tip)])
            await lh.aspirate([plate.well(source_well)], [transfer_volume], flow_rates=[20.0], offsets_z=[2.0])
            await lh.dispense([plate.well(destination_well)], [transfer_volume], flow_rates=[20.0], offsets_z=[0.5])
            await lh.drop_tips([rack.tip_spot(tip)])

    @orca.action(device=shakers, inputs=[dest_plate])
    async def shake(ctx: ActionContext):
        """Shake for 1 minute at 800 rpm."""
        await ctx.device().shake(duration=60, speed=800)

    @orca.action(device=reader, inputs=[dest_plate])
    async def read_plate(ctx: ActionContext):
        """Read absorbance and send the reading as a `plate_reading` event."""
        await ctx.device().read("absorbance.pro", "/dev/null")
        await ctx.emit(
            "plate_reading",
            value="complete",
            data={"absorbance": [0.5, 0.8, 0.3, 1.2, 0.6, 0.9, 0.4, 0.7]},
        )

    @orca.action(device=liquid_handler, inputs=[dest_plate], deck_positions={dest_plate: DEST_PLATE_SITE})
    async def evaluate_qc(ctx: ActionContext):
        """Wait for the reading and send `qc_result`: pass when the average is under 1.0."""
        _, data = await ctx.wait_for("plate_reading")
        absorbance = cast(list[float], data["absorbance"])
        average = sum(absorbance) / len(absorbance)
        result = "pass" if average < 1.0 else "fail"
        log.info("QC result: %s (avg absorbance %.3f)", result, average)
        await ctx.emit("qc_result", value=result, data={"avg": average})

    @orca.action(device=sealer, inputs=[dest_plate], failure_policy=FailurePolicy.PAUSE, tag="seal")
    async def seal(ctx: ActionContext):
        """Seal the plate at 100 C for 1 minute."""
        await ctx.device().seal(temperature=100, duration=60)

    # ------------------------------------------------------------ Methods
    # A method is a named step of the assay. It lists the actions that make up the step.

    @orca.method
    async def cherry_pick_step(ctx: MethodContext):
        yield cherry_pick

    @orca.method
    async def dilute_step(ctx: MethodContext):
        yield add_diluent
        yield serial_dilute

    @orca.method
    async def shake_step(ctx: MethodContext):
        yield shake

    @orca.method
    async def read_step(ctx: MethodContext):
        yield read_plate

    @orca.method
    async def evaluate_qc_step(ctx: MethodContext):
        yield evaluate_qc

    @orca.method(failure_policy=FailurePolicy.PAUSE)
    async def seal_step(ctx: MethodContext):
        yield seal

    # ------------------------------------------------------------ Threads
    # A thread is the path of one piece of labware: its start, its methods in order, its end.
    # `orca.join` brings the labware to a method that another thread runs.

    @orca.thread(labware=sample_plate, start=("stacker", DISPENSE), end="waste")
    async def source_plate_journey(ctx: ThreadContext):
        yield orca.join(allows=[cherry_pick_step])

    @orca.thread(labware=dest_plate, start=("stacker", DISPENSE), end="waste")
    async def dest_plate_journey(ctx: ThreadContext):
        yield cherry_pick_step
        yield dilute_step
        yield shake_step
        yield read_step
        yield evaluate_qc_step
        # A pass seals the plate. A fail dilutes it and reads it again.
        yield orca.branch("qc_result", {
            "pass": [seal_step],
            "fail": [dilute_step, read_step, evaluate_qc_step],
        })

    @orca.thread(labware=tips, start=("stacker", DISPENSE), end="waste")
    async def tips_journey(ctx: ThreadContext):
        yield orca.join(allows=[cherry_pick_step, dilute_step])

    # The trough is already on the deck and stays there.
    @orca.thread(
        labware=reagent_trough,
        start=(TROUGH_SITE, REUSE_EXISTING),
        end=(TROUGH_SITE, LEAVE_IN_PLACE),
    )
    async def trough_journey(ctx: ThreadContext):
        while ctx.has_more_work():
            yield orca.join(allows=[dilute_step])

    # ------------------------------------------------------------ Workflow
    # The workflow lists the threads. `wf.start` names the thread a run begins with.

    @orca.workflow(name="learn_orca")
    def learn_orca_workflow(wf: WorkflowContext):
        wf.variable(
            "dilution_factor",
            VariableDefinition(
                type="float", default=10.0, min=2.0, max=100.0, unit="x",
                description="Serial dilution factor",
            ),
        )
        wf.start(dest_plate_journey)
        wf.thread(source_plate_journey)
        wf.thread(tips_journey)
        wf.thread(trough_journey)
        wf.on("ACTION.COMPLETED", QCLogger())

    return learn_orca_workflow
