"""The checks that decide whether a submission may start; they read runtime state and never change it."""

from collections.abc import Callable, Collection, Mapping, Sequence, Set as AbstractSet

from orca.devices.devices import LiquidHandler
from orca.modes.run_modes import WorkflowRunMode
from orca.modes.sim_pacing import validate_sim_speedup
from orca.resource_models.labware import LabwareInstance, TipRackInstance
from orca.resource_models.labware_service_interface import ILabwareService
from orca.resource_models.location import Location
from orca.resource_models.sharing import GroupSharing, SubmissionBatching
from orca.resource_models.store_interfaces import IDeploymentProfileStore
from orca.runtime.errors import (
    SubmissionRequestRefusedError,
    DeckLayoutRequiredError,
    DeploymentProfileNotFoundError,
    OccupiedSlot,
    SimSpeedupNotApplicableError,
    StartLocationsOccupiedError,
)
from orca.runtime.execution import Execution, ExecutionPhase
from orca.runtime.status_models import ExecutionDetail, ThreadSnapshot
from orca.system.system_interface import ISystem
from orca.variables.deployment_profile import DeploymentProfile
from orca.variables.errors import OptionValue, SubmissionInputsRefusedError
from orca.variables.submission_inputs import SubmittedInputs, refusals_for
from orca.workflow_models.acquisition import MemberFacts, no_stated_tips, refusal_for
from orca.workflow_models.labware_group import (
    ADOPTED_GROUP_ID,
    AcquisitionValidationError,
    BarcodeAcquisition,
    LabwareGroup,
    LabwareGroupMember,
    LocationAcquisition,
)
from orca.workflow_models.status_enums import LabwareThreadStatus
from orca.workflow_models.submission import BatchMode, ResolvedAcquisition
from orca.workflow_models.thread_template import (
    DeckSiteEndRequiresLeaveInPlaceError,
    ThreadTemplate,
    thread_named,
    threads_a_group_names,
)
from orca.workflow_models.workflow_templates import WorkflowTemplate


UNPACED_REASON: dict[WorkflowRunMode, str] = {
    WorkflowRunMode.LIVE: "a LIVE run is paced by its hardware",
    WorkflowRunMode.CHECK_RUN: "a check run is never paced",
}


def check_sim_speedup_applies(mode: WorkflowRunMode, sim_speedup: float | None) -> None:
    """A speed-up is a number in SIM_SPEEDUP_RANGE, and only a sim run can carry one."""
    if sim_speedup is None:
        return
    validate_sim_speedup(sim_speedup)
    if mode is not WorkflowRunMode.SIM:
        raise SimSpeedupNotApplicableError(UNPACED_REASON[mode])


def refuse_a_second_profile(existing: Execution, deployment_profile: str | None) -> None:
    """An execution loads one profile, when it starts."""
    started_with = existing.submissions[0].deployment_profile if existing.submissions else None
    if deployment_profile is not None and deployment_profile != started_with:
        raise SubmissionRequestRefusedError(
            f"execution {existing.id} started with deployment profile {started_with!r}, so a "
            f"JOIN_EXISTING submission cannot load {deployment_profile!r}. Submit STANDALONE "
            "to start a new execution.",
        )


def _moves_off(
    workflow: WorkflowTemplate,
    claims: Sequence[tuple[tuple[str, str], ResolvedAcquisition]],
    labware_id: str,
    start: Location,
    past_their_starts: frozenset[str],
) -> bool:
    """Whether named labware standing on `start` will be carried off it.

    A thread that has not reached its start yet first carries its plate there, so that start must clear in turn.
    A chain that comes back to a start it already passed never clears: each plate waits for the next. A plate in
    `past_their_starts` belongs to a thread already working, which carries it on to its next step.
    """
    destinations: dict[str, tuple[ThreadTemplate, Location]] = {}
    for (_, thread_name), claim in claims:
        template = _entry_thread_named(workflow, thread_name)
        if claim.labware_instance is not None and template is not None:
            destinations[claim.labware_instance.id] = (template, claim.start_location or template.start_location)
    passed: set[str] = set()
    here = start
    while True:
        entry = destinations.get(labware_id)
        if entry is None:
            return False
        template, own_start = entry
        if template.end_leave_in_place and any(end.position_id == here.position_id for end in template.end_locations_from(own_start)):
            return False
        if labware_id in past_their_starts or own_start.position_id == here.position_id or own_start.is_plate_source:
            return True
        passed.add(here.position_id)
        if own_start.position_id in passed:
            return False
        occupant = own_start.labware
        if occupant is None:
            return True
        labware_id, here = occupant.id, own_start



