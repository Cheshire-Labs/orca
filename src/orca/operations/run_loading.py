"""Load the labware a run needs: the New-run dialog's load step, and `orca labware load-run`."""

import logging
from collections.abc import Sequence
from dataclasses import dataclass
from typing import ClassVar

from cheshire_drivers.labware_seed import PlateSeedEntry
from cheshire_drivers.liquid_handler_models import TROUGH_WELL_ID
from pydantic import BaseModel

from orca.operations.binding import OperationStep, RestBinding
from orca.operations.error_mapping import answer_for
from orca.operations.labware_models import (
    ClearAllLabwareRequest,
    ClearAllLabwareResponse,
    LabwareMutationResponse,
    RegisterLabwareRequest,
    RegisterLabwareResponse,
    SetWellVolumesRequest,
)
from orca.operator_error import INTERNAL_MESSAGE, ErrorCode
from orca.operations.protocol import OperationError
from orca.operations.run_loading_models import (
    LoadedRunItem,
    LoadRunLabwareRequest,
    LoadRunLabwareResponse,
    NotLoadedRunItem,
    OccupiedRunSpot,
    RunLabwareItem,
)
from orca.runtime.facades.labware_catalog import ILabwareCatalogFacade
from orca.resource_models.labware_catalog_protocol import LabwareNotFound
from orca.runtime.runtime_interface import ISystemRuntime
from orca.runtime.status_models import LabwareSnapshot, ThreadTemplateSnapshot
from orca.state.placement import PlacementState
from orca.operations.run_loading_models import (
    LOAD_RUN_LABWARE_ROUTE,
)

logger = logging.getLogger(__name__)

_VOLUME_REASON = "loaded before a run"


@dataclass(frozen=True)
class LoadSteps:
    """The labware Operations a load runs, each served on its own route too."""

    register: OperationStep[RegisterLabwareRequest, RegisterLabwareResponse]
    set_well_volumes: OperationStep[SetWellVolumesRequest, LabwareMutationResponse]
    clear_all: OperationStep[ClearAllLabwareRequest, ClearAllLabwareResponse]


@dataclass(frozen=True)
class _Workflow:
    """A workflow's threads, and which of them are put down before a run."""

    name: str
    thread_names: frozenset[str]
    needed: dict[str, ThreadTemplateSnapshot]


@dataclass
class _Outcome:
    loaded: list[LoadedRunItem]
    kept: list[LoadedRunItem]
    occupied: list[OccupiedRunSpot]
    not_loaded: list[NotLoadedRunItem]


