"""A plate is shaken on a shaker that the arm reaches from the other side.

Nothing here mentions a regrip. `teachpoints/robot1.json` says which side the gripper is on
at each position (`gripper_at`). Orca sends the plate through `regrip_pad` when the next
position needs it held the other way.

Read this file top to bottom: labware, actions, methods, threads, workflow.
"""

import orca.orca as orca

from orca.sdk.build import Topology
from orca.sdk.devices import Shaker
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


def build_workflow(topology: Topology) -> WorkflowTemplate:
    shaker = topology.device("shaker_1", Shaker)

    # ------------------------------------------------------------ Actions
    # An action is one step on one device. Its body is the commands the device runs.

    @orca.action(device=shaker, inputs=[sample_plate])
    async def shake(ctx: ActionContext) -> None:
        """Shake for 5 seconds at 300 rpm."""
        await ctx.device().shake(duration=5, speed=300)

    # ------------------------------------------------------------ Methods
    # A method is a named step of the assay. It lists the actions that make up the step.

    @orca.method
    async def shake_plate(ctx: MethodContext):
        yield shake

    # ------------------------------------------------------------ Threads
    # A thread is the path of one piece of labware: its start, its methods in order, its end.

    @orca.thread(labware=sample_plate, start="start_pad", end="end_pad")
    async def sample_plate_thread(ctx: ThreadContext):
        yield shake_plate

    # ------------------------------------------------------------ Workflow
    # The workflow lists the threads. `wf.start` names the thread a run begins with.

    @orca.workflow(name="regrip_pad")
    def workflow(wf: WorkflowContext):
        wf.start(sample_plate_thread)

    return workflow
