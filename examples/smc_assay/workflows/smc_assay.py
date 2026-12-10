"""IL-6 bead-capture SMC assay on two Agilent Bravos.

The same assay as `examples/hamilton_smc`. A Bravo runs a VWorks protocol file for each
pipetting step, so the actions here name the protocol and the pipetting is inside it.

Read this file top to bottom: labware, actions, methods, threads, workflow.
"""

import orca.orca as orca

from orca.sdk.build import Topology
from orca.sdk.devices import Centrifuge, Delidder, LiquidHandlerProtocol, PlateWasher, Reader
from orca.sdk.labware import (
    AnyLabwareTemplate,
    DeclaredTracking,
    GroupSharing,
    PlateTemplate,
    SubmissionBatching,
    TipRackTemplate,
)
from orca.sdk.wells import column_stripes_96
from orca.sdk.workflow import (
    DISPENSE,
    ActionContext,
    MethodContext,
    ThreadContext,
    WorkflowContext,
    WorkflowTemplate,
)


# ---------------------------------------------------------------- Labware

PLATE_96 = "Cor_Falcon_96_wellplate_340ul_Fb_Black"

sample_plate = PlateTemplate("sample_plate", labware_type=PLATE_96)
plate_1 = PlateTemplate("plate_1", labware_type=PLATE_96)
neut_plate = PlateTemplate("neut_plate", labware_type=PLATE_96)

# One read plate is shared by every assay plate in a submission and by later submissions.
final_plate = PlateTemplate(
    "final_plate",
    labware_type="BioRad_384_wellplate_50uL_Vb",
    group_sharing=GroupSharing.SHARED_ACROSS_GROUPS,
    submission_batching=SubmissionBatching.BATCHABLE,
)

tips_96 = TipRackTemplate("tips_96", labware_type="hamilton_96_tiprack_300uL_filter", with_tips=True)
tips_384 = TipRackTemplate("tips_384", labware_type="hamilton_96_tiprack_50uL_filter", with_tips=True)

# Orca cannot see inside a protocol file, so each bravo_384 step declares the tips it uses.
# The three steps each use a third of the tips_384 rack.
FIRST_THIRD, SECOND_THIRD, LAST_THIRD = column_stripes_96(3)


