from types import MappingProxyType
from typing import Awaitable, Callable, List, Sequence
from orca.resource_models.devices import Device
from orca.resource_models.location import Location
from orca.state.records import ObservationGapCause
from orca.resource_models.device_error import SlotOccupiedError
from orca.resource_models.resource_pool import ResourcePool
from orca.resource_models.resources import IModeAware, IResource

from orca.resource_models.adhoc_labware import (
    adhoc_template_name,
    build_adhoc_template,
)
from orca.resource_models.labware import LabwareInstance, LabwareTemplate
from orca.state.contents import LabwareContentsLedger
from orca.resource_models.command_effects import Carried, LabwareMotion, SystemCommandPipeline
from orca.workflow_models.actions.move_action import IPositionClaims
from orca.state.command_operations import save_command_by_name
from orca.state.mounted import MountedTipsLedger, heads_a_failed_command_leaves_in_doubt
from orca.resource_models.vendor_protocol_head import VendorProtocolHeadCheck
from orca.devices.device_interfaces import ILiquidHandler
from orca.state.records import TrackingSource
from orca.resource_models.labware_service_interface import ILabwareService
from orca.system.reservation_manager.errors import IThreadIncidentDeclarer
from orca.workflow_models.thread_status_recorder import IThreadStatusRecorder
from orca.resource_models.labware_catalog_protocol import ILabwareCatalog
from orca.workflow_models.labware_group import LabwareGroup
from orca.modes.run_modes import WorkflowRunMode, current_execution_id
from orca.workflow_models.submission import ResolvedAcquisition
from orca.workflow_models.submission_modes import BatchMode
from orca.events.execution_context import WorkflowExecutionContext
from orca.workflow_models.action_template import ActionTemplate
from orca.resource_models.transporter import Transporter
from orca.system.device_worlds import DeviceWorlds
from orca.resource_models.transporter_base import TransporterBase
from orca.system.system_info import SystemInfo
from orca.system.deck_reconcile import DeckConflictReason, DeckReconcileConflict, LiquidHandlerDeckReconcile
from orca.system.device_bring_up import DeviceBringUp
from orca.system.system_interface import ISystem
from orca.workflow_models.workflows.registry_interfaces import IMethodRegistry
from orca.workflow_models.workflows.registry_interfaces import IWorkflowRegistry
from orca.resource_models.resource_registry import IResourceRegistry, IResourceRegistryObserver
from orca.system.system_map import SystemMap
from orca.system.registries import LabwareRegistry, TemplateRegistry
from orca.workflow_models.interfaces import IMethod
from orca.workflow_models.labware_threads.executing_labware_thread import ExecutingLabwareThread, IExecutingThreadRegistry
from orca.workflow_models.workflows.executing_workflow import ExecutingWorkflow, IExecutingWorkflowRegistry
from orca.workflow_models.workflows.workflow_factories import ThreadFactory
from orca.system.reservation_manager.thread_registry_interface import IThreadRegistry
from orca.state.ops_history import OpsHistory
from orca.resource_models.tracking_context import TrackingContext
from orca.workflow_models.method import ExecutingMethod
from orca.workflow_models.method_template import MethodTemplate
from orca.workflow_models.thread_template import ThreadTemplate
from orca.workflow_models.labware_threads.labware_thread import LabwareThreadInstance
from orca.workflow_models.workflows.workflow import WorkflowInstance
from orca.workflow_models.workflow_templates import WorkflowTemplate
from orca.workflow_models.labware_threads.thread_manager_interface import IThreadManager
from orca.workflow_models.start_candidates import StartSpots
from orca.workflow_models.workflows.workflow_registry import IExecutingMethodRegistry
from orca.system.mutation.coordinator import MutationCoordinator
from orca.variables.deployment_profile import DeploymentProfile
from orca.variables.errors import OptionValue
from orca.resource_models.labware_location_service import ILabwareLocationService
from orca.resource_models.labware_placement import IUnsavedPositions, LabwarePlacer
from orca.variables.variable_store import IVariableService
from orca.workflow_models.mutation_position import InsertPosition


