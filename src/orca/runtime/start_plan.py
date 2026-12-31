"""The start plan: what stands on every spot a submission reads, which group starts where, and whether it fits."""

import math
from collections.abc import Callable, Mapping, Sequence, Set as AbstractSet
from dataclasses import dataclass, field

from orca.resource_models.capacity import OverflowAction
from orca.resource_models.labware import LabwareInstance
from orca.resource_models.location import Location
from orca.resource_models.plate_pad import PlatePad
from orca.resource_models.sharing import GroupSharing
from orca.runtime.errors import EndSpotOccupiedError, NotEnoughSpotsError, OccupiedSlot
from orca.runtime.start_plan_lines import NotUsableReason, SpotLabware, SpotVerdict, StartPlan, StartPlanLine
from orca.system.system_interface import ISystem
from orca.workflow_models.labware_group import ADOPTED_GROUP_ID, LabwareGroup, LabwareGroupMember
from orca.workflow_models.start_candidates import StartSpots
from orca.workflow_models.thread_template import ThreadTemplate, threads_a_group_names
from orca.workflow_models.workflow_templates import WorkflowTemplate


@dataclass(frozen=True)
class RunSoFar:
    """The groups a run has been sent, this submission's included, and the threads it has made, by labware name."""

    groups: tuple[LabwareGroup, ...]
    made: Mapping[str, int] = field(default_factory=dict)


def holds_its_start(template: ThreadTemplate) -> bool:
    """A thread that picks from a start list, or ends where it starts, holds that spot from submit on.

    A stacker start hands out one plate at a time, so it holds nothing.
    """
    if len(template.start_locations) > 1 or template.ends_back_to_start:
        return True
    start = template.start_location
    return not template.start_dispense and not start.is_plate_source and any(
        end.position_id == start.position_id for end in template.end_locations_from(start)
    )


def returns_to_its_start(template: ThreadTemplate) -> bool:
    """A thread whose labware ends back on a spot it can start on, so that spot stays taken after the thread."""
    if template.ends_back_to_start:
        return True
    if template.start_dispense:
        return False
    starts = set(template.start_position_ids)
    return any(end.position_id in starts for end in template.end_locations)


def groups_or_one(workflow: WorkflowTemplate, groups: Sequence[LabwareGroup]) -> tuple[LabwareGroup, ...]:
    """The groups a submission runs; a submission with none runs one plate of every entry thread."""
    if groups:
        return tuple(groups)
    members = tuple(LabwareGroupMember(t.name) for t in workflow.entry_thread_templates)
    return (LabwareGroup(id=ADOPTED_GROUP_ID, members=members),)


def _labware(labware: LabwareInstance | None) -> SpotLabware | None:
    if labware is None:
        return None
    return SpotLabware(id=labware.id, name=labware.name, template_name=labware.template_name)


def _is_a_device_spot(location: Location) -> bool:
    """A device's slot, deck site or gripper: anywhere but a pad or shelf, and not a stacker's output."""
    return not isinstance(location.resource, PlatePad) and not location.is_plate_source


def _receivers_needed(workflow: WorkflowTemplate, receiver: ThreadTemplate, groups: Sequence[LabwareGroup]) -> int:
    """How many of ``receiver`` the plates of ``groups`` make, by its sharing and capacity."""
    labware_name = receiver.labware_template.name
    fed_by = workflow.transitive_feeders_for(labware_name)
    feeders = [t for t in workflow.entry_thread_templates if t.labware_template.name in fed_by]
    plates_by_group = [
        sum(1 for t in feeders if t.name in threads_a_group_names(group, workflow.thread_templates))
        for group in groups
    ]
    plates = sum(plates_by_group)
    if plates == 0:
        return 0
    if receiver.labware_template.group_sharing is GroupSharing.PER_GROUP:
        return sum(1 for count in plates_by_group if count)
    policy = workflow.get_capacity_policy(labware_name)
    if policy is not None and policy.overflow_action is OverflowAction.NEW:
        return math.ceil(plates / policy.max_uses)
    return 1


def _no_run_will_move(standing: LabwareInstance, held: AbstractSet[str], workflow: WorkflowTemplate) -> bool:
    """Labware not in ``held`` that the engine will not give to this workflow's spawned threads.

    A used plate counts even when the workflow code names its barcode, because submit cannot see that name.
    """
    if standing.id in held:
        return False
    takers = {receiver.labware_template.name for receiver in workflow.auto_spawn_registry.values()}
    return standing.used_by_execution_id is not None or standing.template_name not in takers