def build_workflow(topology: Topology) -> WorkflowTemplate:
    biotek_1 = topology.device("biotek_1", PlateWasher)
    biotek_2 = topology.device("biotek_2", PlateWasher)
    bravo_96 = topology.device("bravo_96", LiquidHandlerProtocol)
    bravo_384 = topology.device("bravo_384", LiquidHandlerProtocol)
    centrifuge_device = topology.device("centrifuge", Centrifuge)
    delidder = topology.device("delidder", Delidder)
    smc_pro = topology.device("smc_pro", Reader)
    shaker_collection = topology.pool("shaker_collection")

    # ------------------------------------------------------------ Actions
    # An action is one visit to one device. Its body is the commands the device runs.

    @orca.action(device=bravo_96, inputs=[sample_plate, tips_96, plate_1])
    async def run_target_capture(ctx: ActionContext):
        """Add 75 uL sample and 100 uL capture beads to the assay plate."""
        await ctx.device().run_protocol("target_capture.pro", {})

    @orca.action(device=shaker_collection, inputs=[plate_1])
    async def shake_2hrs(ctx: ActionContext):
        """Shake for 2 hours at 875 rpm while the beads capture the target."""
        await ctx.device().shake(duration=7200, speed=875)

    @orca.action(device=centrifuge_device, inputs=[plate_1])
    async def run_post_capture_spin(ctx: ActionContext):
        """Spin the assay plate at 1,100 x g for 1 minute."""
        await ctx.device().centrifuge(g=1100, duration=60)

    @orca.action(device=biotek_1, inputs=[plate_1])
    async def run_post_capture_wash(ctx: ActionContext):
        """Wash the assay plate after capture."""
        await ctx.device().run_protocol("post_capture_wash.pro", {})

    @orca.action(device=bravo_96, inputs=[plate_1, tips_96])
    async def run_add_detection_antibody(ctx: ActionContext):
        """Add detection antibody to every well."""
        await ctx.device().run_protocol("add_detection_antibody.pro", {})

    @orca.action(device=shaker_collection, inputs=[plate_1])
    async def shake_1hr(ctx: ActionContext):
        """Shake for 1 hour at 1000 rpm while the antibody binds."""
        await ctx.device().shake(duration=3600, speed=1000)

    @orca.action(device=biotek_2, inputs=[plate_1])
    async def run_post_detection_wash(ctx: ActionContext):
        """Wash the assay plate four times after detection."""
        await ctx.device().run_protocol("post_detection_wash.pro", {})

    @orca.action(device=shaker_collection, inputs=[plate_1])
    async def shake_90s(ctx: ActionContext):
        """Shake for 90 seconds at 750 rpm."""
        await ctx.device().shake(duration=90, speed=750)

    @orca.action(device=biotek_2, inputs=[plate_1])
    async def run_final_aspiration(ctx: ActionContext):
        """Aspirate the wells dry before elution."""
        await ctx.device().run_protocol("final_aspiration.pro", {})

    @orca.action(
        device=bravo_384, inputs=[plate_1, tips_384],
        declares=DeclaredTracking(tips_used={"tips_384": FIRST_THIRD}),
    )
    async def run_add_elution_buffer_b(ctx: ActionContext):
        """Add elution buffer B to every well."""
        await ctx.device().run_protocol("add_elution_buffer_b.pro", {})

    @orca.action(device=shaker_collection, inputs=[plate_1])
    async def shake_10min(ctx: ActionContext):
        """Shake for 10 minutes at 1000 rpm while the target elutes."""
        await ctx.device().shake(duration=600, speed=1000)

    @orca.action(device=biotek_2, inputs=[plate_1])
    async def run_magnetic_pellet(ctx: ActionContext):
        """Hold the beads on the washer's magnet."""
        await ctx.device().run_protocol("magnetic_pellet.pro", {})

    @orca.action(
        device=bravo_384, inputs=[plate_1, neut_plate, tips_384],
        declares=DeclaredTracking(tips_used={"tips_384": SECOND_THIRD}),
    )
    async def run_neutralize_and_transfer(ctx: ActionContext):
        """Put buffer D in the neutralization plate, then move the eluate onto it."""
        await ctx.device().run_protocol("neutralize_and_transfer.pro", {})

    @orca.action(device=shaker_collection, inputs=[neut_plate])
    async def shake_neutralize(ctx: ActionContext):
        """Shake for 2 minutes at 1000 rpm to mix."""
        await ctx.device().shake(duration=120, speed=1000)

    @orca.action(device=centrifuge_device, inputs=[neut_plate])
    async def spin_neut(ctx: ActionContext):
        """Spin the neutralization plate at 1,100 x g for 1 minute."""
        await ctx.device().centrifuge(g=1100, duration=60)

    @orca.action(
        device=bravo_384, inputs=[neut_plate, final_plate, tips_384],
        declares=DeclaredTracking(tips_used={"tips_384": LAST_THIRD}),
    )
    async def run_transfer_to_read_plate(ctx: ActionContext):
        """Move the neutralized eluate into the 384-well read plate."""
        await ctx.device().run_protocol("transfer_to_read_plate.pro", {})

    @orca.action(device=centrifuge_device, inputs=[final_plate])
    async def spin_plate(ctx: ActionContext):
        """Spin the read plate at 1,100 x g for 1 minute."""
        await ctx.device().centrifuge(g=1100, duration=60)

    @orca.action(device=smc_pro, inputs=[final_plate])
    async def read_plate(ctx: ActionContext):
        """Read the plate on the SMC Pro and write results.csv."""
        await ctx.device().read("read.pro", "results.csv")

    @orca.action(device=delidder, inputs=[AnyLabwareTemplate()])
    async def delid_plate(ctx: ActionContext):
        """Take the lid off the labware."""
        await ctx.device().delid()

    # ------------------------------------------------------------ Methods
    # A method is a named step of the assay. It lists the actions that make up the step.

    @orca.method
    async def target_capture(ctx: MethodContext):
        yield run_target_capture

    @orca.method
    async def incubate_2hrs(ctx: MethodContext):
        yield shake_2hrs

    @orca.method
    async def post_capture_spin(ctx: MethodContext):
        yield run_post_capture_spin

    @orca.method
    async def post_capture_wash(ctx: MethodContext):
        yield run_post_capture_wash

    @orca.method
    async def add_detection_antibody(ctx: MethodContext):
        yield run_add_detection_antibody

    @orca.method
    async def incubate_1hr(ctx: MethodContext):
        yield shake_1hr

    @orca.method
    async def post_detection_wash(ctx: MethodContext):
        yield run_post_detection_wash

    @orca.method
    async def post_detection_shake(ctx: MethodContext):
        yield shake_90s

    @orca.method
    async def final_aspiration(ctx: MethodContext):
        yield run_final_aspiration

    @orca.method
    async def add_elution_buffer_b(ctx: MethodContext):
        yield run_add_elution_buffer_b

    @orca.method
    async def incubate_10min(ctx: MethodContext):
        yield shake_10min

    @orca.method
    async def magnetic_pellet(ctx: MethodContext):
        yield run_magnetic_pellet

    @orca.method
    async def neutralize_and_transfer(ctx: MethodContext):
        yield run_neutralize_and_transfer

    @orca.method
    async def neutralize_shake(ctx: MethodContext):
        yield shake_neutralize

    @orca.method
    async def centrifuge_neut(ctx: MethodContext):
        yield spin_neut

    @orca.method
    async def transfer_to_read_plate(ctx: MethodContext):
        yield run_transfer_to_read_plate

    @orca.method
    async def centrifuge(ctx: MethodContext):
        yield spin_plate

    @orca.method
    async def read(ctx: MethodContext):
        yield read_plate

    @orca.method
    async def delid(ctx: MethodContext):
        yield delid_plate

    # ------------------------------------------------------------ Threads
    # A thread is the path of one piece of labware: its start, its methods in order, its end.
    # `orca.join` brings the labware to a method that another thread runs.

    @orca.thread(
        labware=plate_1,
        start=("stacker_3", DISPENSE),
        end="waste_1",
        contributes_to=["neut_plate", "tips_384"],
    )
    async def plate_1_journey(ctx: ThreadContext):
        yield target_capture
        yield incubate_2hrs
        yield post_capture_spin
        yield post_capture_wash
        yield add_detection_antibody
        yield incubate_1hr
        yield post_detection_wash
        yield post_detection_shake
        yield final_aspiration
        yield add_elution_buffer_b
        yield incubate_10min
        yield magnetic_pellet
        yield neutralize_and_transfer

    @orca.thread(labware=sample_plate, start=("stacker_1", DISPENSE), end="stacker_2")
    async def sample_plate_journey(ctx: ThreadContext):
        yield delid
        yield orca.join(allows=[target_capture])

    @orca.thread(
        labware=neut_plate,
        start=("stacker_8", DISPENSE),
        end="waste_1",
        contributes_to=["final_plate", "tips_384"],
    )
    async def neut_plate_journey(ctx: ThreadContext):
        yield orca.join(allows=[neutralize_and_transfer])
        yield neutralize_shake
        yield centrifuge_neut
        yield transfer_to_read_plate

    @orca.thread(
        labware=final_plate,
        start=("stacker_4", DISPENSE),
        end=[f"hotel_pad_{i}" for i in range(1, 13)],
    )
    async def final_plate_journey(ctx: ThreadContext):
        # One transfer arrives per assay plate. The plate is read when no more are coming.
        while ctx.has_more_work():
            yield orca.join(allows=[transfer_to_read_plate])
        yield centrifuge
        yield read

    @orca.thread(labware=tips_96, start=("stacker_5", DISPENSE), end="waste_1")
    async def tips_96_journey(ctx: ThreadContext):
        yield delid
        yield orca.join(allows=[target_capture, add_detection_antibody])

    @orca.thread(labware=tips_384, start=("stacker_6", DISPENSE), end="stacker_7")
    async def tips_384_journey(ctx: ThreadContext):
        yield delid
        # The rack serves the three bravo_384 steps, then leaves when it is empty.
        while ctx.has_more_work():
            yield orca.join(allows=[add_elution_buffer_b, neutralize_and_transfer,
                                    transfer_to_read_plate])
            if not await ctx.labware.can_continue():
                break
            # Between steps the rack waits on a hotel shelf. Shelf 1 is kept free for a read plate.
            yield orca.park([f"hotel_pad_{i}" for i in range(2, 13)])

    # ------------------------------------------------------------ Workflow
    # The workflow lists the threads. `wf.start` names the thread a run begins with.

    @orca.workflow(name="smc_assay")
    def workflow(wf: WorkflowContext):
        wf.start(plate_1_journey)
        wf.thread(sample_plate_journey)
        wf.thread(neut_plate_journey)
        wf.thread(tips_96_journey)
        wf.thread(tips_384_journey)
        wf.thread(final_plate_journey)

    return workflow
