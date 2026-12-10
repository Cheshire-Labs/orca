"""One plate is heated to `heat_c` on a heater that Orca does not ship.

A person puts the plate on `input_pad`. In SIM and LIVE the thread waits there until the plate
is registered: `orca labware register plate --location input_pad`. A check run fills the pad itself.

Read this file top to bottom: labware, actions, methods, threads, workflow.
"""

import orca.orca as orca

from orca.sdk.build import Topology
from orca.sdk.labware import PlateTemplate
from orca.sdk.workflow import (
    MANUAL_PLACE,
    ActionContext,
    MethodContext,
    ThreadContext,
    VariableDefinition,
    WorkflowContext,
    WorkflowTemplate,
)

from ..topology import Heater


# ---------------------------------------------------------------- Labware

plate = PlateTemplate("plate", labware_type="Cor_Falcon_96_wellplate_340ul_Fb_Black")


def build_workflow(topology: Topology) -> WorkflowTemplate:
    heater = topology.device("heater", Heater)

    # ------------------------------------------------------------ Actions
    # An action is one visit to one device. Its body is the commands the device runs.

    @orca.action(device=heater, inputs=[plate])
    async def heat_and_read(ctx: ActionContext) -> None:
        """Heat the plate to `heat_c` and send the heater's reading as a `heated` event."""
        target = await ctx.param("heat_c", float)
        await ctx.device().heat(target)
        # The reading is the driver's answer as JSON. A check run's stand-in device answers with nothing.
        reading = await ctx.device().temperature()
        await ctx.emit("heated", data={"target": target, "reading": reading})

    # ------------------------------------------------------------ Methods
    # A method is a named step of the assay. It lists the actions that make up the step.

    @orca.method
    async def heat(ctx: MethodContext):
        yield heat_and_read

    # ------------------------------------------------------------ Threads
    # A thread is the path of one piece of labware: its start, its methods in order, its end.

    @orca.thread(labware=plate, start=("input_pad", MANUAL_PLACE), end="output_pad")
    async def plate_thread(ctx: ThreadContext):
        yield heat

    # ------------------------------------------------------------ Workflow
    # The workflow lists the threads. `wf.start` names the thread a run begins with.

    @orca.workflow(name="heat_a_plate")
    def workflow(wf: WorkflowContext):
        wf.variable("heat_c", VariableDefinition(type="float", default=40, min=20, max=95, unit="C"))
        wf.start(plate_thread)

    return workflow