class _StatementLookup:
    """Finds what a stored command statement names, in this system."""

    def __init__(self, system: ISystem) -> None:
        self._system = system

    def labware_with_id(self, labware_id: str) -> LabwareInstance | None:
        return next((labware for labware in self._system.labwares if labware.id == labware_id), None)

    def location_at(self, position_id: str) -> Location | None:
        """A site, or a mover's jaws, which are not on the system map."""
        for mover in self._system.movers:
            if mover.gripper_location.position_id == position_id:
                return mover.gripper_location
        try:
            return self._system.system_map.get_location(position_id)
        except KeyError:
            return None

    def mover_named(self, name: str) -> TransporterBase | None:
        return next((mover for mover in self._system.movers if mover.name == name), None)


class System(ISystem):
    def __init__(self,
                 info: SystemInfo,
                 system_map: SystemMap,
                 resource_registry: IResourceRegistry,
                 template_registry: TemplateRegistry,
                 labware_registry: LabwareRegistry,
                 thread_registry: IThreadRegistry,
                 executing_method_registry: IExecutingMethodRegistry,
                 executing_thread_registry: IExecutingThreadRegistry,
                 thread_factory: ThreadFactory,
                 thread_manager: IThreadManager,
                 method_registry: IMethodRegistry,
                 workflow_registry: IWorkflowRegistry,
                 executing_workflow_registry: IExecutingWorkflowRegistry,
                 tracking_context: TrackingContext,
                 ops_history: OpsHistory,
                 labware_location_service: ILabwareLocationService,
                 labware_catalog: ILabwareCatalog,
                 variable_store: IVariableService,
                 labware_contents: LabwareContentsLedger,
                 mounted_tips: MountedTipsLedger,
                 labware_service: ILabwareService,
                 unsaved_positions: IUnsavedPositions,
                 position_claims: IPositionClaims) -> None:
        self._info = info
        self._resources = resource_registry
        self._system_map = system_map
        self._templates = template_registry
        self._labwares = labware_registry
        self._method_registry = method_registry
        self._workflow_registry = workflow_registry
        self._thread_manager = thread_manager
        self._thread_registry = thread_registry
        self._thread_factory = thread_factory
        self._executing_method_registry = executing_method_registry
        self._executing_thread_registry = executing_thread_registry
        self._executing_workflow_registry = executing_workflow_registry
        self._tracking_context = tracking_context
        self._ops_history = ops_history
        self._labware_contents = labware_contents
        self._mounted_tips = mounted_tips
        self._labware_location_service = labware_location_service
        self._labware_service = labware_service
        self._position_claims = position_claims
        self._deck_reconcile = LiquidHandlerDeckReconcile(system_map, labware_registry, labware_contents)
        self._device_worlds = DeviceWorlds(resource_registry, self._deck_reconcile._rebuild_world)
        self._labware_placer = LabwarePlacer(
            labware_location_service, labware_service, unsaved_positions,
            self._deck_reconcile.project_labware_on_lh_decks,
            self._device_worlds.mark_other_worlds, self._deck_reconcile._every_world_goes_stale,
            self._deck_reconcile.reconcile_lh_deck_occupancy, self._forget_labware,
        )
        self._deck_reconcile.use_worlds_and_placer(self._device_worlds, self._labware_placer)
        self._command_pipeline = SystemCommandPipeline(
            self._labware_placer, self._save_engine_command, self._report_target_occupied, self.labware_at_device,
            _StatementLookup(self), VendorProtocolHeadCheck(mounted_tips, self.handlers_with_a_head, self.get_device),
        )
        self._command_pipeline.keep_worlds_with(self._device_worlds)
        # The thread factory needs the same one. Pushing it from the caller
        # left every entry point but SystemRuntime with threads that had
        # nowhere to record a move.
        executing_thread_registry.set_command_pipeline(self._command_pipeline)
        executing_workflow_registry.set_runtime_refs(labware_service, self)
        for resource in resource_registry.resources:
            if isinstance(resource, IModeAware):
                resource.engine_commands.save_with(self._engine_command_saver(resource.name), self._command_pipeline)
        self._labware_catalog = labware_catalog
        self._variable_store = variable_store
        self._mutation_coordinator = MutationCoordinator(
            method_registry=method_registry,
            executing_method_registry=executing_method_registry,
            thread_template_registry=template_registry,
            thread_manager=thread_manager,
        )
        self._start_spots = StartSpots(lambda: self.executing_threads)
        self._device_bring_up = DeviceBringUp(
            resource_registry, self._device_worlds, self._command_pipeline, self._save_engine_command,
            self._deck_reconcile._deck_world_layout,
        )

    @property
    def id(self) -> str:
        return self._info.id

        
    @property
    def name(self) -> str:
        return self._info.name

    @property
    def version(self) -> str:
        return self._info.version

    @property
    def description(self) -> str:
        return self._info.description
    
    @property
    def system_map(self) -> SystemMap:
        return self._system_map

    @property
    def tracking_context(self) -> TrackingContext:
        return self._tracking_context

    @property
    def ops_history(self) -> OpsHistory:
        return self._ops_history

    @property
    def mounted_tips(self) -> MountedTipsLedger:
        """What each head is carrying, folded from the record."""
        return self._mounted_tips

    @property
    def labware_contents(self) -> LabwareContentsLedger:
        """The one place that answers what a labware holds."""
        return self._labware_contents

    @property
    def labware_location_service(self) -> ILabwareLocationService:
        return self._labware_location_service

    @property
    def device_worlds(self) -> DeviceWorlds:
        """Which driver worlds may not match the record; the next command to each rebuilds it first."""
        return self._device_worlds

    @property
    def deck_reconcile(self) -> LiquidHandlerDeckReconcile:
        """Keeps each liquid handler's driver deck in step with the labware record."""
        return self._deck_reconcile

    @property
    def device_bring_up(self) -> DeviceBringUp:
        """Brings devices up for a run and says which devices a run cannot use."""
        return self._device_bring_up

    @property
    def command_pipeline(self) -> SystemCommandPipeline:
        """The one pipeline every device command in this system goes through."""
        return self._command_pipeline

    @property
    def position_claims(self) -> IPositionClaims:
        return self._position_claims

    @property
    def labware_service(self) -> ILabwareService:
        return self._labware_service

    @property
    def labware_placer(self) -> LabwarePlacer:
        """The single chokepoint for recording a plate at a location.

        Every placement path (operator place, thread-start-on-deck, reuse-bind,
        boot-rehydrate) routes through it."""
        return self._labware_placer

    @property
    def labware_catalog(self) -> ILabwareCatalog:
        """The runtime labware catalog used to materialize labware instances.

        Workflows registered after the System is constructed (the dynamic
        ``add_workflow_template`` path used by a hosted deployment's submission service)
        consult this property to bind the catalog onto each labware
        template they introduce, mirroring what ``SdkToSystemBuilder``
        does for templates supplied at build time.
        """
        return self._labware_catalog

    @property
    def locations(self) -> List[Location]:
        return self._system_map.locations

    @property
    def labwares(self) -> List[LabwareInstance]:
        return self._labwares.labwares
    
    @property
    def resources(self) -> List[IResource]:
        return self._resources.resources

    @property
    def devices(self) -> List[Device]:
        return self._resources.devices
    
    @property
    def transporters(self) -> List[Transporter]:
        return self._resources.transporters

    @property
    def movers(self) -> List[TransporterBase]:
        return self._resources.movers
    
    @property
    def resource_pools(self) -> List[ResourcePool]:
        return self._resources.resource_pools
    
    @property
    def threads(self) -> List[LabwareThreadInstance]:
        return self._thread_registry.threads

    def handlers_with_a_head(self) -> list[str]:
        """Every liquid handler, with a modelled deck or not: each carries a head the record keeps."""
        return [resource.name for resource in self._resources.resources if isinstance(resource, ILiquidHandler)]

    def get_resource(self, name: str) -> IResource:
        return self._resources.get_resource(name)

    def get_device(self, name: str) -> Device:
        return self._resources.get_device(name)

    def get_transporter(self, name: str) -> Transporter:
        return self._resources.get_transporter(name)

    def get_resource_pool(self, name: str) -> ResourcePool:
        return self._resources.get_resource_pool(name)

    def get_location(self, name: str) -> Location:
        return self._system_map.get_location(name)

    def resolve_journey_location(self, name: str) -> Location:
        """Thread start=/end= resolution: a device name maps to its single
        site, never the reservation mutex."""
        return self._system_map.resolve_journey_location(name)

    def get_labware(self, name: str) -> LabwareInstance:
        return self._labwares.get_labware(name)

    def add_resource(self, resource: IResource) -> None:
        self._resources.add_resource(resource)

    async def add_location(self, location: Location) -> None:
        self._labware_location_service.bind_placements(location)
        await self._system_map.add_location(location)

    def add_resource_pool(self, resource_pool: ResourcePool) -> None:
        self._resources.add_resource_pool(resource_pool)

    def add_labware(self, labware: LabwareInstance) -> None:
        # Registration only. `seed_at_birth` is the single binder, so a labware
        # that skipped it stays mute and raises on the first read instead of
        # answering from the driver's own defaults.
        self._labwares.add_labware(labware)

    def _forget_labware(self, labware: LabwareInstance) -> None:
        self._labwares.remove_labware(labware.id)

    def remove_labware(self, labware_id: str) -> LabwareInstance | None:
        """Remove a labware instance from the system registry by id.

        Used by the operator clear surfaces. Returns the removed
        instance if found, ``None`` if no labware with that id exists.
        """
        return self._labwares.remove_labware(labware_id)

    def get_labware_template(self, name: str) -> LabwareTemplate:
        return self._labwares.get_labware_template(name)

    def add_labware_template(self, labware: LabwareTemplate) -> None:
        self._labwares.add_labware_template(labware)

    async def ensure_adhoc_labware_template(
        self, labware_type: str,
    ) -> LabwareTemplate:
        """The template for a catalog labware type nothing declared, minting it
        on first use.

        Idempotent by name, so the second operator to place a trough of the same
        type gets the template the first one caused, and a rebuild that re-derives
        one from a persisted instance lands on the same object every other layer
        already looks up.
        """
        name = adhoc_template_name(labware_type)
        existing = self._derived_template_named(name, labware_type)
        if existing is not None:
            return existing
        template = await build_adhoc_template(self._labware_catalog, labware_type)
        # Re-check: the build awaits the catalog, so a concurrent register of
        # the same type can have landed one meanwhile. Keeping the first keeps
        # every instance of that type pointing at one template object.
        settled = self._derived_template_named(name, labware_type)
        if settled is not None:
            return settled
        self.add_labware_template(template)
        return template

    def _derived_template_named(
        self, name: str, labware_type: str,
    ) -> LabwareTemplate | None:
        """The registered template for a derived name, if it really is that one.

        A declared template is free to take the name a derivation would produce.
        Returning it would mint the wrong labware under the right name and send
        the wrong geometry to the deck, so a mismatch is refused rather than
        used.
        """
        try:
            existing = self.get_labware_template(name)
        except KeyError:
            return None
        if existing.labware_type == labware_type:
            return existing
        raise ValueError(
            f"template {name!r} is already declared with labware type "
            f"{existing.labware_type!r}, so it cannot stand for labware type "
            f"{labware_type!r}. Register it by template_name, or rename the "
            f"declared template."
        )

    @property
    def labware_templates(self) -> List[LabwareTemplate]:
        return self._labwares.labware_templates
    
    def get_labware_thread_template(self, workflow_name: str, name: str) -> ThreadTemplate:
        return self._templates.get_labware_thread_template(workflow_name, name)

    def get_labware_thread_templates(self) -> MappingProxyType[tuple[str, str], ThreadTemplate]:
        return self._templates.get_labware_thread_templates()

    def add_labware_thread_template(self, workflow_name: str, labware_thread: ThreadTemplate) -> None:
        self._templates.add_labware_thread_template(workflow_name, labware_thread)

    def get_method_templates(self) -> MappingProxyType[tuple[str, str], MethodTemplate]:
        return self._templates.get_method_templates()

    def get_method_template(self, workflow_name: str, name: str) -> MethodTemplate:
        return self._templates.get_method_template(workflow_name, name)

    def add_method_template(self, workflow_name: str, method: MethodTemplate) -> None:
        self._templates.add_method_template(workflow_name, method)

    def get_workflow_templates(self) -> MappingProxyType[str, WorkflowTemplate]:
        return self._templates.get_workflow_templates()

    def get_workflow_template(self, name: str) -> WorkflowTemplate:
        return self._templates.get_workflow_template(name)
    
    def add_workflow_template(self, workflow: WorkflowTemplate) -> None:
        self._templates.add_workflow_template(workflow)

    def set_thread_incident_declarer(self, declarer: IThreadIncidentDeclarer) -> None:
        """Inject the runtime's thread-incident-declarer back-reference into
        the executing-thread factory.

        Called by SystemRuntime.__init__ once it has constructed itself.
        Threads spawned after this point receive the back-ref so they can
        record UNRESOLVABLE_DEADLOCK (typed catch) and ACTION_FAILED
        (default-PAUSE action error) incidents that surface on every
        operator surface.

        Calls unconditionally -- the method is part of the
        ``IExecutingThreadRegistry`` contract, so a registry that cannot
        satisfy it is a mis-wiring that should fail loudly here rather
        than silently disabling incident recording.
        """
        self._executing_thread_registry.set_thread_incident_declarer(declarer)

    def set_thread_status_recorder(self, recorder: IThreadStatusRecorder) -> None:
        self._executing_thread_registry.set_thread_status_recorder(recorder)

    def set_command_pipeline(self, pipeline: SystemCommandPipeline) -> None:
        """Forward to the executing-thread factory. Part of
        IExecutingThreadRegistry; the constructor already pushes the system's
        own pipeline, so this is for a caller substituting a different one."""
        self._executing_thread_registry.set_command_pipeline(pipeline)

    def remove_workflow_template(self, name: str) -> WorkflowTemplate | None:
        return self._templates.remove_workflow_template(name)

    def remove_method_template(self, workflow_name: str, name: str) -> MethodTemplate | None:
        return self._templates.remove_method_template(workflow_name, name)

    def remove_labware_thread_template(self, workflow_name: str, name: str) -> ThreadTemplate | None:
        return self._templates.remove_labware_thread_template(workflow_name, name)

    def get_workflow(self, id: str) -> WorkflowInstance:
        return self._workflow_registry.get_workflow(id)
    
    def add_workflow(self, workflow: WorkflowInstance) -> None:
        self._workflow_registry.add_workflow(workflow)

    def get_executing_workflow(self, execution_id: str) -> ExecutingWorkflow:
        return self._executing_workflow_registry.get_executing_workflow(execution_id)

    def get_thread(self, id: str) -> LabwareThreadInstance:
        return self._thread_registry.get_thread(id)
    
    def get_thread_by_labware(self, labware_id: str) -> LabwareThreadInstance:
        return self._thread_registry.get_thread_by_labware(labware_id)

    def add_thread(self, labware_thread: LabwareThreadInstance) -> None:
        self._thread_registry.add_thread(labware_thread)

    async def create_and_register_thread_instance(
        self,
        template: ThreadTemplate,
        shared_method: ExecutingMethod | None = None,
        *,
        run_mode: WorkflowRunMode,
    ) -> LabwareThreadInstance:
        thread = await self._thread_factory.create_instance(
            template, run_mode=run_mode, shared_method=shared_method,
        )
        self._thread_registry.add_thread(thread)
        return thread
    
    def get_executing_method(self, id: str) -> ExecutingMethod:
        return self._executing_method_registry.get_executing_method(id)
    
    def create_executing_method(self, method_id: str, context: WorkflowExecutionContext) -> ExecutingMethod:
        return self._executing_method_registry.create_executing_method(method_id, context)

    def create_executing_thread(self, thread_id: str, context: WorkflowExecutionContext) -> ExecutingLabwareThread:
        return self._executing_thread_registry.create_executing_thread(thread_id, context)
    
    def get_executing_thread(self, thread_id: str) -> ExecutingLabwareThread:
        return self._executing_thread_registry.get_executing_thread(thread_id)

    def get_method(self, id: str) -> IMethod:
        return self._method_registry.get_method(id)
    
    def add_method(self, method: IMethod) -> None:
        self._method_registry.add_method(method)

    def has_resource(self, name: str) -> bool:
        return self._resources.has_resource(name)

    def add_observer(self, observer: IResourceRegistryObserver) -> None:
        return self._resources.add_observer(observer)
    
    def create_and_register_method_instance(self, template: MethodTemplate) -> IMethod:
        return self._method_registry.create_and_register_method_instance(template)
        
    async def create_and_register_workflow_instance(
        self,
        template: WorkflowTemplate,
        submission_id: str | None = None,
        groups: Sequence[LabwareGroup] | None = None,
        batch_mode: BatchMode = BatchMode.STANDALONE,
        resolved_acquisitions: dict[tuple[str, str], ResolvedAcquisition] | None = None,
        id: str | None = None,
        *,
        run_mode: WorkflowRunMode,
    ) -> WorkflowInstance:
        return await self._workflow_registry.create_and_register_workflow_instance(
            template, submission_id=submission_id, groups=groups,
            batch_mode=batch_mode, resolved_acquisitions=resolved_acquisitions,
            id=id,
            run_mode=run_mode,
        )

    async def build_entry_threads_for(
        self,
        template: WorkflowTemplate,
        submission_id: str,
        groups: Sequence[LabwareGroup],
        batch_mode: BatchMode = BatchMode.STANDALONE,
        resolved_acquisitions: dict[tuple[str, str], ResolvedAcquisition] | None = None,
        *,
        run_mode: WorkflowRunMode,
    ) -> List[LabwareThreadInstance]:
        """Build new entry threads for mid-run submission injection.

        Threads are not registered yet; caller must call add_thread() for
        each before wrapping them via an ExecutingWorkflow.
        """
        return await self._workflow_registry.build_entry_threads_for(
            template, submission_id, groups, batch_mode=batch_mode,
            resolved_acquisitions=resolved_acquisitions,
            run_mode=run_mode,
        )
    
    def has_completed(self) -> bool:
        return self._thread_manager.has_completed()

    @property
    def start_spots(self) -> StartSpots:
        """Which spots of the start lists are taken, across every execution."""
        return self._start_spots

    @property
    def executing_threads(self) -> List[ExecutingLabwareThread]:
        return self._thread_manager.executing_threads

    @property
    def active_threads(self) -> List[ExecutingLabwareThread]:
        return self._thread_manager.active_threads

    async def start_all_threads(self) -> None:
        return await self._thread_manager.start_all_threads()

    def stop_all_threads(self) -> None:
        return self._thread_manager.stop_all_threads()
    
    def _engine_command_saver(self, device_name: str) -> Callable[[str], Awaitable[None]]:
        async def save(command: str) -> None:
            await self._save_engine_command(device_name, command, "()")
        return save

    def labware_at_device(self, device_name: str) -> list[LabwareInstance]:
        """The labware standing at a device and its sites: what a command that names none of its own is about."""
        try:
            location = self._system_map.get_resource_location(device_name)
        except ValueError:
            return []
        sites = self._system_map.sites_of(location.owner_mutex_id or location.position_id)
        standing = [site.labware for site in [location, *sites] if site.labware is not None]
        return list(dict.fromkeys(standing))

    async def note_no_answer(
        self, device_name: str, execution_id: str | None, named: Sequence[str], command: str,
    ) -> None:
        """What a command did at this device is unknown: the labware it names is unobserved until stated.

        A command that names no labware (`named` is empty) is about everything standing at the device. A tip command
        also leaves its head in doubt, and a vendor method every head.
        """
        for labware in self._labware_named(named) if named else self.labware_at_device(device_name):
            await labware.note_observation_gap(ObservationGapCause.OPERATIONS_DROPPED)
        heads = heads_a_failed_command_leaves_in_doubt(command)
        if not heads:
            return
        await self._mounted_tips.note_observation_gap(
            device_name, ObservationGapCause.OPERATIONS_DROPPED, heads, execution_id,
        )

    def _labware_named(self, names: Sequence[str]) -> list[LabwareInstance]:
        """The labware the record knows by these names, once each. A name it does not know is skipped."""
        known: list[LabwareInstance] = []
        for name in dict.fromkeys(names):
            try:
                known.append(self.get_labware(name))
            except KeyError:
                continue
        return known

    def _report_target_occupied(self, device_name: str, motion: LabwareMotion, occupied: SlotOccupiedError) -> None:
        name = motion.labware.name
        if motion.carried is Carried.SET_DOWN:
            kept = f"it still has '{name}' in the jaws of '{device_name}'."
        elif motion.source is not None:
            kept = f"it still has '{name}' at '{motion.source.position_id}', where the move started."
        else:
            kept = f"it still has '{name}' at no position."
        self._deck_reconcile.notify_deck_reconcile_conflict(DeckReconcileConflict(
            device_name=device_name,
            labware_id=motion.labware.id,
            labware_name=name,
            position_id=motion.target.position_id,
            reason=DeckConflictReason.LEDGER_TARGET_OCCUPIED,
            blocking_labware_name=occupied.existing_labware_name,
            detail=kept,
        ))

    async def _save_engine_command(self, device_name: str, command: str, args_repr: str) -> None:
        # A command a run caused belongs to that run's history.
        execution_id = current_execution_id.get()
        history = self._ops_history if execution_id is None else self._ops_history.for_execution(execution_id)
        await save_command_by_name(history, device_name, command, TrackingSource.OBSERVED, args_repr)

    def pause_thread(self, thread_id: str) -> None:
        thread = self.get_executing_thread(thread_id)
        thread.request_pause()

    def resume_thread(self, thread_id: str) -> None:
        thread = self.get_executing_thread(thread_id)
        thread.resume_from_manual_pause()

    # --- Skip + insert API (delegates to MutationCoordinator) ---

    def skip_pending_method(self, thread_id: str, method_name: str) -> None:
        self._mutation_coordinator.skip_method(thread_id, method_name)

    async def abort_method(self, thread_id: str, method_name: str) -> None:
        await self._mutation_coordinator.abort_method(thread_id, method_name)

    def insert_method(
        self, thread_id: str, template: MethodTemplate,
        where: InsertPosition,
    ) -> None:
        self._mutation_coordinator.insert_method(thread_id, template, where)

    async def insert_method_async(
        self, thread_id: str, template: MethodTemplate,
        where: InsertPosition,
    ) -> None:
        await self._mutation_coordinator.insert_method_async(thread_id, template, where)

    async def replace_method(
        self, thread_id: str, target_name: str, template: MethodTemplate,
    ) -> bool:
        return await self._mutation_coordinator.replace_method(thread_id, target_name, template)

    def skip_pending_action(
        self, thread_id: str,
        action_id: str | None = None, action_command: str | None = None,
    ) -> None:
        self._mutation_coordinator.skip_action(thread_id, action_id, action_command)

    def insert_action(
        self, thread_id: str, action_template: ActionTemplate,
        where: InsertPosition,
    ) -> None:
        self._mutation_coordinator.insert_action(thread_id, action_template, where)

    def replace_action(
        self, thread_id: str, target_command: str, action_template: ActionTemplate,
    ) -> bool:
        return self._mutation_coordinator.replace_action(thread_id, target_command, action_template)

    # --- Variable access ---

    @property
    def variable_store(self) -> IVariableService:
        return self._variable_store

    def set_variable(self, name: str, value: OptionValue, execution_id: str) -> None:
        self._variable_store.set(name, value, execution_id)

    def get_variable(self, name: str, execution_id: str) -> OptionValue:
        return self._variable_store.resolve(name, execution_id)

    def set_global_variable(self, name: str, value: OptionValue) -> None:
        self._variable_store.set_global(name, value)

    def get_all_variables(self, execution_id: str) -> dict[str, OptionValue]:
        return self._variable_store.get_all(execution_id)

    def load_profile(self, execution_id: str, profile: DeploymentProfile) -> None:
        self._variable_store.load_profile(execution_id, profile)

    def clear_resources(self) -> None:
        return self._resources.clear_resources()
