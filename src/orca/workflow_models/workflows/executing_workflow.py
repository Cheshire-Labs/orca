import logging
from abc import ABC, abstractmethod
from orca.events.event_bus_interface import EventHandlerType, IEventBus
from orca.events.event_channel import EventChannelRegistry
from orca.events.execution_context import GroupLifecycleContext, WorkflowExecutionContext
from orca.workflow_models.actions.move_handler import MoveHandler
from orca.system.reservation_manager.interfaces import IThreadReservationCoordinator
from orca.system.reservation_manager.location_reservation import LocationReservation
from orca.system.system_map import SystemMap
from orca.workflow_models.labware_threads.thread_manager import ThreadManager
from orca.workflow_models.labware_threads.executing_labware_thread import ExecutingLabwareThread
from orca.workflow_models.labware_threads.labware_thread import LabwareThreadInstance
from orca.system.reservation_manager.errors import (
    IThreadIncidentDeclarer,
    OrphanedBacklogContext,
    ThreadDiedContext,
)
from orca.workflow_models.method import ExecutingMethod
from orca.workflow_models.status_enums import LabwareThreadStatus, MethodStatus, WorkflowStatus
from orca.workflow_models.status_manager import StatusManager
from orca.workflow_models.thread_template import ThreadTemplate
from orca.workflow_models.workflows.workflow import IWorkflow, WorkflowInstance


import asyncio
from collections.abc import AsyncIterator, Coroutine
from contextlib import asynccontextmanager
from typing import Awaitable, Callable, Dict, List, Protocol

from orca.resource_models.labware import LabwareInstance
from orca.resource_models.labware_placement import Arrival, LabwarePlacer
from orca.resource_models.location import Location
from orca.resource_models.deck_site_location import DeckSiteLocation
from orca.resource_models.resources import IModeAware
from orca.workflow_models.labware_state import (
    ILabwareRegistry,
    IRegisteredThread,
    LabwareSlot,
)
from orca.resource_models.sharing import GroupSharing, SubmissionBatching
from orca.workflow_models.group_execution_context import GroupExecutionContext
from orca.resource_models.capacity import CapacityExceededError, OverflowAction
from orca.state.contents import LabwareContentsLedger
from orca.resource_models.labware_service_interface import ILabwareService
from orca.modes.run_modes import WorkflowRunMode
from orca.workflow_models.submission import ResolvedAcquisition
from orca.workflow_models.start_candidates import StartSpots, StartSpotsTakenError
from orca.workflow_models.labware_threads.executing_labware_thread import AutoSpawnCallback, CapacityPrecheckCallback
from orca.resource_models.labware_location_service import ILabwareLocationService
from orca.state.placement import PlacementState
from orca.workflow_models.overflow_strategy import (
    refuse_the_candidate,
    refuse_the_spawn,
    select_strategy,
)
from orca.workflow_models.workflows.workflow_registry import WorkflowRegistry
from orca.workflow_models.errors import SpawnContextUnavailableError, SpawnIncompatibleError
from orca.workflow_models.group_aware_labware_registry import GroupAwareLabwareRegistry
from orca.device_commands.exceptions import error_type_of


TakePlacedLabware = Callable[[Location, str], LabwareInstance | None]
"""Takes the unused labware of a template an operator placed at a location, or None. Once taken, no other thread gets it."""
GivePlacedLabwareBack = Callable[[LabwareInstance], None]
"""Gives back labware taken for a thread that was never made, so the next spawn can take it."""


class _LabwareAdder(Protocol):
    """Minimal subset of ISystem the reuse-bind path consumes.

    ISystem cannot be imported here without closing a cycle through
    system_interface (which already imports IExecutingWorkflowRegistry from
    this module). The narrow Protocol keeps the constructor typed without
    pulling the cycle in.
    """

    def add_labware(self, labware: LabwareInstance) -> None: ...
    @property
    def labwares(self) -> List[LabwareInstance]: ...
    @property
    def labware_location_service(self) -> ILabwareLocationService: ...
    @property
    def labware_placer(self) -> LabwarePlacer: ...
    @property
    def labware_contents(self) -> LabwareContentsLedger: ...
    @property
    def start_spots(self) -> StartSpots: ...

orca_logger = logging.getLogger("orca")

CreateThreadFn = Callable[
    [ThreadTemplate, ExecutingMethod | None, ResolvedAcquisition | None, WorkflowRunMode],
    Awaitable[LabwareThreadInstance],
]


async def _mode_at(location: Location, run_mode: WorkflowRunMode | None) -> WorkflowRunMode | None:
    """A site's device under a sim override is simulated even inside a LIVE run."""
    if run_mode is not None and isinstance(location, DeckSiteLocation) and isinstance(location.owner, IModeAware):
        return await location.owner.mode_under(run_mode)
    return run_mode


