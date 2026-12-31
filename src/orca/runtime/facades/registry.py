"""RegistryFacade: read-only inventory of every internal registry plus a
small set of targeted mutation ops that belong here organizationally
(reservation cancel).

Every list method builds fresh snapshots from live internal objects on
demand. Nothing is cached, so consumers always see current state.

Full topology mutation (add/remove devices, locations, resource pools
mid-run) requires live device-config instantiation which is a separate
design + serialization effort; the facade intentionally does not expose
those surfaces until that work lands.
"""

from typing import Awaitable, Callable, List
from collections.abc import Sequence

from orca.runtime.errors import MethodNotFoundError
from orca.runtime.operator.commands import fault_summary
from orca.resource_models.devices import Device
from orca.resource_models.transporter_base import TransporterBase
from orca.runtime.danger import DangerLevel, dangerous
from orca.runtime.registries.device_link import DeviceLinkReader
from orca.modes.run_modes import WorkflowRunMode
from orca.runtime.registry_protocols import IDeviceConnectionSource, IDeviceFaultSource
from orca.runtime.facade_interfaces import IRegistryFacade
from orca.runtime.status_models import (
    DeviceSnapshot,
    EngineDeviceState,
    LabwareTemplateSnapshot,
    LocationSnapshot,
    MethodTemplateSnapshot,
    ReservationSnapshot,
    ResourcePoolSnapshot,
    SystemInfoSnapshot,
    ThreadTemplateSnapshot,
    MoverSnapshot,
    TransporterSnapshot,
    WorkflowTemplateSnapshot,
)
from orca.system.system_interface import ISystem
from orca.system.workflow_registration import add_workflow_template as add_workflow_template_to_system
from orca.system.workflow_registration import refuse_a_labware_name_of_another_kind
from orca.workflow_models.method_template import MethodTemplate
from orca.workflow_models.thread_template import ThreadTemplate
from orca.workflow_models.workflow_templates import WorkflowTemplate


ReservationLister = Callable[[str], List[ReservationSnapshot]]
ReservationCanceller = Callable[[str, str], None]


