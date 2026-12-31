"""IL-6 bead-capture SMC assay on two Hamilton ML STARs.

Each 96-well assay plate is captured, washed, detected, eluted and neutralized.
Up to four assay plates are then read on one 384-well plate.

Read this file top to bottom: labware, actions, methods, threads, workflow.
"""

import orca.orca as orca

from orca.sdk.build import Topology
from orca.sdk.devices import (
    CapacityPolicy,
    Centrifuge,
    Delidder,
    ILiquidHandler,
    LiquidHandler,
    MixParams,
    OverflowAction,
    PipettingProfile,
    PlateWasher,
    Reader,
)
from orca.sdk.labware import (
    AnyLabwareTemplate,
    GroupSharing,
    IPlate,
    ITipRack,
    ITipSpot,
    IWell,
    LabwareInitialState,
    PlateTemplate,
    SubmissionBatching,
    TipRackTemplate,
    TroughTemplate,
)
from orca.sdk.wells import columns_96
from orca.sdk.workflow import (
    DISPENSE,
    LEAVE_IN_PLACE,
    REUSE_EXISTING,
    ActionContext,
    MethodContext,
    ThreadContext,
    WorkflowContext,
    WorkflowTemplate,
)


# ---------------------------------------------------------------- Labware

PLATE_96 = "Cor_Falcon_96_wellplate_340ul_Fb_Black"
TIPS_300 = "hamilton_96_tiprack_300uL_filter"
TIPS_50 = "hamilton_96_tiprack_50uL_filter"
TROUGH = "hamilton_1_trough_200ml_Vb"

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

# Reagent troughs stay on the deck. A simulated trough starts full and never runs dry.
FULL_AND_REFILLED = LabwareInitialState(max_fill=True, replenished=True)
bead_reservoir = TroughTemplate("bead_reservoir", labware_type=TROUGH, initial_state=FULL_AND_REFILLED)
detection_reservoir = TroughTemplate("detection_reservoir", labware_type=TROUGH, initial_state=FULL_AND_REFILLED)
buffer_b_reservoir = TroughTemplate("buffer_b_reservoir", labware_type=TROUGH, initial_state=FULL_AND_REFILLED)
buffer_d_reservoir = TroughTemplate("buffer_d_reservoir", labware_type=TROUGH, initial_state=FULL_AND_REFILLED)

# The package build reads this list and adds these templates to the system.
reservoirs = [bead_reservoir, detection_reservoir, buffer_b_reservoir, buffer_d_reservoir]

# One tip rack per pipetting step. Each rack has its own deck site,
# so two assay plates in one batch never wait on the same site.
tips_sample = TipRackTemplate("tips_sample", labware_type=TIPS_300, with_tips=True)
tips_beads = TipRackTemplate("tips_beads", labware_type=TIPS_300, with_tips=True)
tips_detection = TipRackTemplate("tips_detection", labware_type=TIPS_300, with_tips=True)
tips_read = TipRackTemplate("tips_read", labware_type=TIPS_300, with_tips=True)
tips_buffer_b = TipRackTemplate("tips_buffer_b", labware_type=TIPS_50, with_tips=True)
tips_buffer_d = TipRackTemplate("tips_buffer_d", labware_type=TIPS_50, with_tips=True)
tips_eluate = TipRackTemplate("tips_eluate", labware_type=TIPS_50, with_tips=True)


# ---------------------------------------------------------------- Helpers

COLUMNS = range(1, 13)


def wells(plate: IPlate, column: int) -> list[IWell]:
    """The 8 wells of one column of a 96-well plate."""
    return plate.wells(columns_96(column, column))


def tips(rack: ITipRack, column: int) -> list[ITipSpot]:
    """The 8 tips of one column of a tip rack."""
    return [rack.tip_spot(spot) for spot in columns_96(column, column)]


def read_wells(read_plate: IPlate, column: int, quadrant: int) -> list[IWell]:
    """The 8 wells of the 384-well plate that take one column of a 96-well plate.

    Quadrant 0 starts at A1, 1 at A2, 2 at B1 and 3 at B2.
    """
    first_row, first_column = quadrant // 2, quadrant % 2
    return [
        read_plate.well(f"{chr(ord('A') + 2 * row + first_row)}{2 * column - 1 + first_column}")
        for row in range(8)
    ]