class StartPlanner:
    """Reads the spots a submission starts and ends on; changes nothing."""

    def __init__(
        self,
        *,
        system: ISystem,
        start_spots: StartSpots,
        held_by_runs: Callable[[], AbstractSet[str]],
    ) -> None:
        self._system = system
        self._start_spots = start_spots
        self._held_by_runs = held_by_runs

    def lines(
        self, workflow: WorkflowTemplate, picks: Mapping[str, str], moving: AbstractSet[str] = frozenset(),
    ) -> tuple[StartPlanLine, ...]:
        """One line per spot a thread of ``workflow`` starts on, plus labware left on a device that no run will move.

        ``picks`` names the group the submission puts on each spot, by position id. ``moving`` is the labware the
        submission names, which its own threads carry off, so it never blocks an end spot.
        """
        held = self._held_by_runs()
        lines: dict[tuple[str, str | None], StartPlanLine] = {}

        def add(line: StartPlanLine) -> None:
            lines.setdefault((line.position_id, line.thread_template_name), line)

        for template in workflow.entry_thread_templates:
            if template.start_reuse_existing:
                for spot in template.start_locations:
                    add(self._stays_line(spot, template))
                continue
            for spot in self._loadable_starts(template):
                add(self._line(spot, template, held, picks.get(spot.position_id)))
            for end in self._ends_that_must_be_clear(template):
                standing = end.labware
                if standing is not None and _no_run_will_move(standing, held | moving, workflow):
                    add(StartPlanLine(
                        end.position_id, template.name, SpotVerdict.NOT_USABLE,
                        reason=NotUsableReason.NO_RUN_WILL_MOVE_IT, labware=_labware(standing),
                    ))
        for template in workflow.auto_spawn_registry.values():
            if template.start_reuse_existing:
                for spot in template.start_locations:
                    add(self._stays_line(spot, template))
            elif returns_to_its_start(template):
                for spot in self._loadable_starts(template):
                    add(self._line(spot, template, held, None))
        listed = {position for position, _ in lines} | self._racks_that_stay()
        for location in self._system.system_map.locations:
            stranded = location.labware
            if (
                stranded is None or stranded.id in held or location.position_id in listed
                or not _is_a_device_spot(location)
            ):
                continue
            add(StartPlanLine(
                location.position_id, None, SpotVerdict.NOT_USABLE,
                reason=NotUsableReason.NO_RUN_WILL_MOVE_IT, labware=_labware(stranded),
            ))
        return tuple(lines.values())

    @staticmethod
    def fits(lines: Sequence[StartPlanLine], thread_template_name: str) -> int:
        """How many plates of one thread can start: its spots that are empty or hold an unused plate."""
        return sum(
            1 for line in lines
            if line.thread_template_name == thread_template_name
            and line.verdict in (SpotVerdict.EMPTY, SpotVerdict.USABLE)
        )

    def refuse_too_few_spots(
        self,
        workflow: WorkflowTemplate,
        groups: Sequence[LabwareGroup],
        runs: Sequence[RunSoFar],
        moving: AbstractSet[str],
    ) -> None:
        """Refuse when a destination or an end has fewer spots than the plates that will need one.

        ``runs`` is every live run of ``workflow`` with this submission counted in the run it joins or starts.
        ``moving`` is the labware this submission names, which its own threads carry off.
        """
        self._refuse_too_few_destination_spots(workflow, runs)
        for template in workflow.entry_thread_templates:
            if template.start_reuse_existing:
                continue
            plates = sum(1 for group in groups_or_one(workflow, groups) if template.name in threads_a_group_names(group, workflow.thread_templates))
            if plates:
                self._refuse_a_blocked_end(workflow, template, plates, moving)

    def _refuse_too_few_destination_spots(self, workflow: WorkflowTemplate, runs: Sequence[RunSoFar]) -> None:
        held = self._held_by_runs()
        for receiver in workflow.auto_spawn_registry.values():
            if receiver.start_reuse_existing or not returns_to_its_start(receiver):
                continue
            needed = sum(
                max(0, _receivers_needed(workflow, receiver, run.groups) - run.made.get(receiver.labware_template.name, 0))
                for run in runs
            )
            if needed == 0:
                continue
            spots = self._loadable_starts(receiver)
            available = sum(
                1 for spot in spots
                if self._line(spot, receiver, held, None).verdict in (SpotVerdict.EMPTY, SpotVerdict.USABLE)
            )
            if available < needed:
                raise NotEnoughSpotsError(
                    receiver.name, [s.position_id for s in spots], needed=needed, fits=available,
                    labware_name=receiver.labware_template.name,
                )

    def _refuse_a_blocked_end(
        self, workflow: WorkflowTemplate, template: ThreadTemplate, plates: int, moving: AbstractSet[str],
    ) -> None:
        ends = self._ends_that_must_be_clear(template)
        if not ends:
            return
        held = self._held_by_runs() | moving
        if len(template.end_locations) == 1:
            standing = ends[0].labware
            if standing is not None and _no_run_will_move(standing, held, workflow):
                raise EndSpotOccupiedError(template.name, OccupiedSlot(
                    position_id=ends[0].position_id, existing_labware_id=standing.id,
                    existing_labware_name=standing.name, existing_template_name=standing.template_name,
                ))
            return
        free = sum(1 for end in ends if end.labware is None) - self._start_spots.on_their_way_to(ends)
        if free < plates:
            raise NotEnoughSpotsError(
                template.name, [end.position_id for end in ends], needed=plates, fits=max(0, free),
                labware_name=template.labware_template.name, ends=True,
            )

    def _racks_that_stay(self) -> set[str]:
        """Every spot any workflow keeps labware on for every run (tips, reagents), so no plan offers to remove it."""
        return {
            spot.position_id
            for workflow in self._system.get_workflow_templates().values()
            for template in (*workflow.entry_thread_templates, *workflow.auto_spawn_registry.values())
            if template.start_reuse_existing
            for spot in template.start_locations
        }

    @staticmethod
    def _stays_line(spot: Location, template: ThreadTemplate) -> StartPlanLine:
        standing = spot.labware
        if standing is None:
            return StartPlanLine(spot.position_id, template.name, SpotVerdict.EMPTY)
        if standing.template_name != template.labware_template.name:
            return StartPlanLine(
                spot.position_id, template.name, SpotVerdict.NOT_USABLE,
                reason=NotUsableReason.WRONG_LABWARE, labware=_labware(standing),
            )
        return StartPlanLine(spot.position_id, template.name, SpotVerdict.STAYS, labware=_labware(standing))

    @staticmethod
    def _ends_that_must_be_clear(template: ThreadTemplate) -> list[Location]:
        """The end spots a plate of this thread puts itself on: one end, or an end list it stays on."""
        if template.ends_back_to_start:
            return []
        starts = set(template.start_position_ids)
        ends = [end for end in template.end_locations if end.position_id not in starts and not end.is_plate_source]
        if len(template.end_locations) == 1 or template.end_leave_in_place:
            return ends
        return []

    @staticmethod
    def _loadable_starts(template: ThreadTemplate) -> list[Location]:
        return [spot for spot in template.start_locations if not spot.is_plate_source]

    def _line(
        self, spot: Location, template: ThreadTemplate, held: AbstractSet[str], group_id: str | None,
    ) -> StartPlanLine:
        standing = spot.labware
        holder = self._start_spots.holder_of(spot)
        reason: NotUsableReason | None = None
        if standing is None:
            reason = NotUsableReason.HELD_BY_A_RUN if holder is not None else None
        elif standing.id in held:
            reason = NotUsableReason.HELD_BY_A_RUN
        elif standing.template_name != template.labware_template.name:
            reason = NotUsableReason.WRONG_LABWARE
        elif standing.used_by_execution_id is not None:
            reason = NotUsableReason.USED_BY_A_RUN
        elif holder is not None:
            reason = NotUsableReason.HELD_BY_A_RUN
        if reason is not None:
            verdict = SpotVerdict.NOT_USABLE
        else:
            verdict = SpotVerdict.EMPTY if standing is None else SpotVerdict.USABLE
        return StartPlanLine(
            spot.position_id, template.name, verdict, reason=reason, labware=_labware(standing),
            group_id=group_id if verdict is not SpotVerdict.NOT_USABLE else None,
        )
