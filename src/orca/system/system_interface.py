from abc import ABC, abstractmethod
import typing
from collections.abc import Sequence

from orca.resource_models.labware import LabwareInstance
from orca.resource_models.labware_catalog_protocol import ILabwareCatalog
from orca.resource_models.labware_location_service import ILabwareLocationService
from orca.resource_models.labware_placement import LabwarePlacer
from orca.resource_models.command_effects import SystemCommandPipeline
from orca.workflow_models.actions.move_action import IPositionClaims
from orca.resource_models.transporter_base import TransporterBase
from orca.resource_models.location import Location
from orca.resource_models.labware_service_interface import ILabwareService
from orca.system.device_worlds import DeviceWorlds
from orca.system.deck_reconcile import LiquidHandlerDeckReconcile
from orca.system.device_bring_up import DeviceBringUp
from orca.workflow_models.labware_threads.thread_manager_interface import IThreadManager
from orca.system.interfaces import IMethodTemplateRegistry, ISystemInfo, IThreadTemplateRegistry, IWorkflowTemplateRegistry
from orca.workflow_models.workflows.registry_interfaces import IMethodRegistry, IWorkflowRegistry
from orca.resource_models.labware import LabwareTemplate
from orca.resource_models.labware_registry_interfaces import ILabwareRegistry, ILabwareTemplateRegistry
from orca.resource_models.resource_registry import IResourceRegistry
from orca.system.system_map import ILocationRegistry, SystemMap
from orca.system.thread_mutator_interface import IThreadMutator
from orca.system.reservation_manager.thread_registry_interface import IThreadRegistry
from orca.system.reservation_manager.errors import IThreadIncidentDeclarer
from orca.workflow_models.thread_status_recorder import IThreadStatusRecorder
from orca.state.contents import LabwareContentsLedger
from orca.state.mounted import MountedTipsLedger
from orca.state.ops_history import OpsHistory
from orca.resource_models.tracking_context import TrackingContext
from orca.modes.run_modes import WorkflowRunMode
from orca.variables.variable_store import IVariableService

from orca.workflow_models.labware_threads.executing_labware_thread import IExecutingThreadRegistry
from orca.workflow_models.workflows.executing_workflow import IExecutingWorkflowRegistry
from orca.workflow_models.start_candidates import StartSpots
from orca.workflow_models.workflow_templates import WorkflowTemplate

from orca.workflow_models.labware_threads.labware_thread import LabwareThreadInstance
from orca.workflow_models.method import ExecutingMethod
from orca.workflow_models.thread_template import ThreadTemplate
from orca.workflow_models.workflows.workflow_registry import IExecutingMethodRegistry