def occupied_slot(loc: Location) -> OccupiedSlot | None:
    """The slot record for a start location that is already holding labware.

    Plate sources hold many plates by design, so a non-empty output slot means
    "next plate ready", not "stage blocked", and refusing on it would reject a
    legitimate resubmit against the same source.
    """
    if loc.is_plate_source:
        return None
    labware = loc.labware
    if labware is None:
        return None
    return OccupiedSlot(
        position_id=loc.position_id,
        existing_labware_id=labware.id,
        existing_labware_name=labware.name,
        existing_template_name=labware.template_name,
    )


def _entry_thread_named(workflow: WorkflowTemplate, name: str) -> ThreadTemplate | None:
    return thread_named(workflow.entry_thread_templates, name)


def validate_group_coverage(
    workflow: WorkflowTemplate,
    groups: Sequence[LabwareGroup],
) -> None:
    """Enforce the group coverage rules at submit.

    Rules (at submit time, before accepting):
    - Group missing a member for a PER_GROUP + required=True entry thread
      template => reject.
    - Submission missing a member for a SHARED_ACROSS_GROUPS + required=True
      entry thread template => reject.
    - Member references a thread_template_name not registered in the
      workflow (neither as entry thread nor as an auto-spawn template)
      => reject.
    - Auto-spawn-only templates with no member => accept (spawned reactively).
    - ``required=False`` entry threads may be omitted.

    Does nothing when ``groups`` is empty: groupless submits are the
    legacy one-shot path and don't require coverage validation.
    """
    if not groups:
        return

    valid_names: set[str] = set()
    for t in [*workflow.entry_thread_templates, *workflow.auto_spawn_registry.values()]:
        valid_names.update(t.names)

    for group in groups:
        for member in group.members:
            if member.thread_template_name not in valid_names:
                raise AcquisitionValidationError(
                    f"Group '{group.id}' member references unknown "
                    f"thread_template_name '{member.thread_template_name}'. "
                    f"Known: {sorted(valid_names)}"
                )

    named_by = {group.id: threads_a_group_names(group, workflow.thread_templates) for group in groups}
    for template in workflow.entry_thread_templates:
        if not template.required:
            continue
        sharing = template.labware_template.group_sharing
        if sharing is GroupSharing.PER_GROUP:
            for group in groups:
                if template.name not in named_by[group.id]:
                    raise AcquisitionValidationError(
                        f"Group '{group.id}' is missing a member for required "
                        f"PER_GROUP thread template '{template.name}'."
                    )
        else:
            any_member = any(template.name in named for named in named_by.values())
            if not any_member:
                raise AcquisitionValidationError(
                    f"Submission is missing a member for required "
                    f"SHARED_ACROSS_GROUPS thread template '{template.name}'."
                )


def refuse_naming_a_partner_every_group_shares(
    workflow: WorkflowTemplate, groups: Sequence[LabwareGroup],
) -> None:
    """One group cannot choose the labware of a partner thread that other groups or submissions also use."""
    entry_templates = workflow.entry_thread_templates
    partners = [t for t in workflow.thread_templates if not any(t is entry for entry in entry_templates)]
    for group in groups:
        for member in group.members:
            if not isinstance(member.acquisition, BarcodeAcquisition):
                continue
            partner = thread_named(partners, member.thread_template_name)
            if partner is None:
                continue
            labware_template = partner.labware_template
            if (
                partner.start_reuse_existing
                or labware_template.group_sharing is GroupSharing.SHARED_ACROSS_GROUPS
                or labware_template.submission_batching is SubmissionBatching.BATCHABLE
            ):
                raise AcquisitionValidationError(
                    f"Group '{group.id}' named barcode '{member.acquisition.barcode}' for "
                    f"'{member.thread_template_name}', and that thread's labware is shared by every "
                    f"group or submission, so one group cannot choose its labware. Leave it off the "
                    f"group, or name the partner from the workflow with set_partner_constraint."
                )


