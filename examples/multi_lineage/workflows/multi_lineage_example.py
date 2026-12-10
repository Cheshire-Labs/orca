"""Several sample plates are mixed into one shared reservoir.

A submission names one group per sample plate. Every group gets its own sample plate,
and all of them share the one reservoir. The same workflow runs with one group or many.

Read this file top to bottom: labware, actions, methods, threads, workflow.
"""

import orca.orca as orca

from orca.sdk.devices import LiquidHandlerProtocol, Shaker
from orca.sdk.labware import GroupSharing, PlateTemplate, SubmissionBatching
from orca.sdk.build import Topology
from orca.sdk.workflow import (
    ActionContext,
    MethodContext,
    ThreadContext,
    WorkflowContext,
    WorkflowTemplate,
)


# ---------------------------------------------------------------- Labware

sample = PlateTemplate("sample", labware_type="Cor_Falcon_96_wellplate_340ul_Fb_Black")
reservoir = PlateTemplate(
    "reservoir",
    labware_type="AGenBio_1_troughplate_190000uL_Fl",
    group_sharing=GroupSharing.SHARED_ACROSS_GROUPS,
    submission_batching=SubmissionBatching.BATCHABLE,
)


def build_workflow(topology: Topology) -> WorkflowTemplate:
    station = topology.device("station", LiquidHandlerProtocol)
    reservoir_station = topology.device("reservoir_station", Shaker)

    # ------------------------------------------------------------ Actions
    # An action is one visit to one device. Its body is the commands the device runs.

    @orca.action(device=station, inputs=[sample, reservoir])
    async def mix(ctx: ActionContext) -> None:
        """Mix the sample plate into the reservoir."""
        await ctx.device().run_protocol("mix_sample_into_reservoir.pro", {})

    @orca.action(device=reservoir_station, inputs=[reservoir])
    async def rinse(ctx: ActionContext) -> None:
        """Shake the reservoir for 1 second at 200 rpm."""
        await ctx.device().shake(duration=1, speed=200)

    # ------------------------------------------------------------ Methods
    # A method is a named step of the assay. It lists the actions that make up the step.

    @orca.method
    async def sample_method(ctx: MethodContext):
        yield mix

    @orca.method
    async def reservoir_method(ctx: MethodContext):
        yield rinse

    # ------------------------------------------------------------ Threads
    # A thread is the path of one piece of labware: its start, its methods in order, its end.
    # `orca.join` brings the labware to a method that another thread runs.

    @orca.thread(
        labware=sample,
        start="start_pad",
        end="waste",
        contributes_to=["reservoir"],
    )
    async def sample_thread(ctx: ThreadContext):
        yield sample_method

    @orca.thread(labware=reservoir, start="reservoir_pad", end="reservoir_pad")
    async def reservoir_thread(ctx: ThreadContext):
        # One mix arrives per sample plate. The reservoir is rinsed when no more are coming.
        while ctx.has_more_work():
            yield orca.join(allows=[sample_method])
            if ctx.has_more_work():
                yield orca.park("reservoir_pad")
        yield reservoir_method

    # ------------------------------------------------------------ Workflow
    # The workflow lists the threads. `wf.start` names the thread a run begins with.

    @orca.workflow(name="multi_lineage_example")
    def workflow(wf: WorkflowContext):
        wf.start(sample_thread)
        # The reservoir thread starts when the first sample plate needs it.
        wf.thread(reservoir_thread)

    return workflow