class ISystem(ISystemInfo,
              IResourceRegistry,
              ILabwareRegistry,
              ILabwareTemplateRegistry,
              IWorkflowTemplateRegistry,
              IMethodTemplateRegistry,
              IThreadTemplateRegistry,
              ILocationRegistry,
              IMethodRegistry,
              IThreadRegistry,
              IExecutingThreadRegistry,
              IWorkflowRegistry,
              IExecutingWorkflowRegistry,
              IThreadManager,
              IExecutingMethodRegistry,
              IThreadMutator,
              ABC):

    @property
    @abstractmethod
    def system_map(self) -> SystemMap:
        raise NotImplementedError

    @property
    @abstractmethod
    def start_spots(self) -> StartSpots:
        raise NotImplementedError

    @property
    @abstractmethod
    def variable_store(self) -> IVariableService:
        raise NotImplementedError

    @property
    @abstractmethod
    def labware_catalog(self) -> ILabwareCatalog:
        raise NotImplementedError

    @abstractmethod
    def resolve_journey_location(self, name: str) -> Location:
        """The location a thread's start or end name means; a device name maps to its single site."""
        raise NotImplementedError

    @property
    @abstractmethod
    def tracking_context(self) -> TrackingContext:
        raise NotImplementedError

    @property
    @abstractmethod
    def ops_history(self) -> OpsHistory:
        raise NotImplementedError

    @property
    @abstractmethod
    def labware_contents(self) -> LabwareContentsLedger:
        """The one place that answers what a labware holds."""
        raise NotImplementedError

    @abstractmethod
    def handlers_with_a_head(self) -> list[str]:
        """Every liquid handler, with a modelled deck or not: each carries a head the record keeps."""
        raise NotImplementedError

    @property
    @abstractmethod
    def mounted_tips(self) -> MountedTipsLedger:
        """What each head is carrying, folded from the record."""
        raise NotImplementedError

    @property
    @abstractmethod
    def labware_location_service(self) -> ILabwareLocationService:
        """The live labware location tracker.

        Exposed so facades (LabwareFacade) can wrap it without reaching into
        internal builder-constructed state.
        """
        raise NotImplementedError

    @abstractmethod
    def labware_at_device(self, device_name: str) -> list[LabwareInstance]:
        """The labware standing at a device and its sites: what a command that names none of its own is about."""
        raise NotImplementedError

    @abstractmethod
    async def note_no_answer(
        self, device_name: str, execution_id: str | None, named: Sequence[str], command: str,
    ) -> None:
        """What a command did at this device is unknown: the labware it names, and the head for a tip command, are unobserved until stated.

        A command that names no labware (`named` is empty) is about everything standing at the device.
        """
        raise NotImplementedError

    @property
    @abstractmethod
    def command_pipeline(self) -> SystemCommandPipeline:
        """The one pipeline every device command in this system goes through."""
        raise NotImplementedError

    @property
    @abstractmethod
    def movers(self) -> list[TransporterBase]:
        """Every plate mover, a liquid handler's own gripper included."""
        raise NotImplementedError

    @property
    @abstractmethod
    def position_claims(self) -> IPositionClaims:
        """The reservation claims a move outside any thread takes, from the coordinator every thread uses."""
        raise NotImplementedError

    @property
    @abstractmethod
    def labware_placer(self) -> LabwarePlacer:
        """The placement chokepoint: records a plate at a location across every
        position holder (slot, bridge loaded-list, ledger, LH deck, transporter
        graph). Exposed so facades / engine paths place through one writer."""
        raise NotImplementedError

    @abstractmethod
    async def ensure_adhoc_labware_template(
        self, labware_type: str,
    ) -> LabwareTemplate:
        """The template for a catalog labware type nothing declared, minting it
        on first use.

        The door for labware a deployment package never anticipated: everything
        keyed off a labware needs a template, so an operator naming a catalog
        type gets one derived from the catalog row rather than a refusal.
        See ``orca.resource_models.adhoc_labware``.
        """
        raise NotImplementedError

    @abstractmethod
    async def create_and_register_thread_instance(
        self,
        template: "ThreadTemplate",
        shared_method: "ExecutingMethod | None" = None,
        *,
        run_mode: WorkflowRunMode,
    ) -> "LabwareThreadInstance":
        raise NotImplementedError

    @property
    @abstractmethod
    def labware_service(self) -> ILabwareService:
        """The labware record in the database. The placer saves every position to it, and reuse-bind threads
        register fresh labware in it."""
        raise NotImplementedError

    @abstractmethod
    def set_thread_incident_declarer(self, declarer: IThreadIncidentDeclarer) -> None:
        """Inject the runtime's deadlock-declarer back-reference into the
        executing-thread factory so the typed UnresolvableDeadlockError
        catch in each thread can record IncidentCategory.UNRESOLVABLE_DEADLOCK
        and fan out execution-wide pause. Called by SystemRuntime.__init__
        post-construction (S3 R1.5)."""
        raise NotImplementedError

    @abstractmethod
    def set_thread_status_recorder(self, recorder: IThreadStatusRecorder) -> None:
        """Give every thread minted after this the runtime's run-status recorder."""
        raise NotImplementedError

    @property
    @abstractmethod
    def device_worlds(self) -> DeviceWorlds:
        raise NotImplementedError

    @property
    @abstractmethod
    def deck_reconcile(self) -> LiquidHandlerDeckReconcile:
        """Keeps each liquid handler's driver deck in step with the labware record."""
        raise NotImplementedError

    @property
    @abstractmethod
    def device_bring_up(self) -> DeviceBringUp:
        """Brings devices up for a run and says which devices a run cannot use."""
        raise NotImplementedError