class ExecutingWorkflow(IWorkflow):
    def __init__(self,
                 workflow: WorkflowInstance,
                 thread_reservation_coordinator: IThreadReservationCoordinator,
                 system_thread_manager: ThreadManager,
                 event_bus: IEventBus,
                 move_handler: MoveHandler,
                 status_manager: StatusManager,
                 system_map: SystemMap,
                 create_thread_fn: CreateThreadFn | None = None,
                 labware_registry: ILabwareRegistry | None = None,
                 labware_service: ILabwareService | None = None,
                 system: _LabwareAdder | None = None,
                 ) -> None:
        self._workflow = workflow
        self._event_bus = event_bus
        self._labware_registry = labware_registry
        self._labware_service = labware_service
        self._system = system
        self._thread_reservation_coordinator = thread_reservation_coordinator
        self._thread_manager = system_thread_manager
        self._status_manager = status_manager
        self._move_handler = move_handler
        self._system_map = system_map
        self._create_thread_fn = create_thread_fn
        self._take_placed_labware: TakePlacedLabware | None = None
        self._give_placed_labware_back: GivePlacedLabwareBack | None = None
        self._context = WorkflowExecutionContext(execution_id=self._workflow.id, workflow_name=self._workflow.name)
        self._event_channel_registry = EventChannelRegistry()
        self._entry_threads: List[ExecutingLabwareThread] = []
        self._waiting_for_a_named_labware: set[asyncio.Task[None]] = set()
        self._unserved: list[tuple[str, ExecutingMethod, WorkflowRunMode]] = []
        self._named_partners_of_a_group: dict[tuple[str | None, str | None], dict[str, str]] = {}
        self._left_out_of_a_group: dict[tuple[str | None, str | None], dict[str, str]] = {}
        auto_spawn_callback = self._make_auto_spawn_callback()
        capacity_precheck_callback = self._make_capacity_precheck_callback()
        self._auto_spawn_callback = auto_spawn_callback
        self._capacity_precheck_callback = capacity_precheck_callback
        for entry_thread in self._workflow.entry_threads:
            self._entry_threads.append(self._create_wired_thread(entry_thread))
        self._spawned_threads: List[ExecutingLabwareThread] = []
        self._tick_loop_task: asyncio.Task[None] | None = None
        # Retained handle for every thread task this workflow schedules (entry,
        # auto-spawned, injected). Keyed by thread id so a re-spawn of the same
        # id overwrites rather than duplicates. ``stop_all_thread_tasks`` cancels
        # these on an abortive stop; without the handles, fire-and-forget
        # spawned-thread tasks would survive ``execution.task.cancel()`` and
        # leak reservations / re-drive stuck shared actions.
        self._thread_tasks: Dict[str, asyncio.Task[None]] = {}
        # Set while a pause is in force: a thread started after the pause
        # fan-out is not in it, so nothing else would hold it.
        self._new_threads_held = False
        self._new_threads_hold_reason = "manual"
        # Fires once entry threads have been scheduled as tasks and
        # workflow status is IN_PROGRESS, BEFORE awaiting their completion.
        # SystemRuntime gates the SubmissionStatus IN_PROGRESS transition on
        # this so the wire-shape "running" signal arrives promptly instead
        # of being held until every entry thread terminates (could be 80s+
        # on real hardware). The event remains set for the lifetime of the
        # workflow; consumers wait once and discard.
        self._entry_threads_started: asyncio.Event = asyncio.Event()
        # Tracks (submission_id, group_id) tuples whose GROUP.COMPLETED has
        # already been emitted; prevents double-firing as additional threads
        # in the same group terminate after the group's last member did.
        self._group_completed_emitted: set[tuple[str, str]] = set()
        # >0 while a submission is mid-injection; holds slot closes so a
        # mid-injection feeder terminal can't close a shared slot (see injecting()).
        self._pending_injections: int = 0
        self._injections_settled: asyncio.Event = asyncio.Event()
        self._injections_settled.set()
        # Cleared for good once wait_all_threads concludes: from then on this
        # workflow is finishing and cannot take another submission's threads.
        self._accepting_injections: bool = True
        self._incident_declarer: IThreadIncidentDeclarer | None = None
        # One-way teardown latch: parked receivers' STOPPED terminals land after
        # cleanup_parked_threads returns, so this is never cleared.
        self._tearing_down: bool = False
        self._subscribe_events()

    @property
    def id(self) -> str:
        return self._workflow.id
    
    @property
    def name(self) -> str:
        return self._workflow.name

    @property
    def thread_manager(self) -> ThreadManager:
        return self._thread_manager

    @property
    def event_bus(self) -> IEventBus:
        return self._event_bus
    
    @property
    def status(self) -> WorkflowStatus:
        status = self._status_manager.get_status(self._workflow.id)
        return WorkflowStatus[status]

    @status.setter
    def status(self, status: WorkflowStatus) -> None:
        self._status_manager.set_status("WORKFLOW", self._workflow.id, status.name, self._context)

    @property
    def entry_threads_started(self) -> asyncio.Event:
        """Fires when entry threads are scheduled and workflow is IN_PROGRESS.

        SystemRuntime awaits this between submitting and transitioning
        SubmissionStatus from ACCEPTED to IN_PROGRESS so operator-visible
        "running" lands promptly instead of being held until every entry
        thread completes.
        """
        return self._entry_threads_started

    async def start(self) -> None:
        """Run entry threads to completion. Errors raise after all complete.

        Three SRP-split phases:
          1. ``_begin_workflow_run`` flips workflow status to IN_PROGRESS
             and starts the tick loop.
          2. ``_schedule_entry_threads`` creates asyncio tasks for each
             entry thread.
          3. ``_await_entry_threads`` gathers the tasks and surfaces any
             thread errors as a uniform exception.

        ``entry_threads_started`` is fired via ``finally`` so a failure
        while starting (e.g. double-start RuntimeError) still unblocks any
        SystemRuntime caller waiting on the event. The caller then awaits
        the start coroutine itself to surface the underlying error,
        rather than hanging forever on a never-fired event.
        """
        try:
            self._begin_workflow_run()
            tasks = self._schedule_entry_threads()
        finally:
            self._entry_threads_started.set()
        await self._await_entry_threads(tasks)

    def _begin_workflow_run(self) -> None:
        """Validate the workflow is unstarted, start the tick loop, and
        transition status to IN_PROGRESS. Idempotency is rejected loudly
        rather than silently no-oping so double-starts surface as bugs."""
        self._tick_loop_task = asyncio.create_task(
            self._thread_reservation_coordinator.start_tick_loop()
        )
        if self.status != WorkflowStatus.CREATED:
            raise RuntimeError(
                f"Workflow {self._workflow.name} is already started or completed."
            )
        self.status = WorkflowStatus.IN_PROGRESS

    def _schedule_entry_threads(self) -> List[asyncio.Task[None]]:
        """Create one asyncio task per entry thread.

        ``asyncio.create_task`` schedules each coroutine on the event loop
        immediately; the tasks run concurrently when control yields. The
        returned list is awaited by ``_await_entry_threads`` so errors
        propagate uniformly.
        """
        tasks: List[asyncio.Task[None]] = []
        for thread in self._entry_threads:
            self._hold_if_held(thread)
            task = asyncio.create_task(thread.start())
            self._thread_tasks[thread.id] = task
            # Same record a spawned thread's crash leaves, filed the moment the
            # thread dies rather than when the gather below unwinds.
            task.add_done_callback(
                lambda t, th=thread: self._on_spawned_thread_done(t, th)
            )
            tasks.append(task)
        return tasks

    async def _await_entry_threads(
        self, tasks: List[asyncio.Task[None]],
    ) -> None:
        """Gather entry-thread runs; log each that ended with an error or was stopped, and re-raise.

        ``return_exceptions=True`` so one thread's failure doesn't cancel
        siblings mid-startup and leak reservations. Single failure
        re-raises the original exception (matches pre-gather behavior).
        Multiple failures wrap into a summary ``RuntimeError`` because
        ``ExceptionGroup`` is 3.11+ and orca-core targets 3.10.

        Known limitation: this waits for EVERY entry thread, so an entry-thread
        failure does not surface until its siblings also finish. A sited sibling
        entry thread parked at co-labware for the failed thread's labware waits
        unbounded (``co_labware_timeout`` defaults to None), so the raise is
        deferred until an operator stop breaks that wait. The co-labware wait is
        not reservation acquisition, so the reservation deadlock detector does not
        see it. The common convergence pattern is unaffected -- ``orca.join``
        contributors are auto-spawned ``wf.thread`` threads (not entry threads)
        and escalate promptly via their done-callback -- so only multiple
        ``wf.start`` entry threads co-locating with mixed siting hit this.
        """
        results = await asyncio.gather(*tasks, return_exceptions=True)
        errors = [
            (thread, result)
            for thread, result in zip(self._entry_threads, results)
            if isinstance(result, BaseException)
        ]
        if not errors:
            return
        for thread, exc in errors:
            self._log_entry_thread_end(thread, exc)
        if len(errors) == 1:
            raise errors[0][1]
        raise RuntimeError(
            f"{len(errors)} entry thread(s) ended with an error in workflow "
            f"'{self._workflow.name}': "
            + ", ".join(
                f"thread '{t.id}' raised {type(e).__name__}"
                for t, e in errors
            )
        ) from errors[0][1]

    def _log_entry_thread_end(self, thread: ExecutingLabwareThread, exc: BaseException) -> None:
        if isinstance(exc, asyncio.CancelledError):
            orca_logger.info(
                "Entry thread '%s' was stopped in workflow '%s'", thread.id, self._workflow.name,
            )
            return
        orca_logger.error(
            "Entry thread '%s' ended with an error in workflow '%s': %s",
            thread.id, self._workflow.name, exc, exc_info=exc,
        )

    async def _resolve_reuse_bind(
        self,
        template: ThreadTemplate,
        replaces_spent_labware: bool = False,
        *,
        run_mode: WorkflowRunMode | None = None,
    ) -> ResolvedAcquisition | None:
        """Return a `ResolvedAcquisition` for a reuse-bound thread, or None for the factory to make fresh labware.

        Labware of the template on the start is bound, and one the store still places there is bound again by its
        id. An empty start gets a fresh one, except on a LIVE device, where None lets the manual-place spawn ask a
        person. A wrong-template occupant raises `SpawnIncompatibleError`; a runtime built without `labware_service`
        and `system` raises `SpawnContextUnavailableError`. A start list is `_bind_from_a_start_list`.
        """
        if not template.start_reuse_existing:
            return None
        if replaces_spent_labware:
            # Adopting the used-up labware again would deplete on this
            # receiver's first contribution and overflow straight back into
            # the same stash. A handoff for any OTHER reason still adopts it.
            return self._a_free_start(template)
        if self._labware_service is None or self._system is None:
            raise SpawnContextUnavailableError(
                f"Thread template '{template.name}' uses "
                f"start_reuse_existing but ExecutingWorkflow was "
                f"constructed without labware_service and system refs."
            )
        if len(template.start_locations) > 1:
            return await self._bind_from_a_start_list(template, run_mode)
        # A concrete site or pad: resolve_journey_location rejects a device-endpoint start before a reuse thread
        # gets here. The read, the store lookup and the claim are one step under the spot's lock.
        start_loc = template.start_location
        async with start_loc.spawn_lock:
            found = await self._labware_standing_on(start_loc, template)
            if found is not None and start_loc.labware is found:
                return ResolvedAcquisition(labware_instance=found, start_location=start_loc)
            if found is not None:
                await self._claim(found, start_loc)
                bound, created_fresh = found, False
            elif await _mode_at(start_loc, run_mode) is WorkflowRunMode.LIVE:
                return None
            else:
                bound = await template.labware_template.create_instance()
                await self._claim(bound, start_loc)
                created_fresh = True
        return await self._finish_the_bind(start_loc, bound, created_fresh=created_fresh)

    async def _bind_from_a_start_list(
        self, template: ThreadTemplate, run_mode: WorkflowRunMode | None,
    ) -> ResolvedAcquisition | None:
        """Bind a labware of the template on a listed spot that no live thread uses; else make one on a spot nobody
        needs; else share the one in use. The scan and the claim are one step under the start spots' lock."""
        assert self._system is not None
        spots = self._system.start_spots
        in_use = {t.labware.id for t in self._thread_manager.threads if not t.has_completed()}
        async with spots.lock:
            standing: list[tuple[Location, LabwareInstance]] = []
            incompatible: list[SpawnIncompatibleError] = []
            for spot in template.start_locations:
                try:
                    found = await self._labware_standing_on(spot, template)
                except SpawnIncompatibleError as error:
                    incompatible.append(error)
                    continue
                if found is not None:
                    standing.append((spot, found))
            unused = next(((spot, found) for spot, found in standing if found.id not in in_use), None)
            if unused is not None:
                spot, found = unused
                if spot.labware is found:
                    return ResolvedAcquisition(labware_instance=found, start_location=spot)
                await self._claim(found, spot)
                return await self._finish_the_bind(spot, found, created_fresh=False)
            holders = spots.held_by(template.start_locations)
            blocked = {spot.position_id for spot, _ in standing} | {error.location for error in incompatible}
            free = next(
                (s for s in template.start_locations if s.position_id not in holders and s.position_id not in blocked),
                None,
            )
            if free is None:
                if standing:
                    spot, found = standing[0]
                    return ResolvedAcquisition(labware_instance=found, start_location=spot)
                if incompatible:
                    raise incompatible[0]
                raise StartSpotsTakenError(template.name, holders)
            if await _mode_at(free, run_mode) is WorkflowRunMode.LIVE:
                claim = spots.take([free], thread_name=template.name, held_by=f"a new {template.name} thread",
                                   owner=self._workflow.id)
                return ResolvedAcquisition(start_location=free, start_claim=claim)
            bound = await template.labware_template.create_instance()
            await self._claim(bound, free)
        return await self._finish_the_bind(free, bound, created_fresh=True)

    async def _labware_standing_on(self, spot: Location, template: ThreadTemplate) -> LabwareInstance | None:
        """The labware of this template on ``spot``, live or as the store last placed it; refuses another template's."""
        assert self._labware_service is not None
        existing = spot.labware or await self._labware_service.get_by_position(spot.position_id)
        if existing is None:
            return None
        if existing.template_name != template.labware_template.name:
            raise SpawnIncompatibleError(
                location=spot.position_id,
                expected_template=template.labware_template.name,
                actual_template=existing.template_name,
            )
        return existing

    async def _claim(self, labware: LabwareInstance, spot: Location) -> None:
        # The opening entry is written before the claim: a reader that sees the rack on its
        # site always sees its tips.
        assert self._system is not None
        await labware.enter_record(self._system.labware_contents)
        self._system.labware_placer.claim(labware, spot)

    async def _finish_the_bind(self, spot: Location, labware: LabwareInstance, *, created_fresh: bool) -> ResolvedAcquisition:
        """Record the bound labware outside the spot's lock: the store write is slow, and the claim already shows."""
        assert self._system is not None and self._labware_service is not None
        self._system.add_labware(labware)
        if created_fresh:
            # The placer saves the position next, which lets a restart rehydrate it and the next bind rebind to this id.
            await self._labware_service.register(labware, execution_id=self._workflow.id)
        # The slot is already claimed; write the remaining holders without re-writing it.
        await self._system.labware_placer.arrived(labware, spot, Arrival.BOUND)
        return ResolvedAcquisition(labware_instance=labware, start_location=spot, created_fresh=created_fresh)

    def _a_free_start(self, template: ThreadTemplate) -> ResolvedAcquisition | None:
        """The spot a new thread starts on, claimed, when it has a start list or comes back to its start.

        None keeps the template's one start for every other thread.
        """
        if len(template.start_locations) == 1 and not template.ends_back_to_start:
            return None
        if self._system is None:
            raise SpawnContextUnavailableError(
                f"Thread template '{template.name}' has a start list but ExecutingWorkflow was constructed "
                f"without a system ref."
            )
        claim = self._system.start_spots.take(
            template.start_locations, thread_name=template.name, held_by=f"a new {template.name} thread",
            owner=self._workflow.id,
        )
        return ResolvedAcquisition(start_location=claim.spot, start_claim=claim)

    async def _refuse_an_adopted_spent_labware(
        self,
        slot: LabwareSlot,
        template: ThreadTemplate,
        resolved: ResolvedAcquisition | None,
        contributor_method: ExecutingMethod,
    ) -> None:
        """Refuse when the labware just adopted from the deck is already used up.

        A receiver REPLACING spent labware never adopts, so this only ever fires
        on the adopt: the first contribution into the slot, against whatever was
        standing there when the run started. Before it, that labware was bound
        without being asked, and the shortfall surfaced inside the action body,
        at the instrument, with no replacement asked for.

        The refusal, rather than a replacement, because a reuse-bound thread has
        no route in. A replacement receiver would ask for a placement at a site
        the spent labware still physically occupies, and nothing here can take it
        off: no thread owns it, so no declared removal runs. So the contributor
        pauses and the operator is told both halves.

        Only an ADOPTED labware is asked. A freshly minted one holds what its
        template declares, and a labware nothing has ever described answers that
        it can continue: unknown is not empty, so it binds and the operator
        settles what it holds.
        """
        if resolved is None or resolved.created_fresh:
            return
        candidate = resolved.labware_instance
        if candidate is None:
            return
        demand = contributor_method.aggregate_demand(candidate.template_name)
        if await candidate.can_continue(demand):
            return
        where = (resolved.start_location or template.start_location).position_id
        refuse_the_candidate(
            slot, self,
            f"{candidate.name!r} at {where} was already used up when this run "
            f"started, so it has nothing for {contributor_method.name!r}. Take "
            f"it off {where}, put a fresh one there, state what it holds, then "
            f"retry.",
        )

    @staticmethod
    def _not_the_named_labware(labware_name: str, named: str, found: LabwareInstance | None) -> str:
        standing = "no labware" if found is None else f"{found.name!r} (barcode {found.barcode!r})"
        return (
            f"This step named the {labware_name!r} with barcode {named!r}, and {standing} is the one "
            f"it would be served by. Put the named labware there, or correct its barcode, then retry."
        )

    @staticmethod
    def _the_named_labware_takes_no_more(
        labware_name: str, named: str, labware: LabwareInstance, can_continue: bool,
    ) -> str:
        why = "its thread has taken all the work it accepts" if can_continue else "it is used up"
        return (
            f"This step named the {labware_name!r} with barcode {named!r}, and {why}. No other "
            f"labware can stand in for {labware.name!r}. Retry when its thread has finished"
            f"{'' if can_continue else ', after stating what it now holds'}."
        )

    def _thread_still_holding(self, named: str, slot_key: str) -> ExecutingLabwareThread | None:
        """This slot's own thread, when it is still finishing with the labware ``named`` names."""
        return next(
            (
                thread for thread in self.threads
                if thread.labware.barcode == named
                and not thread.has_completed()
                and thread.my_slot_key() == slot_key
            ),
            None,
        )

    def _remember_what_the_group_named(self, thread: LabwareThreadInstance) -> None:
        """A submission names partners and leaves out optional threads per group; threads spawned later inherit both."""
        group = (thread.submission_id, thread.group_id)
        if thread.named_partners:
            self._named_partners_of_a_group[group] = thread.named_partners
        if thread.left_out:
            self._left_out_of_a_group[group] = thread.left_out

    def _serve_when_free(
        self,
        finishing: ExecutingLabwareThread,
        labware_name: str,
        method: ExecutingMethod,
        run_mode: WorkflowRunMode,
    ) -> None:
        """Start the named labware's next thread for ``method`` once ``finishing`` has ended."""
        async def serve() -> None:
            await finishing.completed.wait()
            await self._serve_or_leave_unserved(labware_name, method, run_mode)

        self._in_the_background(serve())

    def _in_the_background(self, work: Coroutine[None, None, None]) -> None:
        task = asyncio.get_running_loop().create_task(work)
        self._waiting_for_a_named_labware.add(task)
        task.add_done_callback(self._waiting_for_a_named_labware.discard)

    async def _serve_or_leave_unserved(
        self, labware_name: str, method: ExecutingMethod, run_mode: WorkflowRunMode,
    ) -> None:
        """Run the spawn for a method nobody is at the spawn site for; a refusal is kept and retried on resume."""
        if (
            self._tearing_down
            or method.completed.is_set()
            or method.exit_signal.is_set()
            or not self._a_live_thread_owns(method)
            or self._auto_spawn_callback is None
        ):
            return
        try:
            await self._auto_spawn_callback(labware_name, method, run_mode)
        except CapacityExceededError as refusal:
            self._leave_unserved(labware_name, method, run_mode, refusal)
        except Exception as error:
            orca_logger.exception("Spawning %s for method %s failed", labware_name, method.name)
            self._leave_unserved(
                labware_name, method, run_mode,
                CapacityExceededError(f"{type(error).__name__}: {error}"),
            )

    def _a_live_thread_owns(self, method: ExecutingMethod) -> bool:
        # Aborting the owner thread ends it without ending its method.
        return any(
            thread.assigned_method is method
            and not thread.has_completed()
            and not method.shared_coord.is_contributor(thread.id)
            for thread in self.threads
        )

    def _leave_a_named_method_unserved(
        self,
        labware_name: str,
        method: ExecutingMethod,
        run_mode: WorkflowRunMode,
        refusal: CapacityExceededError,
    ) -> None:
        # A resident's one slot also hands off methods that name nothing; those refusals stay with the ending thread.
        if labware_name not in method.partner_barcodes:
            raise refusal
        self._leave_unserved(labware_name, method, run_mode, refusal)

    def _leave_unserved(
        self,
        labware_name: str,
        method: ExecutingMethod,
        run_mode: WorkflowRunMode,
        refusal: CapacityExceededError,
    ) -> None:
        """Keep a method whose labware was refused away from the spawn site, and pause the run with the reason.

        Resuming the execution runs the spawn again.
        """
        orca_logger.error("Method %s cannot be served by its %s: %s", method.name, labware_name, refusal)
        self._unserved.append((labware_name, method, run_mode))
        # A thread waiting empty-handed for a join cannot pause there; a request would stay latched on it.
        waiting_for_a_join = (
            [waiter for slot in self._labware_registry.all_slots().values() for waiter in slot.awaiting_threads]
            if self._labware_registry is not None else []
        )
        for thread in self.threads:
            if (
                not thread.has_completed()
                and thread.status is not LabwareThreadStatus.STOPPING
                and not any(thread is waiter for waiter in waiting_for_a_join)
            ):
                thread.request_pause(reason="system", message=str(refusal))

    def retry_the_unserved(self) -> None:
        """Run the spawn again for each method whose labware was refused away from the spawn site."""
        unserved, self._unserved = self._unserved, []
        for labware_name, method, run_mode in unserved:
            self._in_the_background(self._serve_or_leave_unserved(labware_name, method, run_mode))

    async def _find_the_named_partner(
        self,
        template: ThreadTemplate,
        named: str,
        slot_key: str,
    ) -> ResolvedAcquisition:
        """The labware a partner constraint names, and where its thread starts. Binds nothing.

        Refuses, pausing the contributor, when the named labware cannot serve: nobody holds the
        barcode, it is another kind of labware, it left the system, or another thread has it.
        """
        labware_name = template.labware_template.name
        if self._labware_service is None or self._system is None:
            raise SpawnContextUnavailableError(
                f"Thread template '{template.name}' was asked for the labware with barcode "
                f"{named!r} but ExecutingWorkflow was constructed without labware_service and system refs."
            )
        stored = await self._labware_service.get_by_barcode(named)
        if stored is None:
            refuse_the_spawn(self, slot_key, (
                f"This step named the {labware_name!r} with barcode {named!r}, and no labware "
                f"with that barcode is registered. Register it, then retry."
            ))
        live = next((lw for lw in self._system.labwares if lw.id == stored.id), None)
        if live is None:
            refuse_the_spawn(self, slot_key, (
                f"This step named the {labware_name!r} with barcode {named!r}. Labware {stored.id} "
                f"holds that barcode and is no longer in the running system: it was discharged or "
                f"cleared. Name a labware that is here, then retry."
            ))
        if live.template_name != labware_name:
            refuse_the_spawn(self, slot_key, (
                f"This step named the {labware_name!r} with barcode {named!r}, and that barcode "
                f"belongs to {live.name!r}, which is a {live.template_name!r}. Correct the barcode, then retry."
            ))
        holder = next(
            (
                thread for thread in self._thread_manager.threads
                if thread.labware.id == live.id and not thread.has_completed()
            ),
            None,
        )
        if holder is not None:
            refuse_the_spawn(self, slot_key, (
                f"This step named the {labware_name!r} with barcode {named!r}, and {live.name!r} is "
                f"in use by thread {holder.name!r}. Retry when that thread has finished."
            ))
        locations = self._system.labware_location_service
        try:
            standing = locations.placement(live) is PlacementState.PRESENT
        except KeyError:
            standing = False
        if standing:
            return ResolvedAcquisition(labware_instance=live, start_location=locations.get(live))
        if template.start_dispense:
            refuse_the_spawn(self, slot_key, (
                f"This step named the {labware_name!r} with barcode {named!r}. {live.name!r} is not "
                f"on the deck, and '{template.name}' takes its labware from a dispenser, which cannot "
                f"be asked for one barcode. Put the labware on the deck and register where it is, then retry."
            ))
        return ResolvedAcquisition(labware_instance=live)

    async def _bind_reuse_or_refuse(
        self, slot: LabwareSlot, template: ThreadTemplate, run_mode: WorkflowRunMode,
    ) -> ResolvedAcquisition | None:
        try:
            return await self._resolve_reuse_bind(
                template, replaces_spent_labware=slot.receiver_spent, run_mode=run_mode,
            )
        except SpawnIncompatibleError as error:
            refuse_the_candidate(
                slot, self,
                f"{error}. Discharge it, put a {template.labware_template.name} there, then retry.",
            )
        except StartSpotsTakenError as error:
            refuse_the_spawn(self, slot.slot_key, str(error))

    def _make_auto_spawn_callback(self) -> AutoSpawnCallback | None:

        if self._create_thread_fn is None:
            return None
        if self._workflow.template is None:
            return None

        async def callback(
            labware_name: str,
            shared_method: ExecutingMethod,
            run_mode: WorkflowRunMode,
        ) -> None:
            assert self._workflow.template is not None
            assert self._labware_registry is not None, (
                "ExecutingWorkflow requires a labware registry. "
                "Factory must provide InMemoryLabwareRegistry or equivalent."
            )
            template = self._workflow.template.require_auto_spawn_template(labware_name)

            # The contributor thread's group/submission context (if any)
            # was stashed on shared_method in _auto_spawn_for_action. Pass it
            # to slot_key_for so GroupAwareLabwareRegistry can compose the
            # per-(template, group, submission) key.
            ctx = shared_method.contributor_context
            named = shared_method.partner_barcodes.get(labware_name)
            slot_key = self._labware_registry.slot_key_for(template, ctx, named)
            slot = self._labware_registry.get_or_create_slot(slot_key, labware_name)
            slot.on_awaiting_join = self._on_receiver_awaiting_join
            slot.on_refused_handoff = self._leave_a_named_method_unserved

            if slot.orphaned:
                # Quarantined: never bind or mint; the execution-level resume
                # disposes of the stash with the rest (accept-partial).
                slot.pending.append(shared_method)
                return

            # Under slot.spawn_lock: check-then-create must be atomic per slot.
            async with slot.spawn_lock:
                if slot.has_active_thread():
                    active = slot.active_thread
                    assert active is not None
                    active_lw = active.thread_instance.labware
                    if named is not None and active_lw.barcode != named:
                        refuse_the_spawn(self, slot_key, self._not_the_named_labware(labware_name, named, active_lw))
                    demand = shared_method.aggregate_demand(active_lw.template_name)
                    can_continue = await active_lw.can_continue(demand)
                    # Re-validate after the await: can_continue() may have drained
                    # the receiver, so binding below would land on a leaving thread.
                    if not slot.has_active_thread():
                        pass  # fall through to fresh-receiver branch below
                    elif can_continue and slot.has_room():
                        lt = active.labware_template
                        if lt is not None:
                            shared_method.assign_thread(lt, active.thread_instance)
                        shared_method.set_pool_index(
                            labware_name, slot.contributions_to_active,
                        )
                        slot.queue.put_nowait(shared_method)
                        slot.contributions_to_active += 1
                        return
                    else:
                        # A full receiver already ends on its own; a spent one
                        # has no other way to hear its labware is used up.
                        if not can_continue:
                            slot.mark_receiver_spent()
                        if named is not None:
                            refuse_the_spawn(self, slot_key, self._the_named_labware_takes_no_more(
                                labware_name, named, active_lw, can_continue,
                            ))
                        select_strategy(slot).on_overflow(slot, shared_method, self)
                        return

                # Quarantine can land during the awaits above; re-check in-lock
                # so the fall-through stashes, never mints into the backlog.
                if slot.orphaned or slot.waits_for_its_handoff():
                    slot.pending.append(shared_method)
                    return

                # No active thread: first contributor mints the receiver, inheriting its
                # group/submission identity (group_id cleared for SHARED_ACROSS_GROUPS).
                assert self._create_thread_fn is not None
                placed: ResolvedAcquisition | None = None
                if named is not None and not template.start_reuse_existing:
                    finishing = self._thread_still_holding(named, slot_key)
                    if finishing is not None:
                        # One labware has one thread: the next one starts when this one has finished.
                        if slot.active_thread is None:
                            self._serve_when_free(finishing, labware_name, shared_method, run_mode)
                        else:
                            slot.pending.append(shared_method)
                        return
                    resolved: ResolvedAcquisition | None = await self._find_the_named_partner(
                        template, named, slot_key,
                    )
                else:
                    resolved = await self._bind_reuse_or_refuse(slot, template, run_mode)
                    if resolved is None and named is None:
                        resolved = placed = self._placed_at_the_start(template)
                    if resolved is None and not template.start_reuse_existing:
                        try:
                            resolved = self._a_free_start(template)
                        except StartSpotsTakenError as error:
                            refuse_the_spawn(self, slot_key, str(error))
                    adopted = resolved.labware_instance if resolved is not None else None
                    if named is not None and (adopted is None or adopted.barcode != named):
                        refuse_the_spawn(self, slot_key, self._not_the_named_labware(labware_name, named, adopted))
                try:
                    await self._refuse_an_adopted_spent_labware(
                        slot, template, resolved, shared_method,
                    )
                    thread_instance = await self._create_thread_fn(
                        template, None, resolved, run_mode,
                    )
                except BaseException:
                    if resolved is not None and resolved.start_claim is not None and self._system is not None:
                        self._system.start_spots.give_back(resolved.start_claim)
                    if placed is not None and placed.labware_instance is not None and self._give_placed_labware_back:
                        self._give_placed_labware_back(placed.labware_instance)
                    raise
                if named is not None:
                    thread_instance.set_named_barcode(named)
                if ctx is not None:
                    is_shared = (
                        template.labware_template.group_sharing
                        is GroupSharing.SHARED_ACROSS_GROUPS
                    )
                    # A thread every group or submission uses serves them all, so it carries no one group's partners.
                    serves_one_group = not (
                        is_shared
                        or template.start_reuse_existing
                        or template.labware_template.submission_batching is SubmissionBatching.BATCHABLE
                    )
                    if serves_one_group:
                        group = (ctx.submission_id, ctx.group_id)
                        thread_instance.set_named_partners(self._named_partners_of_a_group.get(group, {}))
                        thread_instance.set_left_out(self._left_out_of_a_group.get(group, {}))
                    thread_instance.set_group_id(None if is_shared else ctx.group_id)
                    thread_instance.set_submission_id(ctx.submission_id)
                    thread_instance.set_batch_mode(ctx.batch_mode)
                shared_method.assign_thread(template.labware_template, thread_instance)
                shared_method.set_pool_index(labware_name, 0)
                slot.queue.put_nowait(shared_method)
                executing_thread = self.add_thread(thread_instance)
                slot.active_thread = executing_thread
                slot.contributions_to_active = 1
                # Reset drained for the fresh receiver: a stale True here would make
                # every later contributor spawn another receiver (ghost cascade).
                slot.receiver_drained = False
                slot.receiver_spent = False
                slot.policy = self._workflow.template.get_capacity_policy(
                    template.labware_template.name
                )
                slot.overflow_strategy = self._workflow.template.get_overflow_strategy(
                    template.labware_template.name
                )
                if not executing_thread.manual_start:
                    self.start_thread(executing_thread)

        return callback

    def _make_capacity_precheck_callback(self) -> CapacityPrecheckCallback | None:
        """Build the side-effect-free pre-check used by _auto_spawn_for_action.

        Mirrors the active-receiver capacity branch of the spawn callback but
        commits nothing about the CONTRIBUTION: no queue puts, no
        contributions_to_active increment, no slot.pending mutation. It does
        record depleted labware on the slot, which is a fact about the
        receiver rather than a routing decision. If the spawn would overflow
        with OverflowAction.REJECT, invokes the slot's strategy
        (which emits REJECTED and raises) so the action-loop wrapper
        can pause the contributor before any partial multi-input commit.
        """
        if self._workflow.template is None or self._labware_registry is None:
            return None

        async def precheck(labware_name: str, ctx: GroupExecutionContext | None,
                           contributor_method: ExecutingMethod) -> None:
            assert self._workflow.template is not None
            assert self._labware_registry is not None
            template = self._workflow.template.get_auto_spawn_template(labware_name)
            if template is None:
                return
            named = contributor_method.partner_barcodes.get(labware_name)
            slot_key = self._labware_registry.slot_key_for(template, ctx, named)
            slot = self._labware_registry.get_slot(slot_key)
            if slot is None or not slot.has_active_thread():
                if (
                    named is not None
                    and not template.start_reuse_existing
                    and self._thread_still_holding(named, slot_key) is None
                ):
                    await self._find_the_named_partner(template, named, slot_key)
                return
            active = slot.active_thread
            assert active is not None
            active_lw = active.thread_instance.labware
            if named is not None and active_lw.barcode != named:
                refuse_the_spawn(self, slot_key, self._not_the_named_labware(labware_name, named, active_lw))
            demand = contributor_method.aggregate_demand(active_lw.template_name)
            can_continue = await active_lw.can_continue(demand)
            # Re-validate after the await: the receiver may have exhausted
            # its user generator during can_continue() and flipped the
            # slot's drained flag. Pre-check is side-effect-free; if the
            # receiver is now drained we have nothing to overflow against.
            if not slot.has_active_thread():
                return
            if can_continue and slot.has_room():
                return
            if named is not None:
                refuse_the_spawn(self, slot_key, self._the_named_labware_takes_no_more(
                    labware_name, named, active_lw, can_continue,
                ))
            if not can_continue:
                # Not a commitment about this contribution: a statement about
                # the receiver. Under REJECT the strategy below
                # raises, so the commit callback never runs and this is the
                # only place a depleted receiver would ever hear about it.
                slot.mark_receiver_spent()
            if slot.policy is None:
                return
            if slot.policy.overflow_action is not OverflowAction.REJECT:
                return
            select_strategy(slot).on_overflow(slot, contributor_method, self)

        return precheck

    def _subscribe_events(self) -> None:
        # The bus is shared by every run, so each handler hears only this run, and only until it ends.
        self._event_subscriptions: list[tuple[str, EventHandlerType]] = [
            (event.event_name, self._event_bus.subscribe_to_one_execution(event.event_name, self.id, event.handler))
            for event in self._workflow.event_hooks
        ]

    def stop_hearing_events(self) -> None:
        """Remove this run's `wf.on` handlers from the bus."""
        for event_name, handler in self._event_subscriptions:
            self._event_bus.unsubscribe(event_name, handler)
        self._event_subscriptions = []

    def add_thread(self, thread: LabwareThreadInstance) -> ExecutingLabwareThread:
        """Create executing thread, track it, and fire THREAD.CREATED."""
        executing_thread = self._create_wired_thread(thread)
        self._spawned_threads.append(executing_thread)
        return executing_thread

    def _create_wired_thread(self, thread: LabwareThreadInstance) -> ExecutingLabwareThread:
        self._remember_what_the_group_named(thread)
        executing_thread = self._thread_manager.create_executing_thread(thread.id, self._context)
        executing_thread.set_event_channel_registry(self._event_channel_registry)
        if self._auto_spawn_callback is not None:
            executing_thread.set_auto_spawn_callback(self._auto_spawn_callback)
        if self._capacity_precheck_callback is not None:
            executing_thread.set_capacity_precheck_callback(self._capacity_precheck_callback)
        executing_thread.set_plates_in_the_way_callback(self.plates_in_the_way)
        if self._labware_registry is not None:
            executing_thread.set_labware_registry(self._labware_registry)
        executing_thread.set_work_finished_hook(self._on_thread_work_finished)
        return executing_thread

    def add_entry_threads(self, new_entry_threads: List[LabwareThreadInstance]) -> None:
        """Attach entry threads to a running ExecutingWorkflow.

        Used by SystemRuntime._inject_submission to deliver a second
        submission's groups into an already-booted execution. Each thread
        must already be registered with the system's ThreadRegistry
        (typically via system.add_thread(...)) before calling this.

        Each new thread is wrapped via add_thread (which wires callback +
        labware registry + terminal hook) and started as a task on the
        running event loop. The wrapper appends to _spawned_threads, which
        wait_all_threads already polls for late additions.
        """
        for entry_thread in new_entry_threads:
            executing_thread = self.add_thread(entry_thread)
            self._hold_if_held(executing_thread)
            task = asyncio.create_task(executing_thread.start())
            self._thread_tasks[executing_thread.id] = task

    def _on_thread_work_finished(self, thread: ExecutingLabwareThread) -> None:
        """A thread stopped being able to contribute: it went terminal, or it
        parked waiting for an operator to collect its labware.

        Quarantines any slot orphaned by an abnormal receiver death, then
        re-evaluates open receiver slots for close eligibility, then fires
        GROUP.{group_id}.COMPLETED when all threads of a given
        (submission_id, group_id) pair have reached terminal (idempotent via
        ``_group_completed_emitted``). Only the close evaluation is due on the
        collection park: the quarantine branch reads terminal states, and the
        group-completed check reads ``has_completed``, which that park is not.
        """
        # FAILED belongs with the rest: a receiver that died owing work strands
        # its backlog whether it was aborted or crashed.
        if thread.status in (
            LabwareThreadStatus.ABORTED,
            LabwareThreadStatus.STOPPED,
            LabwareThreadStatus.FAILED,
        ):
            try:
                self._quarantine_orphaned_slots(thread)
            except Exception:
                # A quarantine bug must not convert a routine operator abort
                # into an execution FAILURE via the done-callback chain.
                orca_logger.exception(
                    "Quarantine sweep failed for terminal thread %s", thread.name,
                )
        self._evaluate_slot_closures()
        self._maybe_fire_group_completed(thread)

    def _quarantine_orphaned_slots(self, dead: ExecutingLabwareThread) -> None:
        """Quarantine every slot whose active receiver just died owing work.

        Fully synchronous (atomic on the event loop). Backlog methods are
        bound to the dead thread, so re-routing them is never legal (the
        DoubleAssignment class): the slot is flagged ``orphaned``, in-scope
        threads are pause-requested, and an ORPHANED_BACKLOG incident points
        the operator at the execution-level resume (accept-partial). A
        DRAINED receiver is excluded: its generator already exhausted, it
        died owing nothing, and its leftovers belong to the successor-handoff
        flow (a successor mint may already be in flight under spawn_lock).
        Join waiters are excluded from the pause fan-out (an empty-handed
        ``await_next_method`` races only the stop event and cannot pause), and
        so are STOPPING threads (a latched pause would wedge their stop). An
        EMPTY pause set skips the quarantine entirely: everyone in scope is
        dying, done, or waiting -- a whole-teardown, not an orphaned
        convergence with live owners to protect.
        """
        if self._tearing_down or self._labware_registry is None:
            return
        in_flight = dead.assigned_method
        if in_flight is not None and (
            in_flight.completed.is_set()
            or not in_flight.shared_coord.is_contributor(dead.id)
        ):
            in_flight = None
        all_slots = list(self._labware_registry.all_slots().values())
        awaiting = [w for s in all_slots for w in s.awaiting_threads]
        for slot in all_slots:
            if slot.orphaned or slot.active_thread is not dead or slot.receiver_drained:
                continue
            undelivered = slot.undelivered_count()
            if undelivered == 0 and in_flight is None:
                continue
            group_scope, submission_scope = self._labware_registry.slot_scope(slot.slot_key)
            to_pause = [
                t for t in self.threads
                if t is not dead
                and not t.has_completed()
                and t.status is not LabwareThreadStatus.STOPPING
                and self._thread_in_scope(t, group_scope, submission_scope)
                and not any(t is w for w in awaiting)
            ]
            # Nobody to protect: every in-scope peer is dying, done, or a join
            # waiter -- a whole-teardown stop, not an orphaned convergence.
            if not to_pause:
                continue
            slot.orphaned = True
            slot.orphaned_in_flight = in_flight
            paused: list[str] = []
            pause_message = (
                f"orphaned backlog: slot '{slot.slot_key}' quarantined, "
                f"{undelivered} contribution(s) undelivered"
            )
            for t in to_pause:
                t.request_pause(reason="system", message=pause_message)
                paused.append(t.id)
            self._event_bus.emit(f"SLOT.{slot.slot_key}.ORPHANED", self._context)
            orca_logger.info(
                "Slot orphaned [%s]: receiver %s %s, %d undelivered%s; "
                "pause requested: %s",
                slot.slot_key, dead.name, dead.status.name, undelivered,
                f", in-flight {in_flight.name}" if in_flight is not None else "",
                ", ".join(paused) or "none",
            )
            if self._incident_declarer is None:
                continue
            try:
                self._incident_declarer.declare_orphaned_backlog(
                    self._workflow.id,
                    OrphanedBacklogContext(
                        slot_key=slot.slot_key,
                        labware_template_name=slot.labware_template_name,
                        receiver_thread_id=dead.id,
                        receiver_thread_name=dead.name,
                        receiver_status=dead.status.name,
                        undelivered_count=undelivered,
                        in_flight_method_name=(
                            in_flight.name if in_flight is not None else None
                        ),
                        pause_requested_thread_ids=tuple(paused),
                    ),
                )
            except Exception:
                orca_logger.exception(
                    "Failed to record ORPHANED_BACKLOG for slot %s", slot.slot_key,
                )

    async def drain_orphaned_slots(self) -> None:
        """Accept-partial disposal, run on execution-level resume.

        Per slot, ALL slot mutation is one synchronous step (pop the backlog,
        clear the quarantine, reset, close) so late stashes and a second
        drain cannot interleave; the popped methods are then disposed of
        CONCURRENTLY (an abort can block on ``resolving_action_lock`` held
        across an hours-long reservation wait; its ``exit_signal`` is set
        before that lock, so parked owners are already released). Methods
        owned by an error-paused participant or with an action mid-execution
        are left to their own recovery channels.
        """
        if self._labware_registry is None:
            return
        to_dispose: list[ExecutingMethod] = []
        for slot in self._labware_registry.all_slots().values():
            if not slot.orphaned:
                continue
            collected: list[ExecutingMethod] = []
            while not slot.queue.empty():
                item = slot.queue.get_nowait()
                # Sentinel reachable: a slot can close before its receiver dies.
                if not isinstance(item, ExecutingMethod):
                    continue
                if item.completed.is_set():
                    continue
                collected.append(item)
            while slot.pending:
                method = slot.pending.popleft()
                if not method.completed.is_set():
                    collected.append(method)
            if slot.orphaned_in_flight is not None:
                if not slot.orphaned_in_flight.completed.is_set():
                    collected.append(slot.orphaned_in_flight)
                slot.orphaned_in_flight = None
            slot.orphaned = False
            slot.active_thread = None
            slot.contributions_to_active = 0
            slot.receiver_drained = False
            slot.receiver_spent = False
            slot.close()
            orca_logger.info(
                "Accept-partial drain [%s]: %d undelivered method(s) collected",
                slot.slot_key, len(collected),
            )
            to_dispose.extend(collected)
        if to_dispose:
            await asyncio.gather(
                *(self._dispose_orphaned_method(m) for m in to_dispose)
            )

    async def _dispose_orphaned_method(self, method: ExecutingMethod) -> None:
        """Abort one orphaned method; skip those owned by another recovery channel.

        The skip checks and ``abort()``'s synchronous prefix (where the
        user-task cancel lives) run in one sync segment, so an owner cannot
        reach ``execute()`` between check and abort.
        """
        error_paused = any(
            t.is_error_paused
            for t in self.threads
            if t.id in method.participating_thread_ids
        )
        if error_paused:
            orca_logger.info(
                "Accept-partial: leaving '%s' to error recovery", method.name,
            )
            return
        current = method.current_action
        if current is not None and current.action.user_task_running:
            orca_logger.info(
                "Accept-partial: '%s' is mid-execution; left to complete",
                method.name,
            )
            return
        if method.status is MethodStatus.CREATED:
            method.mark_skipped()
            return
        await method.abort()

    @asynccontextmanager
    async def injecting(self) -> AsyncIterator[None]:
        """Hold slot closes while a submission is being injected.

        A joining submission's feeder threads are accepted before they are
        registered live (an ``await`` for acquisition resolution then entry-thread
        build). If an existing feeder terminates in that window,
        ``_evaluate_slot_closures`` would see no live feeder for a shared
        receiver's slot and close it prematurely, stranding the joining feeder
        into a duplicate receiver. Guarding the window defers such closes; the
        ``finally`` re-evaluates once the joining feeders are live so any close
        legitimately due during the window still fires. Nests via the counter.
        """
        self._pending_injections += 1
        self._injections_settled.clear()
        try:
            yield
        finally:
            self._pending_injections -= 1
            if self._pending_injections == 0:
                self._injections_settled.set()
            self._evaluate_slot_closures()

    def _on_receiver_awaiting_join(self) -> None:
        """Await-transition trigger, wired onto every slot via ``on_awaiting_join``.

        A receiver starting an empty-handed join wait can complete an "all
        in-scope threads waiting or done" state, and no thread terminal fires
        at that moment; without this trigger the close that has become due
        would never be evaluated and the workflow would wait forever.
        """
        self._evaluate_slot_closures()

    def _evaluate_slot_closures(self) -> None:
        """Close every open receiver slot whose contribution window is over.

        A slot closes when either:
        - threads list it in ``uses=[<labware name>]`` and none
          of its in-scope transitive feeders is still live (a live upstream
          thread that will still produce a feeder holds the slot open); or
        - it has NO declared feeder and no in-scope WORKER remains.

        "Live" here is ``has_finished_its_work``, not ``has_completed``: a
        thread parked waiting for an operator to collect its labware has made
        every contribution it will make. Counting it live held the receiver
        open, and every labware joined to that receiver on its deck slot,
        until someone walked over to the bench.

        A worker is any live in-scope thread that is not currently an
        empty-handed AWAITING-JOIN receiver of an open slot. Such receivers
        (suspended in ``await_next_method`` with nothing queued) are purely
        reactive: they resolve no actions, so they can demand nothing and hold
        nothing open. An EXECUTING thread counts as a worker for EVERY slot,
        receiver or not: which methods it will still yield is opaque (the
        engine never introspects generator bodies), so any live non-waiting
        thread may still demand any labware. A receiver awaiting a join on a
        CLOSED slot also counts as a worker: the close sentinel guarantees it
        wakes, and it may yield post-loop demand.

        The verdicts are insertion-order-free, which takes three rules because
        closes are one-way and closing a slot with a waiting receiver LIFTS
        that receiver's exclusion (awaiting-join on a CLOSED slot = worker):
        (1) each pass runs the FEEDER sweep first -- feeder decisions read
        only thread liveness, so they are mutually order-independent -- and
        restarts if any fired; (2) within the worker sweep, slots whose close
        can lift an exclusion (those holding a waiting receiver) are decided
        BEFORE slots that cannot (e.g. an open slot whose receiver already
        drained), so a lift is never forfeited to iteration order; (3) the
        worker sweep restarts on its FIRST close, so every later decision
        sees the rebuilt exclusion set. Guarantee stated precisely: no slot's
        verdict is taken before every close that could lift an exclusion
        affecting it has fired. In the symmetric mutual-hold case WHICH
        waiting-receiver slot closes first still follows iteration order --
        both choices are correct, exactly one closes per evaluation, and the
        wake cascade converges the rest. Terminates in at most
        open-slot-count restarts and is monotone-safe (a close only shrinks
        the excluded set, holding remaining slots open MORE readily). Fired
        on every thread terminal, every empty-handed join wait
        (``_on_receiver_awaiting_join``), and injection-window exit; held
        while a submission injection is in flight.

        Liveness is scoped to the slot's own group/submission (decoded from the
        slot key): a sibling submission's threads never hold an isolated slot
        open. A no-feeder receiver closes as soon as its in-scope threads are
        all waiting or done -- nothing is held open waiting for a submission
        that may never come (explicit hold-across-a-gap is a separate opt-in).

        The worker branch remains the termination guarantee for orphaned
        ``while ctx.has_more_work()`` receivers: demand can only originate
        from a live non-waiting thread, so once everything in scope is waiting
        or done the close always fires, and the sentinel wake cascades the
        remaining waiting receivers out one per wake.

        Closing is idempotent and only wakes a receiver blocked on its slot;
        in-progress work is unaffected, and work queued behind the close
        sentinel is still served (see ``LabwareSlot.close``). Quarantined
        (``orphaned``) slots are excluded entirely: they neither close nor
        decide until the operator's execution-level resume disposes of the
        backlog.

        Limitation: closure is still a prediction. A chain of ``uses`` holds a
        receiver open across gaps the parked check cannot see, so listing
        receivers in ``uses`` is how an author keeps one open.
        """
        if self._labware_registry is None or self._workflow.template is None:
            return
        if self._pending_injections > 0:
            return
        template = self._workflow.template
        while True:
            open_slots = [
                slot for slot in self._labware_registry.all_slots().values()
                if not slot.is_closed and not slot.orphaned
            ]
            if not open_slots:
                return
            # Identity list (not a set): mirrors the `t is p` comparison and
            # keeps unhashable test stubs usable as threads.
            awaiting_join = [
                w for slot in open_slots for w in slot.awaiting_threads
            ]
            feeder_closed = False
            worker_slots: list[LabwareSlot] = []
            for slot in open_slots:
                # Scope liveness to the slot's own group/submission: a sibling
                # submission's feeder must not hold an isolated receiver open.
                group_scope, submission_scope = self._labware_registry.slot_scope(slot.slot_key)
                if not template.transitive_feeders_for(slot.labware_template_name):
                    worker_slots.append(slot)
                    continue
                if not self._live_feeders_of(slot):
                    self._log_close(slot, "FEEDER-dead", group_scope,
                                    submission_scope, awaiting_join)
                    slot.close()
                    feeder_closed = True
            if feeder_closed:
                continue
            # Decide exclusion-LIFTING slots first: only closing a slot that
            # holds a waiting receiver can turn that receiver into a worker.
            lift_first: list[LabwareSlot] = []
            rest: list[LabwareSlot] = []
            for slot in worker_slots:
                (lift_first if slot.awaiting_threads else rest).append(slot)
            worker_closed = False
            for slot in lift_first + rest:
                group_scope, submission_scope = self._labware_registry.slot_scope(slot.slot_key)
                worker_live = any(
                    not t.has_finished_its_work()
                    and not any(t is p for p in awaiting_join)
                    and self._thread_in_scope(t, group_scope, submission_scope)
                    for t in self.threads
                )
                if worker_live:
                    continue
                self._log_close(slot, "WORKER-QUIESCED", group_scope,
                                submission_scope, awaiting_join)
                slot.close()
                # First close only: later decisions must see the rebuilt
                # exclusion set (this receiver now counts as a worker).
                worker_closed = True
                break
            if not worker_closed:
                return

    def _log_close(
        self,
        slot: LabwareSlot,
        branch: str,
        group_scope: str | None,
        submission_scope: str | None,
        awaiting_join: list[IRegisteredThread],
    ) -> None:
        """One INFO line per close decision: the branch, the slot, and the
        in-scope thread snapshot the decision was taken on. Closure decisions
        are otherwise invisible at default log levels, which hid the
        premature-close defect class for months. ("awaiting-join" here is the
        thread's wait state, NOT the labware PARKED state / orca.park().)"""
        states = ", ".join(
            (t.thread_instance.thread_template.name
             if t.thread_instance.thread_template is not None else "<untemplated>")
            + "="
            + ("terminal" if t.has_completed()
               else "awaiting-collection" if t.has_finished_its_work()
               else "awaiting-join" if any(t is p for p in awaiting_join)
               else "executing")
            for t in self.threads
            if self._thread_in_scope(t, group_scope, submission_scope)
        )
        orca_logger.info(
            f"Slot close [{branch}] {slot.slot_key}: in-scope: {states or 'none'}"
        )

    @staticmethod
    def _thread_in_scope(
        thread: ExecutingLabwareThread,
        group_scope: str | None,
        submission_scope: str | None,
    ) -> bool:
        """True if the thread shares the slot's group/submission scope.

        A None scope is a wildcard (shared slot) matching any thread; a
        concrete scope matches only threads of that group/submission.
        """
        instance = thread.thread_instance
        if group_scope is not None and instance.group_id != group_scope:
            return False
        if submission_scope is not None and instance.submission_id != submission_scope:
            return False
        return True

    def _maybe_fire_group_completed(self, thread: ExecutingLabwareThread) -> None:
        """Fire GROUP.{id}.COMPLETED when all members of the group are terminal."""
        instance = thread.thread_instance
        group_id = instance.group_id
        submission_id = instance.submission_id
        if group_id is None or submission_id is None:
            return
        key = (submission_id, group_id)
        if key in self._group_completed_emitted:
            return
        any_live = any(
            t.thread_instance.group_id == group_id
            and t.thread_instance.submission_id == submission_id
            and not t.has_completed()
            for t in self.threads
        )
        if any_live:
            return
        self._group_completed_emitted.add(key)
        ctx = GroupLifecycleContext(
            execution_id=self._workflow.id,
            workflow_name=self._workflow.name,
            submission_id=submission_id,
            group_id=group_id,
        )
        self._event_bus.emit(f"GROUP.{group_id}.COMPLETED", ctx)

    def _live_feeders_of(self, slot: LabwareSlot) -> List[ExecutingLabwareThread]:
        """The threads that can still feed this slot's receiver, within the slot's own group and submission."""
        assert self._labware_registry is not None and self._workflow.template is not None
        group_scope, submission_scope = self._labware_registry.slot_scope(slot.slot_key)
        feeder_set = self._workflow.template.transitive_feeders_for(slot.labware_template_name)
        return [
            t for t in self.threads
            if t.thread_instance.thread_template is not None
            and t.thread_instance.thread_template.name in feeder_set
            and not t.has_finished_its_work()
            and self._thread_in_scope(t, group_scope, submission_scope)
        ]

    def _who_can_bring_work_to(self, slot: LabwareSlot) -> List[ExecutingLabwareThread]:
        """The declared feeders, or for a slot with none every live thread in scope that is not parked at a join."""
        assert self._labware_registry is not None and self._workflow.template is not None
        if self._workflow.template.transitive_feeders_for(slot.labware_template_name):
            return self._live_feeders_of(slot)
        group_scope, submission_scope = self._labware_registry.slot_scope(slot.slot_key)
        parked = [waiter for each in self._labware_registry.all_slots().values() for waiter in each.awaiting_threads]
        return [
            t for t in self.threads
            if not t.has_finished_its_work()
            and not any(t is waiter for waiter in parked)
            and self._thread_in_scope(t, group_scope, submission_scope)
        ]

    def plates_in_the_way(
        self,
        device_position_id: str,
        other_inputs: list[tuple[str, str | None]],
        context: GroupExecutionContext | None,
        method: ExecutingMethod,
        owner_labware_id: str,
        owner_is_on_a_device: bool,
    ) -> list[LabwareInstance]:
        """The plates that keep an action's other inputs from gathering at this device.

        A plate of another template standing on the site an input is declared for, while its
        thread still has work. And an input's receiver while another method has it. The owner
        would hold the device and wait for either, so it is not let in yet. A busy receiver holds
        back only an owner standing off every device, such as on a pad or a hotel shelf: one on a
        device's site would keep that device from whoever the receiver is busy with.
        """
        sites = {site.position_id: site for site in self._system_map.sites_of(device_position_id)}
        still_working = {
            thread.thread_instance.labware.id for thread in self.threads if not thread.has_finished_its_work()
        } - {owner_labware_id}
        in_the_way: list[LabwareInstance] = []
        for labware_name, declared_site in other_inputs:
            site = sites.get(f"{device_position_id}/{declared_site}")
            occupant = site.labware if site is not None else None
            if occupant is not None and occupant.template_name != labware_name and occupant.id in still_working:
                in_the_way.append(occupant)
            if not owner_is_on_a_device:
                busy = self._receiver_in_another_method(labware_name, context, method)
                if busy is not None:
                    in_the_way.append(busy)
        return in_the_way

    def _receiver_in_another_method(
        self, labware_name: str, context: GroupExecutionContext | None, method: ExecutingMethod,
    ) -> LabwareInstance | None:
        """The receiver plate this method would join, while a different method has it."""
        if self._workflow.template is None or self._labware_registry is None:
            return None
        template = self._workflow.template.get_auto_spawn_template(labware_name)
        if template is None:
            return None
        slot = self._labware_registry.get_slot(
            self._labware_registry.slot_key_for(template, context, method.partner_barcodes.get(labware_name))
        )
        if slot is None or not slot.has_active_thread() or not slot.has_room():
            return None
        active = slot.active_thread
        assert active is not None
        if active.has_finished_its_work():
            return None
        receiver = next((t for t in self.threads if t.thread_instance is active.thread_instance), None)
        if receiver is None or receiver.assigned_method is None or receiver.assigned_method is method:
            return None
        return active.thread_instance.labware

    def peer_waits(self) -> Dict[str, List[set[str]]]:
        """Each thread waiting for another thread to act, with the threads that can end the wait.

        A plate parked at a join moves when any one thread brings it work, so each such thread
        is its own candidate. A plate following a shared action moves when the owner finishes.
        """
        waits: Dict[str, List[set[str]]] = {}
        if self._labware_registry is not None and self._workflow.template is not None:
            for slot in self._labware_registry.all_slots().values():
                if slot.is_closed or slot.orphaned:
                    continue
                feeders = [feeder.id for feeder in self._who_can_bring_work_to(slot)]
                for waiter in slot.awaiting_threads:
                    waiter_id = waiter.thread_instance.id
                    waits[waiter_id] = [{feeder} for feeder in feeders if feeder != waiter_id]
        for thread in self.threads:
            if thread.following_peer_action:
                waits[thread.id] = [{
                    owner.id for owner in self.threads
                    if owner.assigned_method is thread.assigned_method and not owner.following_peer_action
                }]
        return waits

    def stuck_with_no_yield(
        self, peer_waits: Dict[str, List[set[str]]], waiting: set[str],
    ) -> Dict[str, set[str]]:
        return self._thread_reservation_coordinator.stuck_with_no_yield(peer_waits, waiting)

    @property
    def threads(self) -> List[ExecutingLabwareThread]:
        """All threads in this workflow (entry + spawned)."""
        return list(self._entry_threads) + list(self._spawned_threads)

    @property
    def spawned_threads(self) -> List[ExecutingLabwareThread]:
        return list(self._spawned_threads)

    @property
    def event_channel_registry(self) -> EventChannelRegistry:
        """Per-execution event channel registry (manual-step tracking, ctx.emit/wait_for)."""
        return self._event_channel_registry

    def set_event_channel_registry(self, registry: EventChannelRegistry) -> None:
        """Adopt an externally-built registry and re-propagate it to entry threads.

        The standalone executor pre-builds a method context (and its registry)
        before this workflow exists; adopting the same instance keeps the
        method's generator-body emit on the channels threads read.
        """
        self._event_channel_registry = registry
        for executing_thread in self._entry_threads:
            executing_thread.set_event_channel_registry(registry)

    def get_active_reservations(self) -> list[tuple[str, str, str | None]]:
        """Returns list of (position_id, reservation_id, thread_id) for active reservations.

        ``thread_id`` is None for reservations not owned by any executing
        thread (system-held / manual holds).
        """
        return self._thread_reservation_coordinator.get_active_reservations()

    def get_reservation_at(self, position_id: str) -> LocationReservation | None:
        """The reservation holding ``position_id``, or None."""
        return self._thread_reservation_coordinator.get_reservation_at(position_id)

    def cancel_reservation_by_id(self, reservation_id: str) -> tuple[str, str | None]:
        """Cancel an active reservation by id. Delegates to the coordinator,
        which does not know about executions -- callers must verify ownership
        (see `SystemRuntime.cancel_reservation`). Returns (position_id,
        thread_id) of the cancelled reservation; thread_id is None for
        reservations with no owning thread.
        """
        return self._thread_reservation_coordinator.cancel_reservation_by_id(reservation_id)

    def set_placed_labware_source(self, take: TakePlacedLabware, give_back: GivePlacedLabwareBack) -> None:
        """Where a spawned thread finds labware an operator placed at its start before the thread existed."""
        self._take_placed_labware = take
        self._give_placed_labware_back = give_back

    def _placed_at_the_start(self, template: ThreadTemplate) -> ResolvedAcquisition | None:
        if self._take_placed_labware is None or template.start_dispense or template.start_reuse_existing:
            return None
        if len(template.start_locations) == 1 and not template.ends_back_to_start:
            placed = self._take_placed_labware(template.start_location, template.labware_template.name)
            return ResolvedAcquisition(labware_instance=placed) if placed is not None else None
        if self._system is None:
            return None
        for spot in template.start_locations:
            if self._system.start_spots.held_by([spot], bringing=spot.labware):
                continue
            placed = self._take_placed_labware(spot, template.labware_template.name)
            if placed is None:
                continue
            claim = self._system.start_spots.take(
                [spot], thread_name=template.name, held_by=f"a new {template.name} thread",
                owner=self._workflow.id, bringing=placed,
            )
            return ResolvedAcquisition(labware_instance=placed, start_location=spot, start_claim=claim)
        return None

    def set_incident_declarer(self, declarer: IThreadIncidentDeclarer) -> None:
        """Wire the runtime back-ref so quarantine can record ORPHANED_BACKLOG."""
        self._incident_declarer = declarer

    def has_orphaned_slots(self) -> bool:
        if self._labware_registry is None:
            return False
        return any(s.orphaned for s in self._labware_registry.all_slots().values())

    def orphaned_labware_template_names(self) -> set[str]:
        if self._labware_registry is None:
            return set()
        return {
            s.labware_template_name
            for s in self._labware_registry.all_slots().values()
            if s.orphaned
        }

    def start_thread(
        self,
        executing_thread: ExecutingLabwareThread,
        *,
        honor_pause_hold: bool = True,
    ) -> None:
        """Start a spawned thread (must already be tracked via add_thread).

        Attaches a done-callback that surfaces the fire-and-forget task's
        exception (else a crash inside ``start()`` dies on the task object and
        the thread sits in ``CREATED`` forever).

        ``honor_pause_hold`` (default True) makes the thread start paused while
        a pause is in force. An operator's spawn passes False: injecting a
        thread into a paused run is exactly what that call is for.
        """
        if honor_pause_hold:
            self._hold_if_held(executing_thread)
        task = asyncio.get_running_loop().create_task(executing_thread.start())
        self._thread_tasks[executing_thread.id] = task
        task.add_done_callback(
            lambda t: self._on_spawned_thread_done(t, executing_thread)
        )

    def hold_new_threads(self, reason: str = "manual") -> None:
        """Start every thread from now on paused: a pause is in force."""
        self._new_threads_held = True
        self._new_threads_hold_reason = reason

    def release_new_threads(self) -> None:
        """Let threads start running again: the pause was lifted."""
        self._new_threads_held = False
        self._new_threads_hold_reason = "manual"

    def _hold_if_held(self, executing_thread: ExecutingLabwareThread) -> None:
        if self._new_threads_held:
            executing_thread.hold_at_start(reason=self._new_threads_hold_reason)

    def _on_spawned_thread_done(
        self, task: asyncio.Task, thread: ExecutingLabwareThread,
    ) -> None:
        """Done-callback paired with :meth:`start_thread`.

        A crash reaching here ended the thread: an error under the author's
        failure_policy=ABORT. Any other crash pauses the
        thread at UNHANDLED_ERROR and never reaches here. Nothing will move this
        thread's labware again. The rest of the run is not torn down over it:
        threads that do not depend on this one have work to finish, and the
        rollup reports the run FAILED once they do. What the operator gets
        instead is an incident naming the labware and where it stopped, which is
        what clearing the deck by hand needs. Cancellation is a normal terminal
        state.
        """
        if task.cancelled():
            return
        exc = task.exception()
        if exc is None:
            return
        orca_logger.exception(
            "Spawned thread task raised: %r - task=%s", exc, task,
        )
        self._declare_thread_death(thread, exc)

    def _declare_thread_death(
        self, thread: ExecutingLabwareThread, exc: BaseException,
    ) -> None:
        """Record where a crashed thread left its labware. Silent skip without a
        declarer (fixtures that build workflows directly), and never propagates:
        a recording failure must not become a second crash on the callback."""
        if self._incident_declarer is None:
            return
        labware = thread.thread_instance.labware
        location = thread.current_location
        try:
            self._incident_declarer.declare_thread_death(
                self._context.execution_id,
                thread.id,
                ThreadDiedContext(
                    thread_name=thread.name,
                    labware_name=labware.name,
                    labware_id=labware.id,
                    last_position_id=(
                        location.position_id if location is not None else None
                    ),
                    error_type=error_type_of(exc),
                    error_message=str(exc),
                ),
            )
        except Exception:
            orca_logger.exception(
                "declare_thread_death failed for thread %s", thread.name,
            )

    async def add_and_start_thread(
        self,
        template: ThreadTemplate,
        labware_instance: LabwareInstance | None = None,
        *,
        run_mode: WorkflowRunMode,
    ) -> ExecutingLabwareThread:
        """Compose thread creation, registration, and start into one call.

        Operator-facing entry point for injecting a thread into a running
        workflow. Mirrors the auto-spawn path but without a shared method or
        group/submission tagging, so the thread never joins another thread's
        action and does not recover AUTO_SPAWN_FAILED.

        `labware_instance`: when supplied, the factory attaches this existing
        labware (BarcodeAcquisition semantics). When None, the factory mints a
        fresh instance from the template's pool.
        """
        if self._create_thread_fn is None:
            raise RuntimeError(
                "Cannot spawn thread: ExecutingWorkflow has no create_thread_fn "
                "(factory not wired). This is a construction bug, not an "
                "operator error."
            )
        resolved: ResolvedAcquisition | None = None
        if labware_instance is not None:
            resolved = ResolvedAcquisition(labware_instance=labware_instance)
        thread_instance = await self._create_thread_fn(
            template, None, resolved, run_mode,
        )
        executing_thread = self.add_thread(thread_instance)
        self.start_thread(executing_thread, honor_pause_hold=False)
        return executing_thread

    async def wait_all_threads(self) -> None:
        """Wait for every thread to finish, including ones they spawn in turn.

        A submission already inside its injection window still counts as work
        this run owns: its threads are built across an await and are not in the
        list yet. Concluding without them would finish the run and then let them
        run outside it, where nothing they do reaches the event bus.
        """
        seen: set[str] = set()
        while True:
            new = [t for t in self._spawned_threads if t.id not in seen]
            if not new:
                if self._pending_injections > 0:
                    await self._injections_settled.wait()
                    continue
                # No await between this and the latch: a submission cannot open
                # an injection window on a run that has decided it is done.
                self._accepting_injections = False
                break
            seen.update(t.id for t in new)
            await asyncio.gather(*[t.completed.wait() for t in new])

    @property
    def is_accepting_injections(self) -> bool:
        """Whether a joining submission still has a run to join.

        Read before the submit path first awaits, so it cannot rely on
        `wait_all_threads` having woken up to notice: a run whose threads have
        all reached terminal is over whether or not the coroutine has run again
        yet. A submission already inside its injection window holds the run open
        for the threads it is about to add.
        """
        if not self._accepting_injections:
            return False
        if self._pending_injections > 0:
            return True
        threads = self.threads
        return not threads or any(not t.has_completed() for t in threads)

    async def stop_all_thread_tasks(self) -> None:
        """Hard-cancel every thread task this workflow scheduled and drain them.

        Abortive: ``stop_execution`` calls this so spawned co-threads are
        cancelled, not just the execution task. ``execution.task.cancel()``
        only reaches entry threads (they sit in the gather); dynamically
        spawned co-threads are detached and would otherwise survive, leak
        reservations, and re-drive stuck shared actions.

        Uses the same dynamic seen-loop as ``wait_all_threads`` because
        auto-spawn / JOIN_EXISTING batching can create threads mid-run and
        even during this drain: a one-shot snapshot would miss late spawns.
        Each cancelled thread's ``start()`` finally releases its reservations.
        """
        self._tearing_down = True
        coordinator = self._thread_reservation_coordinator
        seen: set[str] = set()
        while True:
            pending = [
                (tid, task) for tid, task in self._thread_tasks.items()
                if tid not in seen and not task.done()
            ]
            if not pending:
                break
            seen.update(tid for tid, _ in pending)
            # Mark dead before cancelling: the system-wide tick loop keeps running
            # and must not grant a request for a thread we are about to kill.
            coordinator.mark_threads_dead({tid for tid, _ in pending})
            for _, task in pending:
                task.cancel()
            await asyncio.gather(
                *(task for _, task in pending), return_exceptions=True,
            )
        # Free reservations a cancelled thread never bound (e.g. parked awaiting
        # the grant), and drop its stale deadlock carry.
        thread_ids = {t.id for t in self.threads}
        coordinator.release_reservations_for_threads(thread_ids)
        coordinator.forget_threads(thread_ids)

    def stop_tick_loop(self) -> None:
        """Stop the tick loop task started by this workflow."""
        try:
            if self._tick_loop_task is not None and not self._tick_loop_task.done():
                self._tick_loop_task.cancel()
        except RuntimeError:
            pass  # Event loop already closed during shutdown
        self._thread_reservation_coordinator.stop_tick_loop()

    async def await_tick_loop_stopped(self) -> None:
        """Wait for the cancelled tick loop to finish unwinding.

        ``stop_tick_loop`` asks it to stop; without this the loop ends only
        because something later in shutdown happens to give it a turn.
        """
        if self._tick_loop_task is None:
            return
        await asyncio.gather(self._tick_loop_task, return_exceptions=True)

    def cleanup_parked_threads(self) -> None:
        """Stop all parked threads so they can finalize, and warn on any
        undelivered items stranded in slot.pending or slot.queue.

        Undelivered items indicate under-fill: contributors were expected
        but never arrived, or a receiver exited early leaving queued items.
        """
        self._tearing_down = True
        if self._labware_registry is None:
            return
        for registered in self._labware_registry.all_parked():
            if registered.thread is not None:
                registered.thread.stop()
        for slot_key, slot in self._labware_registry.all_slots().items():
            abandoned = len(slot.pending) + slot.queue.qsize()
            if abandoned <= 0:
                continue
            orca_logger.warning(
                "Workflow shutdown: dropping %d undelivered method(s) for slot '%s' "
                "(pending=%d, queue=%d). Indicates under-fill.",
                abandoned, slot_key, len(slot.pending), slot.queue.qsize(),
            )
            context = WorkflowExecutionContext(
                execution_id=self._workflow.id, workflow_name=self._workflow.name,
            )
            self._event_bus.emit(f"SLOT.{slot_key}.ABANDONED", context)

    def pause(self) -> None:
        raise NotImplementedError

    def resume(self) -> None:
        raise NotImplementedError

    def stop(self) -> None:
        raise NotImplementedError
    

