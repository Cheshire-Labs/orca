"""Public SDK surface for orca code-first execution model.

Usage:
    import orca.orca as orca

    @orca.action(device=pool, inputs=[plate_1, tips_96])
    async def run_step(ctx):
        await ctx.device().run_protocol("step.pro", {})

    @orca.method
    async def step(ctx):
        yield run_step

    @orca.thread(labware=plate_1, start=stacker, end=stacker)
    async def plate_journey(ctx):
        yield step

    @orca.thread(labware=tips, start=tip_stacker, end=waste)
    async def tips_journey(ctx):
        yield orca.join()

    @orca.workflow(name="my_assay")
    def workflow(wf):
        wf.start(plate_journey)
        wf.thread(tips_journey)
"""

from typing import Any, Callable, Dict, List, Optional, overload

from orca.resource_models.capacity import (
    CapacityExceededError,
    CapacityPolicy,
    OverflowAction,
)
from orca.resource_models.devices import Device
from orca.resource_models.labware import AnyLabwareTemplate, LabwareTemplate
from orca.workflow_models.labware_state import LabwareSlot
from orca.resource_models.resource_pool import ResourcePool
from orca.state.records import DeclaredTracking
from orca.resource_models.well_selector import WellSelector
from orca.variables.variable_definition import VariableDefinition
from orca.workflow_models.action_template import Action, ActionTemplate, ActionFunc
from orca.workflow_models.event_step import BranchStepTemplate, WaitStepTemplate
from orca.workflow_models.method import ExecutingMethod
from orca.workflow_models.method_template import (
    IMethodTemplate,
    JoinTemplate,
    MethodFunc,
    MethodTemplate,
    drain_pending_method_templates,
    register_pending_method,
)
from orca.workflow_models.overflow_strategy import (
    IOverflowStrategy,
    IWorkflowRef,
    RejectStrategy,
    SequentialStashStrategy,
)
from orca.workflow_models.park_template import ParkTemplate
from orca.workflow_models.status_enums import FailurePolicy
from orca.workflow_models.thread_template import (
    EndArg,
    StartArg,
    ThreadFunc,
    ThreadTemplate,
    drain_pending_thread_templates,
    register_pending_thread,
)
from orca.runtime.system_build import SystemBuild, Topology
from orca.sdk.package import build_system, build_system_from_package, build_topology_from_module
from orca.workflow_models.workflow_context import WorkflowContext
from orca.workflow_models.workflow_templates import WorkflowTemplate


@overload
def method(func: MethodFunc) -> MethodTemplate: ...
@overload
def method(
    *, failure_policy: FailurePolicy | None = None, name: str | None = None,
) -> Callable[[MethodFunc], MethodTemplate]: ...

def method(
    func: MethodFunc | None = None,
    failure_policy: FailurePolicy | None = None,
    name: str | None = None,
) -> MethodTemplate | Callable[[MethodFunc], MethodTemplate]:
    """Decorator that creates a MethodTemplate from an async generator.

    Usage:
        @orca.method                            # bare decorator
        @orca.method(failure_policy=...)        # with args
        @orca.method(name="weigh")              # named; the default is the function's name
    """
    def decorator(fn: MethodFunc) -> MethodTemplate:
        template = MethodTemplate(
            name=name if name is not None else fn.__name__,
            func=fn,
            failure_policy=failure_policy,
        )
        register_pending_method(template)
        return template
    if func is not None:
        return decorator(func)
    return decorator


def action(
    device: Device[Any] | ResourcePool,
    inputs: List[LabwareTemplate | AnyLabwareTemplate],
    outputs: Optional[List[LabwareTemplate | AnyLabwareTemplate]] = None,
    failure_policy: FailurePolicy | None = None,
    tag: str | None = None,
    deck_positions: Optional[Dict[LabwareTemplate, str]] = None,
    well_selectors: dict[str, WellSelector] | None = None,
    declares: DeclaredTracking | None = None,
    name: str | None = None,
) -> Callable[[ActionFunc], Action]:
    """Decorator that creates an Action template from an async function, named `name` or after the function."""
    def decorator(func: ActionFunc) -> Action:
        return Action(
            func=func,
            resource=device,
            inputs=inputs,
            outputs=outputs,
            failure_policy=failure_policy,
            tag=tag,
            deck_positions=deck_positions,
            well_selectors=well_selectors,
            declares=declares,
            name=name,
        )
    return decorator


def on(event_name: str, timeout: float | None = None) -> WaitStepTemplate:
    """Wait for a named event before continuing.

    Latch semantics: sees the latest publish regardless of timing.
    timeout=None (default) waits indefinitely.
    """
    return WaitStepTemplate(event_name=event_name, timeout=timeout)


def join(
    method: MethodTemplate | None = None,
    allows: list[MethodTemplate] | None = None,
) -> JoinTemplate:
    """Declare that this thread joins a shared method from spawn context.

    Usage in a thread generator:
        yield orca.join()                        # join whatever method spawned me
        yield orca.join(some_method)             # join a specific method
        yield orca.join(allows=[m1, m2])         # validated against allowed methods
    """
    return JoinTemplate(method=method, allows=allows)


