"""Each sample plate is tagged with one particular index plate, chosen by barcode.

The sample plate's thread names the barcode of the index plate it needs. Orca brings that
index plate, and pauses the thread if it cannot.

To run it, register index plates `IDX-1` at `index_hotel_1` and `IDX-2` at `index_hotel_2`,
then submit one group per sample plate, by barcode `S-1` or `S-2`.

Read this file top to bottom: labware, actions, methods, threads, workflow.
"""

import orca.orca as orca

from orca.sdk.build import Topology
from orca.sdk.devices import LiquidHandlerProtocol
from orca.sdk.labware import PlateTemplate
from orca.sdk.workflow import (
    ActionContext,
    MethodContext,
    ThreadContext,
    WorkflowContext,
    WorkflowTemplate,
)


# ---------------------------------------------------------------- Labware

sample_plate = PlateTemplate("sample_plate", labware_type="Cor_Falcon_96_wellplate_340ul_Fb_Black")
index_plate = PlateTemplate("index_plate", labware_type="Cor_Falcon_96_wellplate_340ul_Fb_Black")

# The sample sheet: which index plate each sample plate is tagged with.
INDEX_PLATE_FOR_SAMPLE_PLATE = {"S-1": "IDX-1", "S-2": "IDX-2"}


def build_workflow(topology: Topology) -> WorkflowTemplate:
    tag_station = topology.device("tag_station", LiquidHandlerProtocol)

    # ------------------------------------------------------------ Actions
    # An action is one visit to one device. Its body is the commands the device runs.

    @orca.action(device=tag_station, inputs=[sample_plate, index_plate])
    async def add_indexes(ctx: ActionContext) -> None:
        """Add the indexes from the index plate to the sample plate."""
        await ctx.device().run_protocol("add_indexes.pro", {})

    # ------------------------------------------------------------ Methods
    # A method is a named step of the assay. It lists the actions that make up the step.

    @orca.method
    async def tag_samples(ctx: MethodContext):
        yield add_indexes

    # ------------------------------------------------------------ Threads
    # A thread is the path of one piece of labware: its start, its methods in order, its end.
    # `orca.join` brings the labware to a method that another thread runs.

    @orca.thread(labware=sample_plate, start="sample_pad", end="waste", contributes_to=["index_plate"])
    async def sample_plate_thread(ctx: ThreadContext):
        # Name the index plate this sample plate needs, by barcode.
        index_barcode = INDEX_PLATE_FOR_SAMPLE_PLATE.get(ctx.labware.barcode or "")
        if index_barcode is not None:
            ctx.set_partner_constraint("index_plate", {"barcode": index_barcode})
        yield tag_samples

    @orca.thread(labware=index_plate, start="index_hotel_1", end="waste")
    async def index_plate_thread(ctx: ThreadContext):
        yield orca.join(allows=[tag_samples])

    # ------------------------------------------------------------ Workflow
    # The workflow lists the threads. `wf.start` names the thread a run begins with.

    @orca.workflow(name="index_plate_pairing")
    def workflow(wf: WorkflowContext):
        wf.start(sample_plate_thread)
        wf.thread(index_plate_thread)

    return workflow
