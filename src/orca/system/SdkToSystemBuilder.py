from typing import List, Sequence

from orca.resource_models.labware import LabwareTemplate
from orca.resource_models.labware_placement import IUnsavedPositions
from orca.resource_models.labware_service_interface import ILabwareService
from orca.resource_models.labware_directory import LabwareDirectory, LabwarePlacements
from orca.state.contents import LabwareContentsLedger
from orca.state.mounted import MountedTipsLedger
from orca.state.ops_history import OpsHistory
from orca.resource_models.tracking_context import TrackingContext
from orca.resource_models.labware_catalog_protocol import ILabwareCatalog
from orca.state.ops_store import IOpsHistoryStore
from orca.state.placement import PlacementLedger
from orca.system.bound_events import SystemBoundEventBus
from orca.events.event_bus_interface import IEventBus
from orca.config import OrcaConfig
from orca.system.system_info import SystemInfo
from orca.workflow_models.labware_threads.thread_manager_interface import IThreadManager
from orca.workflow_models.actions.move_handler import MoveHandler
from orca.system.registries import LabwareRegistry, TemplateRegistry
from orca.system.reservation_manager.reservation_manager import ThreadReservationCoordinator
from orca.resource_models.jaw_widths import jaw_widths_of
from orca.resource_models.resource_registry import ResourceRegistry
from orca.system.system import System
from orca.system.plate_routes import PlateRoutes
from orca.system.system_map import SystemMap
from orca.system.workflow_registration import LabwareTemplateConflictError
from orca.workflow_models.labware_threads.thread_manager import ThreadManager
from orca.workflow_models.actions.dynamic_resource_action import DynamicResourceActionResolver
from orca.workflow_models.labware_threads.executing_labware_thread import ExecutingThreadFactory, ExecutingThreadRegistry
from orca.workflow_models.labware_threads.residency import build_residency_check
from orca.resource_models.labware_location_service import InMemoryLabwareLocationService
from orca.workflow_models.status_manager import StatusManager
from orca.workflow_models.workflows.workflow_factories import ThreadFactory
from orca.workflow_models.workflows.executing_workflow import ExecutingWorkflowFactory, ExecutingWorkflowRegistry
from orca.workflow_models.workflows.workflow_registry import ExecutingMethodFactory, ExecutingMethodRegistry, MethodRegistry, ThreadRegistry, WorkflowRegistry
from orca.workflow_models.workflows.workflow_factories import MethodFactory, WorkflowFactory
from orca.variables.variable_store import IVariableService
from orca.modes.run_modes import WorkflowRunMode
from orca.workflow_models.submission import ResolvedAcquisition
from orca.workflow_models.labware_threads.labware_thread import LabwareThreadInstance
from orca.workflow_models.method import ExecutingMethod
from orca.workflow_models.method_template import (
    MethodTemplate,
    drain_pending_method_templates,
)
from orca.workflow_models.thread_template import (
    ThreadTemplate,
    drain_pending_thread_templates,
)
from orca.workflow_models.workflow_templates import WorkflowTemplate
from orca.plugins.declared_tracking_observer import DeclaredTrackingObserver


