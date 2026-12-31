"""Wire models for loading the labware a run needs before it starts."""

from pydantic import BaseModel, ConfigDict, Field
from orca.operations.binding import RestBinding, Route
from orca.operations.route_tags import RouteTag


class RunLabwareItem(BaseModel):
    """One labware a workflow's thread starts on, as the operator put it down."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    thread_template_name: str
    position_id: str | None = Field(
        default=None,
        description="One of the thread's start positions, to load that one only. None loads every start position.",
    )
    volume_ul: float | None = Field(
        default=None, ge=0,
        description="uL in every well of a plate, in a trough's pool, or in a tube. None leaves the workflow's own figure.",
    )


class LoadRunLabwareRequest(BaseModel):
    """Record the labware a workflow needs before a run as loaded on each thread's start position."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    workflow_name: str
    items: list[RunLabwareItem] = Field(
        default_factory=list,
        description="The threads to load, each with its volume. Empty loads every thread the workflow needs.",
    )
    clear_all_first: bool = Field(
        default=False,
        description="Clear every labware record first, reused labware included. "
                    "Otherwise nothing is taken off the record, and a start position that holds labware is not loaded.",
    )


class LoadedRunItem(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    thread_template_name: str
    position_id: str
    labware_id: str


class OccupiedRunSpot(BaseModel):
    """A start position that already holds labware. The load changed nothing there."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    thread_template_name: str
    position_id: str
    labware_id: str
    labware_name: str
    labware_template_name: str
    same_template: bool = Field(
        description="True when the labware there is of the thread's own labware template; a run takes it "
                    "only if no run has used it, or if the submission names its barcode. False means it must be "
                    "removed before this thread's labware is loaded.",
    )


class NotLoadedRunItem(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    thread_template_name: str
    code: str
    message: str


class LoadRunLabwareResponse(BaseModel):
    """Each start position is loaded, kept, occupied or not loaded; one failing does not stop the rest.

    The load never takes labware off the record. Only `clear_all_first` does, and `cleared` lists what it took.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")
    cleared: list[str]
    loaded: list[LoadedRunItem]
    kept: list[LoadedRunItem] = Field(
        description="Labware of a thread that starts REUSE_EXISTING, already on its start position, left as it is.",
    )
    occupied: list[OccupiedRunSpot] = Field(
        description="Start positions that already hold labware and were left as they are. To put new labware "
                    "there, remove the labware named (POST /labware-instances/{labware_id}/discharge), then load again.",
    )
    not_loaded: list[NotLoadedRunItem]


LOAD_RUN_LABWARE_ROUTE = Route(
    LoadRunLabwareRequest,
    LoadRunLabwareResponse,
    RestBinding(
        method="POST", path="/workflows/{workflow_name}/load-run-labware", tag=RouteTag.LABWARE,
        carries_blockers=True,
        drives_device=True,
    ),
)