class LoadRunLabwareOperation:
    """Per thread and per start spot: record a labware on an empty spot and set its volume. A spot that holds
    labware is left as it is and reported, because a labware on the record is a physical object: only the
    operator removes one, by name. A thread with a start list gets one labware on each listed spot."""

    Request: ClassVar[type[BaseModel]] = LOAD_RUN_LABWARE_ROUTE.request
    Response: ClassVar[type[BaseModel]] = LOAD_RUN_LABWARE_ROUTE.response
    binding: ClassVar[RestBinding] = LOAD_RUN_LABWARE_ROUTE.binding

    def __init__(self, *, runtime: ISystemRuntime, catalog: ILabwareCatalogFacade, steps: LoadSteps) -> None:
        self._runtime = runtime
        self._catalog = catalog
        self._steps = steps

    async def run(self, req: LoadRunLabwareRequest) -> LoadRunLabwareResponse:
        workflow = self._workflow(req.workflow_name)
        items = req.items or [RunLabwareItem(thread_template_name=name) for name in workflow.needed]
        cleared: list[str] = []
        if req.clear_all_first:
            cleared = (await self._steps.clear_all.run(ClearAllLabwareRequest())).cleared
        outcome = _Outcome(loaded=[], kept=[], occupied=[], not_loaded=[])
        for item in items:
            name = item.thread_template_name
            try:
                thread = _needed_thread(workflow, name)
                spots = _spots_to_load(thread, item)
            except Exception as exc:
                outcome.not_loaded.append(_not_loaded(exc, name))
                continue
            for spot in spots:
                try:
                    await self._load_at(thread, spot, item, outcome)
                except Exception as exc:
                    outcome.not_loaded.append(_not_loaded(exc, name))
        return LoadRunLabwareResponse(
            cleared=cleared, loaded=outcome.loaded, kept=outcome.kept, occupied=outcome.occupied,
            not_loaded=outcome.not_loaded,
        )

    def _workflow(self, name: str) -> _Workflow:
        registry = self._runtime.registry
        snapshot = next((w for w in registry.list_workflow_templates() if w.name == name), None)
        if snapshot is None:
            raise OperationError.of(ErrorCode.WORKFLOW_NOT_FOUND, f"workflow {name!r} not found", workflow_name=name)
        threads = [t for t in registry.list_thread_templates() if t.workflow_name == name]
        return _Workflow(
            name=name,
            thread_names=frozenset(t.name for t in threads),
            needed={t.name: t for t in threads if t.placed_before_run},
        )

    async def _load_at(
        self, thread: ThreadTemplateSnapshot, spot: str, item: RunLabwareItem, outcome: _Outcome,
    ) -> None:
        """Load one start spot of the thread if it is empty; otherwise report what stands there and change nothing."""
        occupant = _labware_at(spot, await self._runtime.labware.list_all())
        if occupant is None:
            labware_id = await self._load(thread, spot, item.volume_ul)
            outcome.loaded.append(LoadedRunItem(thread_template_name=thread.name, position_id=spot, labware_id=labware_id))
            return
        same_template = occupant.template_name == thread.labware_template_name
        if thread.starts_reuse_existing and same_template:
            outcome.kept.append(LoadedRunItem(thread_template_name=thread.name, position_id=spot, labware_id=occupant.id))
            return
        outcome.occupied.append(OccupiedRunSpot(
            thread_template_name=thread.name, position_id=spot, labware_id=occupant.id, labware_name=occupant.name,
            labware_template_name=occupant.template_name, same_template=same_template,
        ))

    async def _load(self, thread: ThreadTemplateSnapshot, spot: str, volume_ul: float | None) -> str:
        volumes = await self._volumes(thread, volume_ul)
        registered = await self._steps.register.run(RegisterLabwareRequest(
            template_name=thread.labware_template_name, location=spot,
        ))
        if volumes:
            await self._steps.set_well_volumes.run(SetWellVolumesRequest(
                labware_id=registered.labware.id, well_volumes=volumes, reason=_VOLUME_REASON,
            ))
        return registered.labware.id

    async def _volumes(self, thread: ThreadTemplateSnapshot, volume_ul: float | None) -> dict[str, float]:
        """The volume to set in every well, or none when it is the workflow's own figure."""
        declared = thread.initial_state.uniform_volume if thread.initial_state is not None else None
        if volume_ul is None or volume_ul == declared:
            return {}
        return {well: volume_ul for well in await self._wells(thread.labware_type)}

    async def _wells(self, labware_type: str) -> list[str]:
        try:
            entry = await self._catalog.get(labware_type)
        except LabwareNotFound as exc:
            raise OperationError.validation_error(
                f"the labware catalog does not hold {labware_type}, so it takes no volume", labware_type=labware_type,
            ) from exc
        if entry.category in ("trough", "tube"):
            return [TROUGH_WELL_ID]
        if entry.category != "plate":
            raise OperationError.validation_error(
                f"{labware_type} is a {entry.category}; only a plate, a trough or a tube takes a volume",
                labware_type=labware_type,
            )
        wells = [well.identifier for well in PlateSeedEntry.model_validate(entry.geometry).wells]
        if not wells:
            raise OperationError.validation_error(f"the catalog lists no wells for {labware_type}", labware_type=labware_type)
        return wells


def _needed_thread(workflow: _Workflow, name: str) -> ThreadTemplateSnapshot:
    thread = workflow.needed.get(name)
    if thread is not None:
        return thread
    if name in workflow.thread_names:
        raise OperationError.validation_error(
            f"thread {name!r} of workflow {workflow.name!r} is not put down before a run", thread_name=name,
        )
    raise OperationError.of(ErrorCode.THREAD_TEMPLATE_NOT_FOUND, f"workflow {workflow.name!r} has no thread {name!r}", thread_name=name)


def _spots_to_load(thread: ThreadTemplateSnapshot, item: RunLabwareItem) -> Sequence[str]:
    if item.position_id is None:
        return thread.start_position_ids
    if item.position_id not in thread.start_position_ids:
        raise OperationError.validation_error(
            f"thread {thread.name!r} does not start on {item.position_id!r}; its start positions are "
            f"{', '.join(thread.start_position_ids)}",
            thread_name=thread.name, position_id=item.position_id,
        )
    return [item.position_id]


def _labware_at(spot: str, labware: Sequence[LabwareSnapshot]) -> LabwareSnapshot | None:
    """The labware standing on the spot. One a thread only expects there is not on it yet."""
    return next(
        (lw for lw in labware if lw.current_location == spot and lw.placement is not PlacementState.EXPECTED), None,
    )


def _not_loaded(exc: Exception, thread_name: str) -> NotLoadedRunItem:
    failure = _as_operation_error(exc, thread_name)
    return NotLoadedRunItem(thread_template_name=thread_name, code=failure.surface_code(), message=failure.message)


def _as_operation_error(exc: Exception, thread_name: str) -> OperationError:
    known = answer_for(exc)
    if known is not None:
        return known
    logger.exception("loading thread %r before a run failed", thread_name)
    return OperationError(ErrorCode.INTERNAL_ERROR, INTERNAL_MESSAGE)