class ExecutingWorkflowFactory:
    def __init__(self,
                system_thread_manager: ThreadManager,
                thread_reservation_coordinator: IThreadReservationCoordinator,
                event_bus: IEventBus,
                move_handler: MoveHandler,
                status_manager: StatusManager,
                system_map: SystemMap,
                create_thread_fn: CreateThreadFn | None = None,
                labware_service: ILabwareService | None = None,
                system: _LabwareAdder | None = None,
                ) -> None:
        self._thread_reservation_coordinator = thread_reservation_coordinator
        self._system_thread_manager = system_thread_manager
        self._event_bus = event_bus
        self._move_handler = move_handler
        self._status_manager = status_manager
        self._system_map = system_map
        self._create_thread_fn = create_thread_fn
        self._labware_service = labware_service
        self._system = system

    def set_runtime_refs(
        self, labware_service: ILabwareService, system: _LabwareAdder,
    ) -> None:
        """The System sets these once it exists, since it is built after this factory. Reuse-bind threads need
        both to register fresh labware in system.labwares and the labware service."""
        self._labware_service = labware_service
        self._system = system

    def create_instance(self, workflow: WorkflowInstance) -> ExecutingWorkflow:
        return ExecutingWorkflow(workflow,
                                self._thread_reservation_coordinator,
                                self._system_thread_manager,
                                self._event_bus,
                                self._move_handler,
                                self._status_manager,
                                self._system_map,
                                create_thread_fn=self._create_thread_fn,
                                labware_registry=GroupAwareLabwareRegistry(),
                                labware_service=self._labware_service,
                                system=self._system)
    