def build_workflow(topology: Topology) -> WorkflowTemplate:
    mlstar_1 = topology.device("mlstar_1", LiquidHandler)
    mlstar_2 = topology.device("mlstar_2", LiquidHandler)
    biotek_1 = topology.device("biotek_1", PlateWasher)
    biotek_2 = topology.device("biotek_2", PlateWasher)
    centrifuge_device = topology.device("centrifuge", Centrifuge)
    delidder = topology.device("delidder", Delidder)
    smc_pro = topology.device("smc_pro", Reader)
    shakers = topology.pool("shaker_collection")

    # ------------------------------------------------------------ Actions
    # An action is one step on one device. Its body is the commands the device runs.

    @orca.action(device=delidder, inputs=[AnyLabwareTemplate()])
    async def delid_plate(ctx: ActionContext):
        """Take the lid off the labware."""
        await ctx.device().delid()

    # Both target capture actions list all the labware of the visit,
    # so every piece is on the deck before the first liquid is added.
    @orca.action(
        device=mlstar_1,
        inputs=[sample_plate, bead_reservoir, tips_sample, tips_beads, plate_1],
        deck_positions={
            sample_plate: "carrier-7-0",
            plate_1: "carrier-7-1",
            tips_sample: "carrier-15-0",
            tips_beads: "carrier-15-2",
        },
    )
    async def run_add_sample(ctx: ActionContext):
        """Add 75 uL sample to every well of the assay plate."""
        lh = ctx.device(ILiquidHandler)
        samples = ctx.plate("sample_plate")
        assay = ctx.plate("plate_1")
        sample_tips = ctx.tip_rack("tips_sample")

        # Serum is thicker than buffer, so it is moved slowly. A starting value: tune it on the instrument.
        serum = PipettingProfile(name="serum", flow_rate=50.0)

        # New tips for every column.
        for column in COLUMNS:
            await lh.pick_up_tips(tips(sample_tips, column))
            await lh.aspirate(wells(samples, column), [75.0] * 8, liquid_class=serum)
            await lh.dispense(wells(assay, column), [75.0] * 8, liquid_class=serum)
            await lh.discard_tips()

    @orca.action(
        device=mlstar_1,
        inputs=[sample_plate, bead_reservoir, tips_sample, tips_beads, plate_1],
        deck_positions={
            sample_plate: "carrier-7-0",
            plate_1: "carrier-7-1",
            tips_sample: "carrier-15-0",
            tips_beads: "carrier-15-2",
        },
    )
    async def run_add_beads(ctx: ActionContext):
        """Add 100 uL coated beads to every well of the assay plate."""
        lh = ctx.device(ILiquidHandler)
        assay = ctx.plate("plate_1")
        beads = ctx.trough("bead_reservoir")
        bead_tips = ctx.tip_rack("tips_beads")

        # One set of tips for the plate. The beads are mixed before every draw.
        mix_beads = PipettingProfile(mix=MixParams(volume=80.0, repetitions=5, flow_rate=150.0))
        await lh.pick_up_tips(tips(bead_tips, 1))
        for column in COLUMNS:
            await lh.aspirate(beads, [100.0] * 8, flow_rates=[100.0] * 8, technique=mix_beads)
            await lh.dispense(wells(assay, column), [100.0] * 8, flow_rates=[100.0] * 8)
        await lh.discard_tips()

    @orca.action(device=shakers, inputs=[plate_1])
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

    @orca.action(
        device=mlstar_1,
        inputs=[detection_reservoir, plate_1, tips_detection],
        deck_positions={plate_1: "carrier-7-1", tips_detection: "carrier-15-3"},
    )
    async def run_add_detection_antibody(ctx: ActionContext):
        """Add 20 uL detection antibody to every well."""
        lh = ctx.device(ILiquidHandler)
        assay = ctx.plate("plate_1")
        antibody = ctx.trough("detection_reservoir")
        detection_tips = ctx.tip_rack("tips_detection")

        await lh.pick_up_tips(tips(detection_tips, 1))
        for column in COLUMNS:
            await lh.aspirate(antibody, [20.0] * 8, flow_rates=[100.0] * 8)
            await lh.dispense(wells(assay, column), [20.0] * 8, flow_rates=[100.0] * 8)
        await lh.discard_tips()

    @orca.action(device=shakers, inputs=[plate_1])
    async def shake_1hr(ctx: ActionContext):
        """Shake for 1 hour at 1000 rpm while the antibody binds."""
        await ctx.device().shake(duration=3600, speed=1000)

    @orca.action(device=biotek_2, inputs=[plate_1])
    async def run_post_detection_wash(ctx: ActionContext):
        """Wash the assay plate after detection."""
        await ctx.device().run_protocol("post_detection_wash.pro", {})

    @orca.action(device=shakers, inputs=[plate_1])
    async def shake_90s(ctx: ActionContext):
        """Shake for 90 seconds at 750 rpm."""
        await ctx.device().shake(duration=90, speed=750)

    @orca.action(device=biotek_2, inputs=[plate_1])
    async def run_final_aspiration(ctx: ActionContext):
        """Aspirate the wells dry before elution."""
        await ctx.device().run_protocol("final_aspiration.pro", {})

    @orca.action(
        device=mlstar_2,
        inputs=[buffer_b_reservoir, plate_1, tips_buffer_b],
        deck_positions={plate_1: "carrier-7-0", tips_buffer_b: "carrier-15-0"},
    )
    async def run_add_elution_buffer_b(ctx: ActionContext):
        """Add 10 uL elution buffer B to every well."""
        lh = ctx.device(ILiquidHandler)
        assay = ctx.plate("plate_1")
        buffer_b = ctx.trough("buffer_b_reservoir")
        buffer_b_tips = ctx.tip_rack("tips_buffer_b")

        # Reverse pipetting: the first draw takes 5 uL extra, which leaves with the tips.
        await lh.pick_up_tips(tips(buffer_b_tips, 1))
        for column in COLUMNS:
            draw = 15.0 if column == 1 else 10.0
            await lh.aspirate(buffer_b, [draw] * 8, flow_rates=[80.0] * 8)
            await lh.dispense(wells(assay, column), [10.0] * 8, flow_rates=[80.0] * 8)
        await lh.discard_tips()

    @orca.action(device=shakers, inputs=[plate_1])
    async def shake_10min(ctx: ActionContext):
        """Shake for 10 minutes at 1000 rpm while the target elutes."""
        await ctx.device().shake(duration=600, speed=1000)

    @orca.action(device=biotek_2, inputs=[plate_1])
    async def run_magnetic_pellet(ctx: ActionContext):
        """Hold the beads on the washer's magnet for 2 minutes."""
        await ctx.device().run_protocol("magnetic_pellet.pro", {})

    # The assay plate's thread runs both neutralization actions and the neutralization plate joins it.
    # Both actions list all the labware of the visit, as the target capture actions do.
    @orca.action(
        device=mlstar_2,
        inputs=[plate_1, neut_plate, buffer_d_reservoir, tips_buffer_d, tips_eluate],
        deck_positions={
            plate_1: "carrier-7-0",
            neut_plate: "carrier-7-1",
            tips_buffer_d: "carrier-15-3",
            tips_eluate: "carrier-15-2",
        },
    )
    async def run_add_buffer_d(ctx: ActionContext):
        """Put 10 uL buffer D in every well of the neutralization plate."""
        lh = ctx.device(ILiquidHandler)
        neutralized = ctx.plate("neut_plate")
        buffer_d = ctx.trough("buffer_d_reservoir")
        buffer_d_tips = ctx.tip_rack("tips_buffer_d")

        # One set of tips, reverse pipetted.
        await lh.pick_up_tips(tips(buffer_d_tips, 1))
        for column in COLUMNS:
            draw = 15.0 if column == 1 else 10.0
            await lh.aspirate(buffer_d, [draw] * 8, flow_rates=[60.0] * 8)
            await lh.dispense(wells(neutralized, column), [10.0] * 8, flow_rates=[60.0] * 8)
        await lh.discard_tips()

    @orca.action(
        device=mlstar_2,
        inputs=[plate_1, neut_plate, buffer_d_reservoir, tips_buffer_d, tips_eluate],
        deck_positions={
            plate_1: "carrier-7-0",
            neut_plate: "carrier-7-1",
            tips_buffer_d: "carrier-15-3",
            tips_eluate: "carrier-15-2",
        },
    )
    async def run_transfer_eluate(ctx: ActionContext):
        """Move 10 uL eluate from the assay plate onto the buffer D."""
        lh = ctx.device(ILiquidHandler)
        assay = ctx.plate("plate_1")
        neutralized = ctx.plate("neut_plate")
        eluate_tips = ctx.tip_rack("tips_eluate")

        # New tips for every column.
        for column in COLUMNS:
            await lh.pick_up_tips(tips(eluate_tips, column))
            await lh.aspirate(wells(assay, column), [10.0] * 8, flow_rates=[40.0] * 8)
            await lh.dispense(wells(neutralized, column), [10.0] * 8, flow_rates=[40.0] * 8)
            await lh.discard_tips()

    @orca.action(device=shakers, inputs=[neut_plate])
    async def shake_neutralize(ctx: ActionContext):
        """Shake for 2 minutes at 1000 rpm to mix."""
        await ctx.device().shake(duration=120, speed=1000)

    @orca.action(device=centrifuge_device, inputs=[neut_plate])
    async def spin_neut(ctx: ActionContext):
        """Spin the neutralization plate at 1,100 x g for 1 minute."""
        await ctx.device().centrifuge(g=1100, duration=60)

    @orca.action(
        device=mlstar_2,
        inputs=[neut_plate, final_plate, tips_read],
        deck_positions={neut_plate: "carrier-7-1", final_plate: "carrier-7-3", tips_read: "carrier-15-4"},
    )
    async def run_transfer_to_read_plate(ctx: ActionContext):
        """Move 20 uL neutralized eluate into this assay plate's quadrant of the read plate."""
        # The read plate stays on the deck until every assay plate has arrived.
        # It has a site of its own so the assay plates can still use theirs.
        lh = ctx.device(ILiquidHandler)
        neutralized = ctx.plate("neut_plate")
        read_plate_384 = ctx.plate("final_plate")
        read_tips = ctx.tip_rack("tips_read")

        # The first assay plate to arrive gets quadrant 0, the second gets 1, and so on.
        quadrant = ctx.pool_index("final_plate")
        if quadrant > 3:
            raise ValueError(f"the read plate has four quadrants and this is assay plate {quadrant + 1}; send at most four")

        for column in COLUMNS:
            await lh.pick_up_tips(tips(read_tips, column))
            await lh.aspirate(wells(neutralized, column), [20.0] * 8, flow_rates=[60.0] * 8)
            await lh.dispense(read_wells(read_plate_384, column, quadrant), [20.0] * 8, flow_rates=[60.0] * 8)
            await lh.discard_tips()

    @orca.action(device=centrifuge_device, inputs=[final_plate])
    async def spin_plate(ctx: ActionContext):
        """Spin the read plate at 1,100 x g for 1 minute."""
        await ctx.device().centrifuge(g=1100, duration=60)

    @orca.action(device=smc_pro, inputs=[final_plate])
    async def read_plate(ctx: ActionContext):
        """Read the plate on the SMC Pro and write results.csv."""
        await ctx.device().read("read.pro", "results.csv")

    # ------------------------------------------------------------ Methods
    # A method is a named step of the assay. It lists the actions that make up the step.

    @orca.method
    async def delid(ctx: MethodContext):
        yield delid_plate

    @orca.method
    async def target_capture(ctx: MethodContext):
        yield run_add_sample
        yield run_add_beads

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
        yield run_add_buffer_d
        yield run_transfer_eluate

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

    # ------------------------------------------------------------ Threads
    # A thread is the path of one piece of labware: its start, its methods in order, its end.
    # `orca.join` brings the labware to a method that another thread runs.

    @orca.thread(labware=plate_1, start=("stacker_3", DISPENSE), end="waste_1", uses=["neut_plate"])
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

    @orca.thread(labware=neut_plate, start=("stacker_8", DISPENSE), end="waste_1", uses=["final_plate"])
    async def neut_plate_journey(ctx: ThreadContext):
        yield orca.join(allows=[neutralize_and_transfer])
        yield neutralize_shake
        yield centrifuge_neut
        yield transfer_to_read_plate

    @orca.thread(labware=final_plate, start=("stacker_4", DISPENSE), end="plate_hotel")
    async def final_plate_journey(ctx: ThreadContext):
        # One transfer arrives per assay plate. The plate is read when no more are coming.
        while ctx.has_more_work():
            yield orca.join(allows=[transfer_to_read_plate])
        yield centrifuge
        yield read

    # Tip racks: out of a stacker, lid off, to the step that uses them, then to waste.
    # A stacker holds one kind of labware and is either a source or a sink, never both.

    @orca.thread(labware=tips_sample, start=("stacker_5", DISPENSE), end="waste_1")
    async def tips_sample_journey(ctx: ThreadContext):
        yield delid
        yield orca.join(allows=[target_capture])

    @orca.thread(labware=tips_beads, start=("stacker_7", DISPENSE), end="waste_1")
    async def tips_beads_journey(ctx: ThreadContext):
        yield delid
        yield orca.join(allows=[target_capture])

    @orca.thread(labware=tips_detection, start=("stacker_7", DISPENSE), end="waste_1")
    async def tips_detection_journey(ctx: ThreadContext):
        yield delid
        yield orca.join(allows=[add_detection_antibody])

    @orca.thread(labware=tips_read, start=("stacker_5", DISPENSE), end="waste_2")
    async def tips_read_journey(ctx: ThreadContext):
        yield delid
        yield orca.join(allows=[transfer_to_read_plate])

    @orca.thread(labware=tips_buffer_b, start=("stacker_6", DISPENSE), end="waste_2")
    async def tips_buffer_b_journey(ctx: ThreadContext):
        yield delid
        yield orca.join(allows=[add_elution_buffer_b])

    @orca.thread(labware=tips_buffer_d, start=("stacker_6", DISPENSE), end="waste_2")
    async def tips_buffer_d_journey(ctx: ThreadContext):
        yield delid
        yield orca.join(allows=[neutralize_and_transfer])

    @orca.thread(labware=tips_eluate, start=("stacker_6", DISPENSE), end="waste_2")
    async def tips_eluate_journey(ctx: ThreadContext):
        yield delid
        yield orca.join(allows=[neutralize_and_transfer])

    # Reagent troughs: already on the deck, used by every assay plate, left on the deck.

    @orca.thread(
        labware=bead_reservoir,
        start=("mlstar_1/carrier-25-0", REUSE_EXISTING),
        end=("mlstar_1/carrier-25-0", LEAVE_IN_PLACE),
    )
    async def bead_reservoir_thread(ctx: ThreadContext):
        while ctx.has_more_work():
            yield orca.join(allows=[target_capture])

    @orca.thread(
        labware=detection_reservoir,
        start=("mlstar_1/carrier-25-1", REUSE_EXISTING),
        end=("mlstar_1/carrier-25-1", LEAVE_IN_PLACE),
    )
    async def detection_reservoir_thread(ctx: ThreadContext):
        while ctx.has_more_work():
            yield orca.join(allows=[add_detection_antibody])

    @orca.thread(
        labware=buffer_b_reservoir,
        start=("mlstar_2/carrier-25-0", REUSE_EXISTING),
        end=("mlstar_2/carrier-25-0", LEAVE_IN_PLACE),
    )
    async def buffer_b_reservoir_thread(ctx: ThreadContext):
        while ctx.has_more_work():
            yield orca.join(allows=[add_elution_buffer_b])

    @orca.thread(
        labware=buffer_d_reservoir,
        start=("mlstar_2/carrier-25-1", REUSE_EXISTING),
        end=("mlstar_2/carrier-25-1", LEAVE_IN_PLACE),
    )
    async def buffer_d_reservoir_thread(ctx: ThreadContext):
        while ctx.has_more_work():
            yield orca.join(allows=[neutralize_and_transfer])

    # ------------------------------------------------------------ Workflow
    # The workflow lists the threads. `wf.start` names the thread a run begins with.

    @orca.workflow(name="hamilton_smc_assay")
    def workflow(wf: WorkflowContext):
        wf.start(plate_1_journey)
        wf.thread(sample_plate_journey)
        wf.thread(neut_plate_journey)
        # A fifth assay plate starts a new read plate.
        wf.thread(
            final_plate_journey,
            capacity=CapacityPolicy(max_uses=4, overflow_action=OverflowAction.NEW),
        )
        wf.thread(tips_sample_journey)
        wf.thread(tips_beads_journey)
        wf.thread(tips_detection_journey)
        wf.thread(tips_read_journey)
        wf.thread(tips_buffer_b_journey)
        wf.thread(tips_buffer_d_journey)
        wf.thread(tips_eluate_journey)
        wf.thread(bead_reservoir_thread)
        wf.thread(detection_reservoir_thread)
        wf.thread(buffer_b_reservoir_thread)
        wf.thread(buffer_d_reservoir_thread)

    return workflow