def park(location: str | list[str]) -> ParkTemplate:
    """Suspend this thread at an author-declared parking spot until the engine wakes it.

    A list declares interchangeable spots (a hotel's pads); all are requested
    at once and the park completes at whichever is granted first. Route score
    drives that choice, not the order you list them (a held corridor position
    can outrank score). Parked labware is never relocated by the engine.

    Usage in a thread generator:
        yield orca.park("hotel_pad_1")
        yield orca.park([f"hotel_pad_{i}" for i in range(1, 13)])
    """
    return ParkTemplate(location=location)


def branch(
    event_name: str,
    branches: dict[str, list[IMethodTemplate]],
    timeout: float | None = None,
) -> BranchStepTemplate:
    """Branch on event value. Use ``"else"`` key for fallback."""
    return BranchStepTemplate(event_name=event_name, branches=branches, timeout=timeout)


def thread(
    labware: LabwareTemplate,
    start: StartArg,
    end: EndArg,
    uses: list[str] | None = None,
    required: bool = True,
    immovable: bool = False,
    name: str | None = None,
) -> Callable[[ThreadFunc], ThreadTemplate]:
    """Decorator that creates a ThreadTemplate from an async generator.

    The generator receives a ThreadContext and yields methods.
    start/end can be Location objects or string names (resolved by build_system).
    end also accepts a LIST of interchangeable candidate spots (a hotel's
    shelves); the thread ends at whichever is granted, so concurrent
    executions' plates take distinct shelves instead of stacking on one.
    Route score drives which one, not the order you list them.
    start also accepts a list: each new thread takes the first listed spot that is
    free, and end=BACK_TO_START brings it back to that spot. A DISPENSE start takes one source.

    uses: the receivers this thread works with, such as a plate it adds to or a
    tip rack it draws from. Name each by its ``labware=`` template name, not its
    thread function name. A receiver's slot closes, and its
    ``while ctx.has_more_work()`` loop ends, once no live thread lists it,
    directly or through a chain: if A lists B and B lists C, a live A keeps C open.
    Example (receiver labware template is ``final_plate``)::

        @orca.thread(labware=plate_1, start=..., end=...,
                     uses=["final_plate"])
        async def plate_1_journey(ctx):
            ...
            yield combine_plates  # feeds the `final_plate` receiver

    required (T6h): default True - every submitted LabwareGroup must carry
    a LabwareGroupMember whose thread_template_name matches this thread.
    Set ``required=False`` to allow groups to omit this thread; the thread
    only spawns for groups that explicitly name it. Useful for conditional
    per-group optional threads (e.g., spike-in controls). An action that asks
    for the plate of a thread its group left out pauses at CO_LABWARE_LOST.

    immovable (S3-R1): default False. When True, the engine's deadlock
    detector treats this thread's labware as a terminal blocker: any other
    thread requesting a location currently holding this labware fails fast
    with `UnresolvableDeadlockError` instead of silently retrying. Use for
    deck-resident reagents whose labware will not be moved by any thread.
    Cannot be combined with `wf.start()` -- enforced at build time.

    name: what a submission's ``thread_template_name`` calls this thread. The default is the function's name.
    """
    def decorator(func: ThreadFunc) -> ThreadTemplate:
        template = ThreadTemplate(
            labware_template=labware,
            start=start,
            end=end,
            func=func,
            uses=uses,
            required=required,
            immovable=immovable,
            name=name,
        )
        register_pending_thread(template)
        return template
    return decorator


WorkflowFunc = Callable[[WorkflowContext], None]


def workflow(
    name: str,
) -> Callable[[WorkflowFunc], WorkflowTemplate]:
    """Decorator that creates a WorkflowTemplate from a builder function.

    Usage::

        @orca.workflow(name="smc_assay")
        def smc_assay(wf):
            wf.start(plate_1_journey)
            wf.thread(tips_thread)
            wf.on("THREAD.CREATED", MyHandler())
    """
    def decorator(func: WorkflowFunc) -> WorkflowTemplate:
        import asyncio
        template = WorkflowTemplate(name)
        ctx = WorkflowContext(template)
        result = func(ctx)
        if asyncio.iscoroutine(result):
            raise TypeError(
                f"@orca.workflow function '{func.__name__}' must be a regular function, "
                "not async. Use wf.start(), wf.thread(), wf.on() to declare structure."
            )
        # Workflow-scoped drain: capture every method/thread that was
        # decorated since the previous @orca.workflow construction (or
        # since module import) and attach them to this workflow. Two
        # build_workflow() calls each get their own scope, so a method
        # defined inside workflow A's closure cannot leak into workflow B.
        # Method and thread names are unique per workflow (the registries
        # key by (workflow_name, name)), so two workflows may share a method
        # or thread name; the collision check fires when the workflow is
        # registered, not here.
        template.attach_bundled_templates(
            methods=drain_pending_method_templates(),
            threads=drain_pending_thread_templates(),
        )
        return template
    return decorator
