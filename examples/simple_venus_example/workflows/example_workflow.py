"""Two Hamilton Venus methods run on one ML STAR. A person carries the plates.

Read this file top to bottom: labware, actions, methods, threads, workflow.
"""

import orca.orca as orca

from orca.sdk.devices import Venus
from orca.sdk.build import Topology
from orca.sdk.labware import PlateTemplate
from orca.sdk.workflow import (
    ActionContext,
    MethodContext,
    ThreadContext,
    WorkflowContext,
    WorkflowTemplate,
)


# ---------------------------------------------------------------- Labware

sample_plate = PlateTemplate("sample_plate", labware_type="Thermo_Nunc_96_well_plate_1300uL_Rb")
transfer_plate = PlateTemplate("transfer_plate", labware_type="Thermo_Nunc_96_well_plate_1300uL_Rb")


def build_workflow(topology: Topology) -> WorkflowTemplate:
    ml_star = topology.device("ml_star_position_1", Venus)

    # ------------------------------------------------------------ Actions
    # An action is one visit to one device. Its body is the commands the device runs.

    @orca.action(device=ml_star, inputs=[sample_plate], deck_positions={sample_plate: "sample_site"})
    async def run_variable_test(ctx: ActionContext):
        """Run the Venus method that reads the three parameters it is sent."""
        await ctx.device().run_protocol(
            "Cheshire Labs\\VariableAccessTesting.hsl",
            {"strParam": "strParam value transmitted", "intParam": 123, "fltParam": 1.003},
        )

    @orca.action(
        device=ml_star,
        inputs=[sample_plate, transfer_plate],
        deck_positions={sample_plate: "sample_site", transfer_plate: "transfer_site"},
    )
    async def run_plate_stamp(ctx: ActionContext):
        """Run the Venus method that stamps the sample plate into the transfer plate."""
        await ctx.device().run_protocol(
            "Cheshire Labs\\SimplePlateStamp.hsl",
            {"numOfPlates": 1, "waterVol": 30, "dyeVol": 10, "wait": 1, "tipEjectPos": 2, "clld": 1},
        )

    # ------------------------------------------------------------ Methods
    # A method is a named step of the assay. It lists the actions that make up the step.

    @orca.method
    async def example_method_1(ctx: MethodContext):
        yield run_variable_test

    @orca.method
    async def transfer_method(ctx: MethodContext):
        yield run_plate_stamp

    # ------------------------------------------------------------ Threads
    # A thread is the path of one piece of labware: its start, its methods in order, its end.
    # `orca.join` brings the labware to a method that another thread runs.

    @orca.thread(labware=sample_plate, start="plate_pad_1", end="plate_pad_2")
    async def sample_plate_thread(ctx: ThreadContext):
        yield example_method_1
        yield transfer_method

    @orca.thread(labware=transfer_plate, start="plate_pad_3", end="plate_pad_4")
    async def transfer_plate_thread(ctx: ThreadContext):
        yield orca.join()

    # ------------------------------------------------------------ Workflow
    # The workflow lists the threads. `wf.start` names the thread a run begins with.

    @orca.workflow(name="example_workflow")
    def example_workflow(wf: WorkflowContext):
        wf.start(sample_plate_thread)
        wf.thread(transfer_plate_thread)

    return example_workflow
