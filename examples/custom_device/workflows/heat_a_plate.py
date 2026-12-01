"""One plate goes to the heater, is heated to ``heat_c``, and the heater's reading is published.

The plate starts on ``input_pad``, where a person puts it. In SIM and LIVE the thread waits there until
the plate is registered: ``orca labware register plate --location input_pad``. A check run fills the pad itself.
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


plate = PlateTemplate("plate", labware_type="Cor_Falcon_96_wellplate_340ul_Fb_Black")


def build_workflow(topology: Topology) -> WorkflowTemplate:
    heater = topology.device("heater", Heater)

    @orca.action(device=heater, inputs=[plate])
    async def heat_and_read(ctx: ActionContext) -> None:
        target = await ctx.param("heat_c", float)
        await ctx.device().heat(target)
        # The answer is the driver's pydantic model as JSON. The check run's stand-in answers with nothing.
        reading = await ctx.device().temperature()
        await ctx.emit("heated", data={"target": target, "reading": reading})

    @orca.method
    async def heat(ctx: MethodContext):
        yield heat_and_read

    @orca.thread(labware=plate, start=("input_pad", MANUAL_PLACE), end="output_pad")
    async def plate_thread(ctx: ThreadContext):
        yield heat

    @orca.workflow(name="heat_a_plate")
    def workflow(wf: WorkflowContext):
        wf.variable("heat_c", VariableDefinition(type="float", default=40, min=20, max=95, unit="C"))
        wf.start(plate_thread)

    return workflow