class RegistryFacade(IRegistryFacade):
    """Concrete RegistryFacade implementation.

    Reservation listing and cancellation are delegated to caller-supplied
    callables (typically `SystemRuntime.list_reservations` and
    `SystemRuntime.cancel_reservation`) so the facade doesn't need direct
    access to the per-execution ExecutingWorkflow or the global reservation
    coordinator.
    """

    def __init__(
        self,
        system: ISystem,
        list_reservations_fn: ReservationLister,
        cancel_reservation_fn: ReservationCanceller,
        connections: IDeviceConnectionSource,
        faults: IDeviceFaultSource,
        base_mode: Callable[[], WorkflowRunMode],
        on_workflow_added: Callable[[], Awaitable[None]] | None = None,
    ) -> None:
        self._faults = faults
        self._on_workflow_added = on_workflow_added
        self._system = system
        self._list_reservations_fn = list_reservations_fn
        self._cancel_reservation_fn = cancel_reservation_fn
        self._base_mode = base_mode
        self._links = DeviceLinkReader(connections, system, base_mode)

    # -- System-level --------------------------------------------------------

    def system_info(self) -> SystemInfoSnapshot:
        return SystemInfoSnapshot(
            name=self._system.name,
            description=self._system.description,
            version=self._system.version,
            device_count=len(self._system.devices),
            transporter_count=len(self._system.transporters),
            workflow_count=len(self.list_workflow_templates()),
            method_count=len(self.list_method_templates()),
        )

    # -- Resources -----------------------------------------------------------

    def list_transporters(self) -> List[TransporterSnapshot]:
        return [self._transporter_snapshot(t, self._served_by(t)) for t in self._system.transporters]

    async def engine_state(self, name: str) -> EngineDeviceState | None:
        for d in self._system.devices:
            if d.name == name:
                snap = await self._device_snapshot(d)
                return EngineDeviceState(
                    type_name=snap.type_name,
                    is_busy=snap.is_busy,
                    effective_mode=snap.effective_mode,
                    setting=snap.setting,
                    position_ids=snap.position_ids,
                    loaded_labware_ids=snap.loaded_labware_ids,
                    held_labware_id=d.held_labware_id(),
                    under_external_control=snap.under_external_control,
                    external_control_hold=snap.external_control_hold,
                    bring_up_error=self._faults.bring_up_error(name),
                )
        for t in self._system.transporters:
            if t.name == name:
                arm = self._transporter_snapshot(t, self._served_by(t))
                return EngineDeviceState(
                    type_name=arm.type_name,
                    is_busy=arm.is_busy,
                    effective_mode=await t.mode_under(self._base_mode()),
                    setting=await t.setting(),
                    position_ids=arm.position_ids,
                    loaded_labware_ids=(),
                    held_labware_id=arm.current_labware_id,
                    under_external_control=arm.under_external_control,
                    external_control_hold=arm.external_control_hold,
                    bring_up_error=self._faults.bring_up_error(name),
                )
        return None

    def list_movers(self) -> List[MoverSnapshot]:
        return [self._mover_snapshot(m, self._served_by(m)) for m in self._system.movers]

    def _served_by(self, mover: TransporterBase) -> list[str]:
        return self._system.system_map.positions_served_by(mover)

    def list_resource_pools(self) -> List[ResourcePoolSnapshot]:
        snapshots: List[ResourcePoolSnapshot] = []
        for pool in self._system.resource_pools:
            members = pool.resources
            available = sum(
                1 for m in members
                if isinstance(m, Device) and not m.in_use
            )
            snapshots.append(ResourcePoolSnapshot(
                name=pool.name,
                member_names=tuple(m.name for m in members),
                available_count=available,
            ))
        return snapshots

    def list_locations(self) -> List[LocationSnapshot]:
        snapshots: List[LocationSnapshot] = []
        for loc in self._system.locations:
            resource_name = loc.resource.name if loc.resource is not None else None
            # Combine both surfaces so single-slot resources (PlatePad's
            # ``labware``) and multi-slot resources / bridges
            # (``loaded_labware``) and stage-held labware (bridge's
            # ``staged_labware``, exposed via ``labware``) all show up.
            # Pre-Epic-4 the snapshot only looked at Device.all_loaded_labware,
            # which blanked out PlatePads AND operator-registered plates
            # sitting in a bridge's stage. Same shape the deadlock manager
            # uses to enumerate location occupants.
            seen: set[str] = set()
            ordered: list[str] = []
            if loc.labware is not None and loc.labware.id not in seen:
                seen.add(loc.labware.id)
                ordered.append(loc.labware.id)
            for lw in loc.loaded_labware:
                if lw.id not in seen:
                    seen.add(lw.id)
                    ordered.append(lw.id)
            # Discovery surface for site-qualified names (CLI / REST /
            # KB): the device's owned sites, listed on its mutex row.
            deck_sites = tuple(
                site.position_id
                for site in self._system.system_map.sites_of(loc.position_id)
            )
            snapshots.append(LocationSnapshot(
                name=loc.name,
                resource_name=resource_name,
                loaded_labware_ids=tuple(ordered),
                deck_sites=deck_sites,
            ))
        return snapshots

    # -- Templates -----------------------------------------------------------

    def list_labware_templates(self) -> List[LabwareTemplateSnapshot]:
        return [
            LabwareTemplateSnapshot(
                name=t.name,
                type_name=type(t).__name__,
                labware_type=t.labware_type,
            )
            for t in self._system.labware_templates
        ]

    def list_method_templates(self) -> List[MethodTemplateSnapshot]:
        return [
            MethodTemplateSnapshot(
                workflow_name=workflow_name,
                name=name,
                failure_policy=template.method_failure_policy,
            )
            for (workflow_name, name), template in self._system.get_method_templates().items()
        ]

    def get_method_template(self, workflow_name: str, name: str) -> MethodTemplate:
        try:
            return self._system.get_method_template(workflow_name, name)
        except KeyError as exc:
            raise MethodNotFoundError(f"no method template named {name!r} in workflow {workflow_name!r}") from exc

    def list_workflow_templates(self) -> List[WorkflowTemplateSnapshot]:
        return [
            WorkflowTemplateSnapshot(
                name=wf.name,
                entry_thread_template_names=tuple(
                    t.name for t in wf.entry_thread_templates
                ),
            )
            for wf in self._system.get_workflow_templates().values()
        ]

    def get_workflow_template(self, name: str) -> WorkflowTemplate:
        return self._system.get_workflow_template(name)

    @dangerous(
        name="workflow_template.add",
        level=DangerLevel.OPERATOR,
        message="Register a workflow template on the runtime. Replaces any "
                "existing template with the same name; cascade drops "
                "bundled methods/threads of the prior template.",
        requires_reason=False,
    )
    async def add_workflow_template(
        self, template: WorkflowTemplate, *,
        source_sha: str | None = None,
        reason: str | None = None,
    ) -> None:
        del reason, source_sha
        await self._add_workflow_template_impl(template)

    async def _add_workflow_template_impl(self, template: WorkflowTemplate) -> None:
        # REPLACE semantics: if name exists, drop the old (cascade) and add
        # the new. Always-replace is the locked design rule (git is the
        # rollback path).
        refuse_a_labware_name_of_another_kind(self._system, template)
        existing = self._system.get_workflow_templates().get(template.name)
        if existing is not None:
            self._cascade_remove(existing)
        # Use the standalone helper so location resolution + name-collision
        # checks for bundled methods/threads stay in one place.
        await add_workflow_template_to_system(self._system, template)
        if self._on_workflow_added is not None:
            await self._on_workflow_added()

    @dangerous(
        name="workflow_template.remove",
        level=DangerLevel.CRITICAL,
        message="Remove workflow template {name} from the runtime. Cascade "
                "drops the workflow's bundled methods and threads.",
        requires_reason=True,
    )
    async def remove_workflow_template(
        self, name: str, *,
        reason: str | None = None,
    ) -> None:
        del reason
        existing = self._system.get_workflow_templates().get(name)
        if existing is None:
            raise KeyError(f"Workflow template '{name}' not found")
        self._cascade_remove(existing)

    def _cascade_remove(self, template: WorkflowTemplate) -> None:
        """Remove a workflow + its bundled method/thread templates.

        Bundle membership is the cascade rule: only templates listed in
        `bundled_methods` / `bundled_threads` (decorations that ran inside
        this workflow's build_workflow closure) are dropped. This stops
        a removal from clobbering templates that another workflow happens
        to share by name (with identical object identity that the add
        path treats as a no-op).
        """
        for method_template in template.bundled_methods:
            self._system.remove_method_template(template.name, method_template.name)
        for thread_template in template.bundled_threads:
            self._system.remove_labware_thread_template(template.name, thread_template.name)
        self._system.remove_workflow_template(template.name)

    def list_thread_templates(self) -> List[ThreadTemplateSnapshot]:
        return [
            ThreadTemplateSnapshot(
                workflow_name=workflow_name,
                name=t.name,
                labware_template_name=t.labware_template.name,
                start_position_id=t.start_position_id,
                start_position_ids=tuple(t.start_position_ids),
                end_position_ids=tuple(t.end_position_ids),
                ends_back_to_start=t.ends_back_to_start,
                labware_type=t.labware_template.labware_type,
                placed_before_run=self._placed_before_run(workflow_name, t),
                starts_reuse_existing=t.start_reuse_existing,
                initial_state=t.labware_template.initial_state,
            )
            for (workflow_name, _name), t in self._system.get_labware_thread_templates().items()
        ]

    def _placed_before_run(self, workflow_name: str, thread: ThreadTemplate) -> bool:
        """Reused labware, an entry thread's labware, and a spawned thread's labware when no other thread starts there.

        The run takes labware placed by hand ahead of it: an entry thread at submit, a spawned thread when it starts.
        A start two threads share holds one labware at a time, so a spawned thread there is placed when it asks.
        """
        if any(spot.is_plate_source for spot in thread.start_locations):
            return False
        if thread.start_reuse_existing:
            return True
        if thread.start_dispense:
            return False
        workflow = self._system.get_workflow_template(workflow_name)
        if any(e is thread for e in workflow.entry_thread_templates):
            return True
        its_starts = {spot.position_id for spot in thread.start_locations}
        others = [t for t in workflow.thread_templates if t is not thread]
        return all(its_starts.isdisjoint(spot.position_id for spot in t.start_locations) for t in others)

    # -- Reservations --------------------------------------------------------

    def list_reservations(self, execution_id: str) -> List[ReservationSnapshot]:
        return self._list_reservations_fn(execution_id)

    @dangerous(
        name="reservation.cancel",
        level=DangerLevel.CRITICAL,
        message="Cancel reservation '{reservation_id}' in execution '{execution_id}'. "
                "The owning thread's next action on this location will likely fail, "
                "leaving the thread error-paused for recovery.",
        requires_reason=True,
    )
    async def cancel_reservation(
        self, execution_id: str, reservation_id: str,
        *, reason: str | None = None,
    ) -> None:
        del reason  # consumed by @dangerous audit; facade ignores body
        self._cancel_reservation_fn(execution_id, reservation_id)

    # -- Snapshot builders ---------------------------------------------------

    async def _device_snapshot(self, d: Device) -> DeviceSnapshot:
        # One world per row: the same base the link flags beside it resolve.
        effective_mode = await d.mode_under(self._base_mode())
        return DeviceSnapshot(
            name=d.name,
            type_name=type(d).__name__,
            # Sourced through the link reader so this row cannot contradict
            # the registry route's answer for the same device.
            is_initialized=await self._links.is_initialized(d.name),
            is_busy=d.in_use,
            effective_mode=effective_mode,
            setting=await d.setting(),
            position_ids=tuple(loc.name for loc in d.locations),
            loaded_labware_ids=d.all_loaded_labware_ids,
            under_external_control=d.under_external_control,
            external_control_hold=d.external_control_hold,
            fault=fault_summary(self._faults, d.name),
        )

    @staticmethod
    def _mover_snapshot(m: TransporterBase, position_ids: Sequence[str]) -> MoverSnapshot:
        held = m.labware
        return MoverSnapshot(
            name=m.name,
            type_name=type(m).__name__,
            is_busy=m.in_use,
            gripper_position_id=m.gripper_location.position_id,
            current_labware_id=held.id if held is not None else None,
            position_ids=tuple(position_ids),
            under_external_control=m.under_external_control,
            external_control_hold=m.external_control_hold,
        )

    @staticmethod
    def _transporter_snapshot(t: TransporterBase, position_ids: Sequence[str]) -> TransporterSnapshot:
        # Read the attributes directly. These were getattr-with-a-default, which
        # turned a rename into a snapshot that answered "nothing in the jaws"
        # with a plate in them, for as long as nobody checked.
        held = t.labware
        return TransporterSnapshot(
            name=t.name,
            type_name=type(t).__name__,
            is_busy=t.in_use,
            position_ids=tuple(position_ids),
            current_labware_id=held.id if held is not None else None,
            under_external_control=t.under_external_control,
            external_control_hold=t.external_control_hold,
        )