class SubmissionAdmission:
    """Decides whether a submission may start, from state the runtime owns and passes in to read."""

    def __init__(
        self,
        *,
        system: ISystem,
        labware_service: ILabwareService,
        profile_store: IDeploymentProfileStore,
        executions: Mapping[str, Execution],
        active_executions: Mapping[str, Execution],
        plates_taken_by_submissions: AbstractSet[str],
        execution_details: Callable[[], list[ExecutionDetail]],
        list_threads: Callable[[str], list[ThreadSnapshot]],
    ) -> None:
        self._system = system
        self._labware_service = labware_service
        self._profile_store = profile_store
        self._executions = executions
        self._active_executions = active_executions
        self._plates_taken_by_submissions = plates_taken_by_submissions
        self._execution_details = execution_details
        self._list_threads = list_threads

    async def profile_named(self, name: str | None) -> DeploymentProfile | None:
        if name is None:
            return None
        profile = await self._profile_store.get(name)
        if profile is None:
            raise DeploymentProfileNotFoundError(name)
        return profile

    def refuse_bad_inputs(
        self,
        workflow: WorkflowTemplate,
        variables: Mapping[str, OptionValue] | None,
        profile: DeploymentProfile | None,
        join_target: Execution | None,
        *,
        every_variable_is_read: bool,
    ) -> None:
        store = self._system.variable_store
        refusals = refusals_for(SubmittedInputs(
            workflow_name=workflow.name,
            inline=variables or {},
            profile=profile.variables if profile is not None else {},
            workflow_definitions=store.workflow_definitions(workflow.name),
            global_definitions=store.global_definitions(),
            computed=store.computed_names() | frozenset(profile.computed if profile is not None else ()),
            every_variable_is_read=every_variable_is_read,
            global_values=store.global_value_names(),
            set_on_joined_execution=(
                store.execution_value_names(join_target.id)
                if join_target is not None else frozenset()
            ),
        ))
        if refusals:
            raise SubmissionInputsRefusedError(refusals)

    def find_other_run_mode(
        self, mode: WorkflowRunMode,
    ) -> Execution | None:
        """A running execution under a run mode other than `mode`, or None."""
        for execution in self._executions.values():
            if execution.task.done() or not execution.submissions:
                continue
            if execution.submissions[0].run_mode is not mode:
                return execution
        return None

    def join_target(
        self, workflow: WorkflowTemplate, groups: Sequence[LabwareGroup],
        batch_mode: BatchMode,
    ) -> Execution | None:
        """The ACCEPTING execution a JOIN_EXISTING submission will inject into, or
        None. Sync, so it can be read before the submit path first awaits.

        The guard reads this pre-await while the injection target is re-read
        post-resolve; the two diverge only if a concurrent submit overwrites the
        active-executions index during a barcode-resolve yield.
        """
        if not groups or batch_mode is not BatchMode.JOIN_EXISTING:
            return None
        existing = self._active_executions.get(workflow.name)
        if existing is None or existing.task.done():
            return None
        if existing.phase is not ExecutionPhase.ACCEPTING:
            return None
        # A run that has not built its workflow yet still takes the join, as acceptance does.
        if existing.executing_workflow is not None and not existing.executing_workflow.is_accepting_injections:
            return None
        return existing

    async def resolve_acquisitions(
        self, workflow: WorkflowTemplate, groups: Sequence[LabwareGroup],
    ) -> dict[tuple[str, str], ResolvedAcquisition]:
        """Validate and resolve each group member's Acquisition at submit time.

        - BarcodeAcquisition: find the barcode in the labware service, then bind
          the system's live instance with that id; raise if either is missing.
        - LocationAcquisition: resolve the source_location string to a Location
          object via the system topology; raise if missing.
        - PoolAcquisition: no resolution needed (the pool is consulted at
          thread start).

        Returns a dict keyed by (group_id, thread_template_name) that the
        ThreadFactory reads synchronously during entry-thread construction.
        Members with PoolAcquisition are omitted from the dict; the factory
        treats missing keys as "pool-sourced".
        """
        resolved: dict[tuple[str, str], ResolvedAcquisition] = {}
        named_by: dict[str, str] = {}
        held_by = self._labware_in_use()
        for group in groups:
            for member in group.members:
                acquisition = member.acquisition
                key = (group.id, member.thread_template_name)
                if isinstance(acquisition, BarcodeAcquisition):
                    found = await self._labware_service.get_by_barcode(acquisition.barcode)
                    if found is None:
                        raise AcquisitionValidationError(
                            f"Group '{group.id}' member '{member.thread_template_name}' "
                            f"requested BarcodeAcquisition(barcode='{acquisition.barcode}') "
                            f"but no labware with that barcode is registered in the store."
                        )
                    # The store keeps identity only; the thread needs the instance the system holds.
                    live = next((lw for lw in self._system.labwares if lw.id == found.id), None)
                    if live is None:
                        raise AcquisitionValidationError(
                            f"Group '{group.id}' member '{member.thread_template_name}' "
                            f"requested BarcodeAcquisition(barcode='{acquisition.barcode}') "
                            f"but labware {found.id} holding it is not in the running system: "
                            f"it was discharged or cleared, and a barcode is never reused."
                        )
                    label = f"group '{group.id}' member '{member.thread_template_name}'"
                    template = _entry_thread_named(workflow, member.thread_template_name)
                    if template is not None:
                        facts = await self._member_facts(live, template, named_by.get(live.id), held_by.get(live.id))
                        refusal = refusal_for(facts)
                        if refusal is not None:
                            raise AcquisitionValidationError(
                                f"{label.capitalize()} names barcode '{acquisition.barcode}': {refusal}"
                            )
                    named_by[live.id] = label
                    resolved[key] = ResolvedAcquisition(labware_instance=live)
                elif isinstance(acquisition, LocationAcquisition):
                    try:
                        loc = self._system.get_location(acquisition.source_location)
                    except KeyError as e:
                        raise AcquisitionValidationError(
                            f"Group '{group.id}' member '{member.thread_template_name}' "
                            f"requested LocationAcquisition(source_location="
                            f"'{acquisition.source_location}') but that location is not "
                            f"in the system topology."
                        ) from e
                    template = _entry_thread_named(workflow, member.thread_template_name)
                    listed = template.start_position_ids if template is not None else []
                    if len(listed) > 1 and loc.position_id not in listed:
                        raise AcquisitionValidationError(
                            f"Group '{group.id}' starts '{member.thread_template_name}' on "
                            f"'{loc.position_id}', which is not one of its listed starts: {', '.join(listed)}. "
                            f"Name one of those, or add the spot to the thread's start list."
                        )
                    if template is not None and template.ends_back_to_start:
                        try:
                            template.refuse_an_end_it_cannot_have(loc)
                        except (ValueError, DeckSiteEndRequiresLeaveInPlaceError) as e:
                            raise AcquisitionValidationError(
                                f"Group '{group.id}' starts '{member.thread_template_name}' on "
                                f"'{loc.position_id}', and the thread ends BACK_TO_START: {e}"
                            ) from e
                    resolved[key] = ResolvedAcquisition(start_location=loc)
                # PoolAcquisition: no entry in resolved dict
        return resolved

    def _labware_in_use(self, only: Execution | None = None) -> dict[str, str]:
        """Labware a running execution holds, by id, with who holds it. A submission's claim counts
        from acceptance: its threads are built later, in the execution's own task."""
        in_use: dict[str, str] = {}
        for detail in self._execution_details():
            if only is not None and detail.id != only.id:
                continue
            finished = {
                t.labware_id for t in detail.threads
                if LabwareThreadStatus(t.status).is_terminal()
            }
            for thread in detail.threads:
                if thread.labware_id is not None and thread.labware_id not in finished:
                    in_use[thread.labware_id] = f"thread {thread.name}"
            for submission in self._executions[detail.id].submissions:
                for resolved in submission.resolved_acquisitions.values():
                    claimed = resolved.labware_instance
                    if claimed is not None and claimed.id not in finished:
                        in_use.setdefault(claimed.id, f"execution {detail.id}")
        return in_use

    async def _tip_layout_is_unknown(self, labware: LabwareInstance) -> bool:
        return (
            isinstance(labware, TipRackInstance)
            and not (await self._system.labware_contents.of(labware.ref)).is_known
        )

    async def refuse_resident_racks_with_no_stated_tips(
        self, workflow: WorkflowTemplate, join_target: Execution | None,
    ) -> None:
        # Exempt: racks the joined run's unfinished threads or accepted submissions hold. A rack it is still binding
        # has no thread yet and is not exempt; the bind writes its tips before the rack shows on its site.
        in_use = self._labware_in_use(only=join_target) if join_target is not None else {}
        for template in workflow.auto_spawn_registry.values():
            if not template.start_reuse_existing:
                continue
            for start in template.start_locations:
                resident = start.labware or await self._labware_service.get_by_position(start.position_id)
                if resident is not None and resident.id not in in_use and await self._tip_layout_is_unknown(resident):
                    raise AcquisitionValidationError(no_stated_tips(resident.name))

    async def _member_facts(
        self, labware: LabwareInstance, template: ThreadTemplate, also_named_by: str | None, held_by: str | None,
    ) -> MemberFacts:
        here = self._system.labware_location_service.present_location(labware)
        jaws = self._system.system_map.find_gripper_location(here.position_id) if here is not None else None
        tip_layout_unknown = await self._tip_layout_is_unknown(labware)
        return MemberFacts(
            labware_name=labware.name,
            labware_type=labware.labware_type,
            wanted_type=template.labware_template.labware_type,
            thread_template=template.name,
            also_named_by=also_named_by,
            held_by=held_by,
            in_jaws_of=jaws.name if jaws is not None else None,
            tip_layout_unknown=tip_layout_unknown,
            start_dispenses=template.start_dispense,
            start=" or ".join(spot.name for spot in template.start_locations),
        )
    def adopt_unused_plates_on_start_locations(
        self,
        workflow: WorkflowTemplate,
        groups: Sequence[LabwareGroup],
        resolved: dict[tuple[str, str], ResolvedAcquisition],
    ) -> tuple[Sequence[LabwareGroup], set[str]]:
        """Bind an entry thread to the plate an operator put on its start location, in place of making a new one.

        Only a plate of the thread's own template that no run has used, and that neither this submission nor a running
        execution names; anything else stays occupied and refused.
        Returns the groups to run with (a submission with none gets one, because a binding is carried by a group
        member) and the plates bound, which the caller marks used once the submission is accepted.
        """
        names = sorted(t.name for t in workflow.entry_thread_templates)
        members = [(g.id, m.thread_template_name) for g in groups for m in g.members] or [
            (ADOPTED_GROUP_ID, name) for name in names
        ]
        named = {r.labware_instance.id for r in resolved.values() if r.labware_instance is not None}
        claimed: set[str] = set()
        for group_id, name in members:
            template = _entry_thread_named(workflow, name)
            if template is None or template.start_reuse_existing or (group_id, name) in resolved:
                continue
            for location in template.start_locations:
                plate = self.an_unused_plate_at(location, template.labware_template.name, named | claimed)
                if plate is None:
                    continue
                resolved[(group_id, name)] = ResolvedAcquisition(labware_instance=plate, start_location=location)
                claimed.add(plate.id)
                break
        if groups or not claimed:
            return groups, claimed
        return [LabwareGroup(id=ADOPTED_GROUP_ID, members=tuple(LabwareGroupMember(name) for name in names))], claimed

    def an_unused_plate_at(
        self, location: Location, template_name: str, passed_over: Collection[str] = (),
    ) -> LabwareInstance | None:
        """The ``template_name`` labware an operator placed at ``location``, if no run has used it and none holds it."""
        plate = location.labware
        if plate is None or location.is_plate_source or plate.template_name != template_name:
            return None
        in_runs = self._plates_taken_by_submissions | {
            thread.labware.id
            for execution in self._executions.values() if execution.executing_workflow is not None
            for thread in execution.executing_workflow.threads
        }
        if plate.used_by_execution_id is not None or plate.id in passed_over or plate.id in in_runs:
            return None
        if plate.id in self._labware_in_use():
            return None
        return plate

    def labware_live_runs_hold(self) -> set[str]:
        """Labware an unfinished thread carries or an accepted submission names."""
        return set(self._labware_in_use())

    def validate_start_locations(
        self,
        workflow: WorkflowTemplate,
        groups: Sequence[LabwareGroup],
        resolved: dict[tuple[str, str], ResolvedAcquisition],
        join_target: Execution | None = None,
    ) -> None:
        """Refuse the submission if any entry thread's start holds other labware.

        Otherwise the thread would wait at AWAITING_START_LOCATION for a slot
        nothing is going to clear. Runs after `resolve_acquisitions`. A location
        override is checked in place of the template's start, and a `reuse_existing`
        thread is skipped because it binds what is there. Labware named by this submission,
        or by the run it joins, is not counted if its own thread uses it there, or carries it off to a start
        that will itself be free.
        A finished thread carries nothing off, so its labware is counted.
        """
        occupied: list[OccupiedSlot] = []
        claims = list(resolved.items())
        past_their_starts: frozenset[str] = frozenset()
        if join_target is not None and join_target.executing_workflow is not None:
            past_their_starts = frozenset(
                t.labware.id for t in join_target.executing_workflow.threads
                if t.has_reached_its_start and not LabwareThreadStatus(t.status).is_terminal()
            )
        if join_target is not None:
            finished = {
                t.labware_id for t in self._list_threads(join_target.id)
                if LabwareThreadStatus(t.status).is_terminal()
            }
            claims += [
                (key, claim)
                for submission in join_target.submissions
                for key, claim in submission.resolved_acquisitions.items()
                if claim.labware_instance is None or claim.labware_instance.id not in finished
            ]

        def _record_if_occupied(loc: Location) -> None:
            slot = occupied_slot(loc)
            if slot is not None:
                occupied.append(slot)

        if not groups:
            for template in workflow.entry_thread_templates:
                if template.start_reuse_existing:
                    continue
                _record_if_occupied(template.start_location)
        else:
            for group in groups:
                for member in group.members:
                    member_template = _entry_thread_named(workflow, member.thread_template_name)
                    if member_template is None or member_template.start_reuse_existing:
                        continue
                    res = resolved.get((group.id, member.thread_template_name))
                    start = (
                        res.start_location
                        if res is not None and res.start_location is not None
                        else member_template.start_location
                    )
                    claimed = res.labware_instance if res is not None else None
                    if start.labware is not None and (
                        start.labware is claimed
                        or _moves_off(workflow, claims, start.labware.id, start, past_their_starts)
                    ):
                        continue
                    _record_if_occupied(start)

        if occupied:
            raise StartLocationsOccupiedError(occupied)

    async def assert_deck_layouts_configured(self, mode: WorkflowRunMode) -> None:
        """Reject submissions whose liquid handlers lack a resolvable deck_layout.

        Every ``LiquidHandler`` must declare a ``deck_layout`` that resolves in its ``deck_layout_store``.
        Every offending handler is named in one ``DeckLayoutRequiredError``.
        """
        missing_declaration: list[str] = []
        unresolved_layout: list[tuple[str, str]] = []
        for device in self._liquid_handlers():
            declared = device.deck_layout
            if declared is None:
                missing_declaration.append(device.name)
                continue
            resolved = await device.deck_layout_store.get(declared)
            if resolved is None:
                unresolved_layout.append((device.name, declared))
        if missing_declaration or unresolved_layout:
            raise DeckLayoutRequiredError(
                mode=mode,
                missing_declaration=missing_declaration,
                unresolved_layout=unresolved_layout,
            )

    def _liquid_handlers(self) -> list[LiquidHandler]:
        return [d for d in self._system.devices if isinstance(d, LiquidHandler)]