class SdkToSystemBuilder:
    """
    This class is responsible for converting the SDK representation of a system into a system representation.
    """

    def __init__(self,
                 name: str,
                 description: str,
                 labwares: Sequence[LabwareTemplate] | None = None,
                 *,
                 resources_registry: ResourceRegistry,
                 system_map: SystemMap,
                 workflows: List[WorkflowTemplate] | None = None,
                 event_bus: IEventBus,
                 config: OrcaConfig,
                 ops_history_store: IOpsHistoryStore,
                 variable_store: IVariableService,
                 labware_catalog: ILabwareCatalog,
                 labware_service: ILabwareService,
                 unsaved_positions: IUnsavedPositions,
                 ) -> None:
        workflows = workflows or []
        derived_labwares = self._derive_labwares(labwares, workflows)
        self._derived_labwares = derived_labwares
        self._labware_catalog = labware_catalog
        self._labware_service = labware_service
        self._unsaved_positions = unsaved_positions

        self._config = config
        self._system_info: SystemInfo = SystemInfo(name, description=description, version="1.0.0", model_extra={})
        self._resource_reg: ResourceRegistry = resources_registry
        self._labware_registry: LabwareRegistry = self._get_labware_registry(derived_labwares)
        self._system_map: SystemMap = system_map
        self._event_bus = SystemBoundEventBus(event_bus)

        self._template_registry: TemplateRegistry = self._get_template_registry(workflows)
        self._variable_store = variable_store
        for workflow in workflows:
            if workflow.variable_definitions:
                self._variable_store.register_workflow_definitions(
                    workflow.name, workflow.variable_definitions
                )
        self._method_factory = MethodFactory()
        self._ops_history = OpsHistory(store=ops_history_store)
        # Both fold the operation record on every read, so one of each serves the whole system.
        self._labware_contents = LabwareContentsLedger(self._ops_history)
        self._mounted_tips = MountedTipsLedger(self._ops_history)
        self._thread_factory = ThreadFactory(self._method_factory, self._labware_contents)
        self._method_registry = MethodRegistry(self._method_factory)
        self._thread_registry = ThreadRegistry(self._thread_factory, 
                                               self._method_registry, 
                                               self._labware_registry)

        workflow_factory = WorkflowFactory(self._thread_factory)
        self._workflow_registry = WorkflowRegistry(workflow_factory, self._thread_registry)

        self._status_manager = StatusManager(self._event_bus)

        self._thread_reservation_coordinator = ThreadReservationCoordinator(
            self._system_map,
            self._thread_registry,
            exclusion_siblings_of=self._system_map.exclusion_siblings_of,
        )
        self._move_hander = MoveHandler(
            self._thread_reservation_coordinator,
            self._system_map,
            self._thread_reservation_coordinator.starvation_registry,
            self._config.reservation,
            plate_routes=PlateRoutes(self._system_map),
            # The location service is built below, so it is read when a move is planned.
            orientation_of=lambda labware: self._labware_location_service.orientation_of(labware),
            jaw_widths_of=lambda labware: jaw_widths_of(labware, self._resource_reg.movers),
        )
        tracking_context = TrackingContext(observer=DeclaredTrackingObserver(), ops_history=self._ops_history)
        self._tracking_context = tracking_context
        method_factory = ExecutingMethodFactory(self._event_bus, self._status_manager, self._variable_store, tracking_context)
        self._executing_method_registry = ExecutingMethodRegistry(self._method_registry, method_factory)
        self._action_resolver = DynamicResourceActionResolver(self._thread_reservation_coordinator, self._system_map, self._config.reservation)
        # One ledger per build, so a rebuilt runtime never inherits a dead build's plates.
        self._labware_location_service = InMemoryLabwareLocationService(
            LabwarePlacements(PlacementLedger(), LabwareDirectory()),
        )
        for position in self._system_map.every_position():
            self._labware_location_service.bind_placements(position)
        residency_check = build_residency_check(self._thread_registry, self._status_manager)
        self._executing_thread_factory = ExecutingThreadFactory(self._event_bus,
                                                                self._move_hander,
                                                                self._status_manager,
                                                                self._action_resolver,
                                                                self._executing_method_registry,
                                                                self._labware_location_service,
                                                                self._config.coordination,
                                                                method_registry=self._method_registry,
                                                                variable_store=self._variable_store,
                                                                register_method_template=self._template_registry.add_method_template,
                                                                residency_check=residency_check)
        self._executing_thread_registry = ExecutingThreadRegistry(self._thread_registry,
                                                                  self._executing_thread_factory)
        
        self._thread_manager: IThreadManager = ThreadManager(self._executing_thread_registry)

        thread_factory = self._thread_factory
        thread_registry = self._thread_registry
        async def create_thread_fn(
            template: ThreadTemplate,
            shared_method: ExecutingMethod | None,
            resolved: ResolvedAcquisition | None,
            run_mode: WorkflowRunMode,
        ) -> LabwareThreadInstance:
            thread = await thread_factory.create_instance(
                template, run_mode=run_mode,
                shared_method=shared_method, resolved=resolved,
            )
            thread_registry.add_thread(thread)
            return thread

        executing_workflow_factory = ExecutingWorkflowFactory(self._thread_manager,
                                                              self._thread_reservation_coordinator,
                                                            self._event_bus,
                                                            self._move_hander,
                                                            self._status_manager,
                                                            self._system_map,
                                                            create_thread_fn=create_thread_fn)
        self._executing_workflow_registry = ExecutingWorkflowRegistry(self._workflow_registry, executing_workflow_factory)


    async def bind_labwares(self) -> None:
        """Bind the System catalog onto every derived labware template.

        Split out of `__init__` because `LabwareTemplate.bind_catalog` is
        async (it awaits a catalog read for category validation); a sync
        constructor cannot await it. `build_system` calls this once after
        construction.
        """
        for tmpl in self._derived_labwares:
            await tmpl.bind_catalog(self._labware_catalog)

    @staticmethod
    def _derive_labwares(
        explicit: Sequence[LabwareTemplate] | None,
        workflows: List[WorkflowTemplate],
    ) -> List[LabwareTemplate]:
        # Every labware template needs at least one thread tracking it.
        # The thread is what creates the LabwareInstance and assigns it to
        # actions via `method.assign_thread(input_template, thread.labware)`.
        # An orphan template (in `labwares=` but no thread) cannot satisfy
        # an action's `ctx.labware(name)` lookup at runtime -- the action
        # raises "Labware X not assigned to this action" deep in workflow
        # execution. This build-time check moves the diagnosis up front.
        #
        # The check applies only when the workflow execution model is in
        # play (some thread exists). Workflows that only hold methods for
        # standalone runs declare no threads and pass `labwares=[...]`.
        threaded_names: set[str] = {
            thread.labware_template.name
            for wf in workflows
            for thread in wf.thread_templates
        }
        if threaded_names and explicit is not None:
            orphans = sorted(
                lw.name for lw in explicit if lw.name not in threaded_names
            )
            if orphans:
                raise ValueError(
                    f"Labware template(s) {orphans!r} registered via "
                    f"`labwares=` but no thread tracks them. Every template "
                    f"needs a thread; for deck-resident labware use a "
                    f"stationary thread with `start=end=<device_location>`."
                )

        seen: dict[str, LabwareTemplate] = {}
        declared_by: dict[str, str] = {}
        if explicit is not None:
            for lw in explicit:
                listed = seen.setdefault(lw.name, lw)
                if listed is not lw and listed.kind != lw.kind:
                    raise LabwareTemplateConflictError(listed, "the labwares list", lw, "the labwares list")
                declared_by[lw.name] = "the labwares list"
        for wf in workflows:
            for thread in wf.thread_templates:
                lt = thread.labware_template
                if lt.name not in seen:
                    seen[lt.name] = lt
                    declared_by[lt.name] = f"workflow '{wf.name}'"
                elif seen[lt.name] is not lt and seen[lt.name].kind != lt.kind:
                    raise LabwareTemplateConflictError(seen[lt.name], declared_by[lt.name], lt, f"workflow '{wf.name}'")
        for wf in workflows:
            for thread in wf.bundled_threads:
                lt = thread.labware_template
                listed = seen.get(lt.name)
                if listed is not None and listed is not lt and listed.kind != lt.kind:
                    raise LabwareTemplateConflictError(listed, declared_by[lt.name], lt, f"workflow '{wf.name}'")
        return list(seen.values())


    def _get_labware_registry(self, labwares: List[LabwareTemplate]) -> LabwareRegistry:
        reg = LabwareRegistry()
        for l in labwares:
            if isinstance(l, LabwareTemplate):
                reg.add_labware_template(l)
        return reg
    
    def _get_template_registry(self, workflows: List[WorkflowTemplate]) -> TemplateRegistry:
        reg = TemplateRegistry()

        for w in workflows:
            reg.add_workflow_template(w)
        for workflow in workflows:
            for thread in workflow.thread_templates:
                reg.add_labware_thread_template(workflow.name, thread)

        # Each workflow's @orca.workflow decorator already drained the
        # module-level pending lists into the workflow's bundled_methods /
        # bundled_threads, so the templates here are workflow-scoped at
        # decoration time. Methods and threads register under
        # (workflow_name, name), so a method or thread named `incubate` in
        # workflow A and another in workflow B coexist. Two workflows
        # referencing the SAME bundled template object is a no-op; two
        # distinct objects sharing a name within ONE workflow raise the
        # matching NameCollisionError (the registry enforces this). A
        # bundled thread already added via thread_templates above is a
        # same-object re-add, so the registry treats it as a no-op.
        for workflow in workflows:
            for m in workflow.bundled_methods:
                if isinstance(m, MethodTemplate):
                    reg.add_method_template(workflow.name, m)
            for t in workflow.bundled_threads:
                reg.add_labware_thread_template(workflow.name, t)

        # Backward compatibility: any decorator that ran outside an
        # @orca.workflow scope (module-level decorations not picked up by
        # the workflow drain) is registered under every workflow's scope so
        # it stays resolvable from any of them. Tests that build
        # methods/threads at module level without a workflow rely on this.
        orphan_methods = drain_pending_method_templates()
        for m in orphan_methods:
            for workflow in workflows:
                reg.add_method_template(workflow.name, m)
        orphan_threads = drain_pending_thread_templates()
        for t in orphan_threads:
            for workflow in workflows:
                reg.add_labware_thread_template(workflow.name, t)

        return reg

    def get_system(self) -> System:
        system = System(self._system_info,
                self._system_map,
                self._resource_reg,
                self._template_registry,
                self._labware_registry,
                self._thread_registry,
                self._executing_method_registry,
                self._executing_thread_registry,
                self._thread_factory,
                self._thread_manager,
                self._method_registry,
                self._workflow_registry,
                self._executing_workflow_registry,
                self._tracking_context,
                self._ops_history,
                self._labware_location_service,
                self._labware_catalog,
                self._variable_store,
                self._labware_contents,
                self._mounted_tips,
                self._labware_service,
                self._unsaved_positions,
                self._move_hander,
                )
        self._event_bus.bind_system(system)

        return system