class IExecutingWorkflowRegistry(ABC):

    @abstractmethod
    def get_executing_workflow(self, execution_id: str) -> ExecutingWorkflow:
        raise NotImplementedError

    def set_runtime_refs(
        self, labware_service: ILabwareService, system: _LabwareAdder,
    ) -> None:
        """The System's labware service and the System itself, for reuse-bind threads. A registry with no
        reuse-bind keeps this no-op."""
        return None


class ExecutingWorkflowRegistry(IExecutingWorkflowRegistry):
    def __init__(self, workflow_registry: WorkflowRegistry,  factory: ExecutingWorkflowFactory) -> None:
        self._workflow_registry = workflow_registry
        self._factory = factory
        self._executing_registry: Dict[str, ExecutingWorkflow] = {}

    def set_runtime_refs(
        self, labware_service: ILabwareService, system: _LabwareAdder,
    ) -> None:
        self._factory.set_runtime_refs(labware_service, system)

    def get_executing_workflow(self, execution_id: str) -> ExecutingWorkflow:
        if execution_id in self._executing_registry.keys():
            return self._executing_registry[execution_id]
        else:
            workflow_instance = self._workflow_registry.get_workflow(execution_id)
            executing_workflow = self._factory.create_instance(workflow_instance)
            # execution_id and workflow_instance.id are the same UUID by
            # construction (see WorkflowInstance.__init__); assert it so any
            # future divergence surfaces loudly instead of silently creating
            # duplicate keys in this registry.
            assert executing_workflow.id == execution_id, (
                f"executing_workflow.id ({executing_workflow.id}) must match "
                f"execution_id ({execution_id})"
            )
            self._executing_registry[execution_id] = executing_workflow
            executing_workflow.status = WorkflowStatus.CREATED
            return executing_workflow
