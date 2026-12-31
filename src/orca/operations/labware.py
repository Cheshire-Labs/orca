from orca.operations.labware_models import (
    CLEAR_ALL_LABWARE_ROUTE,
    CLEAR_LABWARE_CARRY_OVERRIDE_ROUTE,
    CLEAR_SUBMISSION_LABWARE_ROUTE,
    CONFIRM_TIP_STATE_ROUTE,
    CONFIRM_WELL_VOLUMES_ROUTE,
    DISCHARGE_LABWARE_ROUTE,
    EDIT_LABWARE_BARCODE_ROUTE,
    EDIT_LABWARE_LOCATION_ROUTE,
    MOVE_LABWARE_ROUTE,
    GET_LABWARE_BY_BARCODE_ROUTE,
    GET_LABWARE_BY_ID_ROUTE,
    GET_LABWARE_JOURNEY_ROUTE,
    LIST_LABWARE_ROUTE,
    MARK_TIPS_USED_ROUTE,
    REGISTER_LABWARE_ROUTE,
    RELEASE_MOVER_HOLD_ROUTE,
    RESET_LABWARE_LOCATION_ROUTE,
    RESOLVE_CONTENTS_ROUTE,
    SET_LABWARE_CARRY_OVERRIDE_ROUTE,
    SET_TIP_STATE_ROUTE,
    SET_WELL_VOLUMES_ROUTE,
)
"""Labware Operations.

Single-target Operations; no Scope dispatch needed (labware identity
is a primary key, not a position in a runtime tree).
"""

from orca.operations.binding import RestBinding
from typing import ClassVar, Protocol
from cheshire_drivers.move_parameters import MoveParameterPatch, NoJawWidthForThisGrip
from pydantic import BaseModel
from orca.operator_error import ErrorCode
from orca.resource_models.labware_catalog_protocol import LabwareNotFound
from orca.operations.protocol import OperationError, confirm_refused
from orca.state.confirm_refusals import ConfirmRefusedError
from orca.state.records import TrackingSource
from orca.state.ops_store import OpsHistorySearchQuery
from orca.runtime.facade_interfaces import (
    ClearSubmissionResult,
)
from orca.runtime.runtime_interface import (
    ISystemRuntime,
)
from orca.runtime.errors import LabwareTemplateNotFoundError
from orca.system.reservation_manager.errors import NoRouteError
from orca.operations.labware_models import (
    CarryOverrideResponse,
    ClearAllLabwareRequest,
    ClearAllLabwareResponse,
    ClearLabwareCarryOverrideRequest,
    ClearSubmissionLabwareRequest,
    ClearSubmissionLabwareResponse,
    ConfirmTipStateRequest,
    ConfirmWellVolumesRequest,
    ContentsLayerModel,
    DischargeLabwareRequest,
    DischargeLabwareResponse,
    EditLabwareBarcodeRequest,
    EditLabwareLocationRequest,
    MoveLabwareRequest,
    MoveLabwareResponse,
    GetLabwareByBarcodeRequest,
    GetLabwareByIdRequest,
    GetLabwareJourneyRequest,
    GetLabwareJourneyResponse,
    GetLabwareResponse,
    JourneyAction,
    JourneyMove,
    LabwareSnapshotModel,
    ListLabwareRequest,
    ListLabwareResponse,
    MarkTipsUsedRequest,
    MarkTipsUsedResponse,
    RegisterLabwareRequest,
    RegisterLabwareResponse,
    ReleaseMoverHoldRequest,
    ReleaseMoverHoldResponse,
    ResetLabwareLocationRequest,
    ResolveContentsRequest,
    ResolveContentsResponse,
    SetLabwareCarryOverrideRequest,
    SetTipStateRequest,
    SetWellVolumesRequest,
    LabwareMutationResponse,
)


# -- Wire models -------------------------------------------------------------


class GetLabwareByIdOperation:
    Request: ClassVar[type[BaseModel]] = GET_LABWARE_BY_ID_ROUTE.request
    Response: ClassVar[type[BaseModel]] = GET_LABWARE_BY_ID_ROUTE.response
    binding: ClassVar[RestBinding] = GET_LABWARE_BY_ID_ROUTE.binding

    def __init__(self, runtime: ISystemRuntime):
        self._runtime = runtime

    async def run(self, req: GetLabwareByIdRequest) -> GetLabwareResponse:
        snap = await self._runtime.labware.get_by_id(req.labware_id)
        return GetLabwareResponse(labware=LabwareSnapshotModel.from_dc(snap))


class GetLabwareByBarcodeOperation:
    Request: ClassVar[type[BaseModel]] = GET_LABWARE_BY_BARCODE_ROUTE.request
    Response: ClassVar[type[BaseModel]] = GET_LABWARE_BY_BARCODE_ROUTE.response
    binding: ClassVar[RestBinding] = GET_LABWARE_BY_BARCODE_ROUTE.binding

    def __init__(self, runtime: ISystemRuntime):
        self._runtime = runtime

    async def run(self, req: GetLabwareByBarcodeRequest) -> GetLabwareResponse:
        snap = await self._runtime.labware.get_by_barcode(req.barcode)
        return GetLabwareResponse(labware=LabwareSnapshotModel.from_dc(snap))


# -- ListLabware -------------------------------------------------------------


class ListLabwareOperation:
    Request: ClassVar[type[BaseModel]] = LIST_LABWARE_ROUTE.request
    Response: ClassVar[type[BaseModel]] = LIST_LABWARE_ROUTE.response
    binding: ClassVar[RestBinding] = LIST_LABWARE_ROUTE.binding

    def __init__(self, runtime: ISystemRuntime):
        self._runtime = runtime

    async def run(self, req: ListLabwareRequest) -> ListLabwareResponse:
        del req
        snaps = await self._runtime.labware.list_all()
        return ListLabwareResponse(
            labware=[LabwareSnapshotModel.from_dc(s) for s in snaps],
        )


# -- EditLabwareLocation ----------------------------------------------------


class EditLabwareLocationOperation:
    Request: ClassVar[type[BaseModel]] = EDIT_LABWARE_LOCATION_ROUTE.request
    Response: ClassVar[type[BaseModel]] = EDIT_LABWARE_LOCATION_ROUTE.response
    binding: ClassVar[RestBinding] = EDIT_LABWARE_LOCATION_ROUTE.binding

    def __init__(self, runtime: ISystemRuntime):
        self._runtime = runtime

    async def run(self, req: EditLabwareLocationRequest) -> LabwareMutationResponse:
        await self._runtime.labware.edit_location(
            req.labware_id, req.location,
            turned=req.turned, held_by=req.held_by, reason=req.reason, confirm=True,
        )
        return LabwareMutationResponse(labware_id=req.labware_id)


# -- MoveLabware ------------------------------------------------------------


class MoveLabwareOperation:
    """Move labware along the route graph. A refusal moves nothing; a failed hop says where the labware stopped."""

    Request: ClassVar[type[BaseModel]] = MOVE_LABWARE_ROUTE.request
    Response: ClassVar[type[BaseModel]] = MOVE_LABWARE_ROUTE.response
    binding: ClassVar[RestBinding] = MOVE_LABWARE_ROUTE.binding

    def __init__(self, runtime: ISystemRuntime):
        self._runtime = runtime

    async def run(self, req: MoveLabwareRequest) -> MoveLabwareResponse:
        try:
            result = await self._runtime.labware.move(
                req.labware_id, req.location, turned=req.turned, reason=req.reason, confirm=True,
            )
        except NoRouteError as exc:
            raise OperationError.of(ErrorCode.NO_ROUTE, str(exc), location=req.location) from exc
        except NoJawWidthForThisGrip as exc:
            raise OperationError.validation_error(str(exc)) from exc
        return MoveLabwareResponse(labware_id=req.labware_id, path=list(result.path), movers=list(result.movers))


# -- EditLabwareBarcode -----------------------------------------------------


class EditLabwareBarcodeOperation:
    Request: ClassVar[type[BaseModel]] = EDIT_LABWARE_BARCODE_ROUTE.request
    Response: ClassVar[type[BaseModel]] = EDIT_LABWARE_BARCODE_ROUTE.response
    binding: ClassVar[RestBinding] = EDIT_LABWARE_BARCODE_ROUTE.binding

    def __init__(self, runtime: ISystemRuntime):
        self._runtime = runtime

    async def run(self, req: EditLabwareBarcodeRequest) -> LabwareMutationResponse:
        await self._runtime.labware.edit_barcode(
            req.labware_id, req.new_barcode,
            reason=req.reason, confirm=True,
        )
        return LabwareMutationResponse(labware_id=req.labware_id)


# -- Carry override (layer four) --------------------------------------------


class SetLabwareCarryOverrideOperation:
    Request: ClassVar[type[BaseModel]] = SET_LABWARE_CARRY_OVERRIDE_ROUTE.request
    Response: ClassVar[type[BaseModel]] = SET_LABWARE_CARRY_OVERRIDE_ROUTE.response
    binding: ClassVar[RestBinding] = SET_LABWARE_CARRY_OVERRIDE_ROUTE.binding

    def __init__(self, runtime: ISystemRuntime):
        self._runtime = runtime

    async def run(
        self, req: SetLabwareCarryOverrideRequest,
    ) -> CarryOverrideResponse:
        named = req.set.model_dump(exclude_none=True)
        if not named and not req.clear:
            raise OperationError.validation_error(
                "name at least one field to set, or one to clear",
            )
        patch = await self._runtime.labware.set_carry_override(
            req.labware_id, req.set, req.clear, reason=req.reason, confirm=True,
        )
        return CarryOverrideResponse(
            labware_id=req.labware_id, carry_override=patch,
        )


class ClearLabwareCarryOverrideOperation:
    Request: ClassVar[type[BaseModel]] = CLEAR_LABWARE_CARRY_OVERRIDE_ROUTE.request
    Response: ClassVar[type[BaseModel]] = CLEAR_LABWARE_CARRY_OVERRIDE_ROUTE.response
    binding: ClassVar[RestBinding] = CLEAR_LABWARE_CARRY_OVERRIDE_ROUTE.binding

    def __init__(self, runtime: ISystemRuntime):
        self._runtime = runtime

    async def run(
        self, req: ClearLabwareCarryOverrideRequest,
    ) -> CarryOverrideResponse:
        await self._runtime.labware.clear_carry_override(
            req.labware_id, reason=req.reason, confirm=True,
        )
        return CarryOverrideResponse(
            labware_id=req.labware_id, carry_override=MoveParameterPatch(),
        )


# -- ResetLabwareLocation ---------------------------------------------------


class ResetLabwareLocationOperation:
    Request: ClassVar[type[BaseModel]] = RESET_LABWARE_LOCATION_ROUTE.request
    Response: ClassVar[type[BaseModel]] = RESET_LABWARE_LOCATION_ROUTE.response
    binding: ClassVar[RestBinding] = RESET_LABWARE_LOCATION_ROUTE.binding

    def __init__(self, runtime: ISystemRuntime):
        self._runtime = runtime

    async def run(self, req: ResetLabwareLocationRequest) -> LabwareMutationResponse:
        await self._runtime.labware.reset_location(
            req.labware_id, req.location,
            turned=req.turned, held_by=req.held_by, reason=req.reason, confirm=True,
        )
        return LabwareMutationResponse(labware_id=req.labware_id)


# -- RegisterLabware --------------------------------------------------------


class RegisterLabwareOperation:
    Request: ClassVar[type[BaseModel]] = REGISTER_LABWARE_ROUTE.request
    Response: ClassVar[type[BaseModel]] = REGISTER_LABWARE_ROUTE.response
    binding: ClassVar[RestBinding] = REGISTER_LABWARE_ROUTE.binding

    def __init__(self, runtime: ISystemRuntime):
        self._runtime = runtime

    async def run(self, req: RegisterLabwareRequest) -> RegisterLabwareResponse:
        try:
            snap = await self._runtime.labware.register(
                req.template_name, labware_type=req.labware_type,
                barcode=req.barcode, location=req.location,
                turned=req.turned, held_by=req.held_by, reason=req.reason, confirm=True,
            )
        except (LabwareTemplateNotFoundError, LabwareNotFound) as exc:
            code, missing = (
                (ErrorCode.LABWARE_TEMPLATE_NOT_FOUND, f"template {req.template_name!r}")
                if req.template_name is not None
                else (ErrorCode.LABWARE_TYPE_NOT_FOUND, f"catalog labware type {req.labware_type!r}")
            )
            raise OperationError.of(
                code, f"{missing} not found",
                template_name=req.template_name, labware_type=req.labware_type,
            ) from exc
        return RegisterLabwareResponse(
            labware=LabwareSnapshotModel.from_dc(snap),
            adopted_thread_id=self._thread_carrying(snap.id),
        )

    def _thread_carrying(self, labware_id: str) -> str | None:
        """A freshly made labware has a new id, so only an adopted one is carried.

        Reads thread ids, never snapshots: a snapshot of a sibling thread whose
        position was dropped (aborted while waiting) raises, and must not hide
        the thread that took this labware.
        """
        for execution in self._runtime.iter_executions():
            workflow = execution.executing_workflow
            if workflow is None:
                continue
            for thread in workflow.threads:
                if thread.id == labware_id:
                    return thread.id
        return None


# -- Get/SetWellVolumes (operator volume CRUD) ------------------------------


class SetWellVolumesOperation:
    Request: ClassVar[type[BaseModel]] = SET_WELL_VOLUMES_ROUTE.request
    Response: ClassVar[type[BaseModel]] = SET_WELL_VOLUMES_ROUTE.response
    binding: ClassVar[RestBinding] = SET_WELL_VOLUMES_ROUTE.binding

    def __init__(self, runtime: ISystemRuntime):
        self._runtime = runtime

    async def run(self, req: SetWellVolumesRequest) -> LabwareMutationResponse:
        await self._runtime.labware.set_well_volumes(
            req.labware_id, dict(req.well_volumes),
            reason=req.reason, confirm=True,
        )
        return LabwareMutationResponse(labware_id=req.labware_id)


# -- ResolveContents (the canonical "what does it hold" read) ---------------


class ResolveContentsOperation:
    Request: ClassVar[type[BaseModel]] = RESOLVE_CONTENTS_ROUTE.request
    Response: ClassVar[type[BaseModel]] = RESOLVE_CONTENTS_ROUTE.response
    binding: ClassVar[RestBinding] = RESOLVE_CONTENTS_ROUTE.binding

    def __init__(self, runtime: ISystemRuntime):
        self._runtime = runtime

    async def run(self, req: ResolveContentsRequest) -> ResolveContentsResponse:
        resolved = await self._runtime.labware.resolve_contents(req.labware_id)
        return ResolveContentsResponse(
            labware_id=resolved.labware_id,
            labware_name=resolved.labware_name,
            provenance=resolved.provenance,
            source=resolved.source,
            tip_positions_present=resolved.tip_positions_present,
            tip_count=resolved.tip_count,
            volumes=resolved.volumes,
            layers=[
                ContentsLayerModel(
                    layer=layer.layer, tip_count=layer.tip_count,
                    agrees=layer.agrees, note=layer.note,
                )
                for layer in resolved.layers
            ],
        )


# -- MarkTipsUsed (advance past positions that are actually empty) ----------


class MarkTipsUsedOperation:
    Request: ClassVar[type[BaseModel]] = MARK_TIPS_USED_ROUTE.request
    Response: ClassVar[type[BaseModel]] = MARK_TIPS_USED_ROUTE.response
    binding: ClassVar[RestBinding] = MARK_TIPS_USED_ROUTE.binding

    def __init__(self, runtime: ISystemRuntime):
        self._runtime = runtime

    async def run(self, req: MarkTipsUsedRequest) -> MarkTipsUsedResponse:
        remaining = await self._runtime.labware.mark_tips_used(
            req.labware_id, req.positions, reason=req.reason, confirm=True,
        )
        return MarkTipsUsedResponse(
            labware_id=req.labware_id, tip_positions_present=remaining,
        )


# -- Get/Set/ConfirmTipState (operator tip CRUD) ----------------------------


class SetTipStateOperation:
    Request: ClassVar[type[BaseModel]] = SET_TIP_STATE_ROUTE.request
    Response: ClassVar[type[BaseModel]] = SET_TIP_STATE_ROUTE.response
    binding: ClassVar[RestBinding] = SET_TIP_STATE_ROUTE.binding

    def __init__(self, runtime: ISystemRuntime):
        self._runtime = runtime

    async def run(self, req: SetTipStateRequest) -> LabwareMutationResponse:
        await self._runtime.labware.set_tip_state(
            req.labware_id, list(req.tip_positions_present),
            reason=req.reason, confirm=True,
        )
        return LabwareMutationResponse(labware_id=req.labware_id)


class ConfirmWellVolumesOperation:
    Request: ClassVar[type[BaseModel]] = CONFIRM_WELL_VOLUMES_ROUTE.request
    Response: ClassVar[type[BaseModel]] = CONFIRM_WELL_VOLUMES_ROUTE.response
    binding: ClassVar[RestBinding] = CONFIRM_WELL_VOLUMES_ROUTE.binding

    def __init__(self, runtime: ISystemRuntime):
        self._runtime = runtime

    async def run(self, req: ConfirmWellVolumesRequest) -> LabwareMutationResponse:
        try:
            await self._runtime.labware.confirm_well_volumes(
                req.labware_id, reason=req.reason, confirm=True,
            )
        except ConfirmRefusedError as exc:
            raise confirm_refused(exc, labware_id=req.labware_id) from exc
        return LabwareMutationResponse(labware_id=req.labware_id)


class ConfirmTipStateOperation:
    Request: ClassVar[type[BaseModel]] = CONFIRM_TIP_STATE_ROUTE.request
    Response: ClassVar[type[BaseModel]] = CONFIRM_TIP_STATE_ROUTE.response
    binding: ClassVar[RestBinding] = CONFIRM_TIP_STATE_ROUTE.binding

    def __init__(self, runtime: ISystemRuntime):
        self._runtime = runtime

    async def run(self, req: ConfirmTipStateRequest) -> LabwareMutationResponse:
        try:
            await self._runtime.labware.confirm_tip_state(
                req.labware_id, reason=req.reason, confirm=True,
            )
        except ConfirmRefusedError as exc:
            raise confirm_refused(exc, labware_id=req.labware_id) from exc
        return LabwareMutationResponse(labware_id=req.labware_id)


# -- GetLabwareJourneyOperation ---------------------------------------------
#
# One labware's moves and the operations done to it, oldest first. `kinds`
# ["move"] is its location history alone.


_VALID_JOURNEY_KINDS: frozenset[str] = frozenset({"move", "action"})


class GetLabwareJourneyOperation:
    Request: ClassVar[type[BaseModel]] = GET_LABWARE_JOURNEY_ROUTE.request
    Response: ClassVar[type[BaseModel]] = GET_LABWARE_JOURNEY_ROUTE.response
    binding: ClassVar[RestBinding] = GET_LABWARE_JOURNEY_ROUTE.binding

    def __init__(self, runtime: ISystemRuntime):
        self._runtime = runtime

    async def run(
        self, req: GetLabwareJourneyRequest,
    ) -> GetLabwareJourneyResponse:
        include_moves = req.kinds is None or "move" in req.kinds
        include_actions = req.kinds is None or "action" in req.kinds

        snap = await self._runtime.labware.get_by_id(req.labware_id)

        # ops_history records carry labware *name* on
        # ``OperationRecord.affected_labware`` -- orca-core's
        # location-action observers populate the list from
        # ``LabwareInstance.name``, not ``.id``. The request param is the
        # labware id (UUID), so the search filter and the per-op
        # affected-labware match must both speak NAME, not id.
        labware_name = snap.name

        moves = (
            await self._runtime.labware.get_history(req.labware_id)
            if include_moves else []
        )

        action_hits = []
        if include_actions:
            query = OpsHistorySearchQuery(labware_name=labware_name)
            hits = await self._runtime.ops_history.search(query)
            for eid, record in hits:
                for op in record.operations:
                    if labware_name not in op.affected_labware:
                        continue
                    if (
                        not req.include_driver_snapshots
                        and op.source is TrackingSource.DRIVER_OBSERVED
                    ):
                        continue
                    action_hits.append((eid, record, op))

        # Merge by ``(timestamp, kind_priority)`` so a move at t=N
        # appears before an action at t=N (priority 0 < 1) -- physical
        # reality says arrival precedes operation.
        timestamped: list[tuple[float, int, JourneyMove | JourneyAction]] = []
        for move in moves:
            timestamped.append((
                move.timestamp, 0,
                JourneyMove(
                    sequence=move.sequence,
                    position_id=move.position_id,
                    timestamp=move.timestamp,
                ),
            ))
        for eid, record, op in action_hits:
            timestamped.append((op.timestamp, 1, JourneyAction(
                source=op.source.value,
                timestamp=op.timestamp,
                device_name=op.device_name,
                operation=op.operation.value,
                details=op.details,
                execution_id=eid,
                thread_id=op.thread_id,
                action_id=op.action_id,
                method_id=record.method_id,
            )))
        timestamped.sort(key=lambda item: (item[0], item[1]))
        entries = [item[2] for item in timestamped]
        return GetLabwareJourneyResponse(
            labware_id=req.labware_id, entries=entries,
        )


# -- Operator clear Operations -------------------------------------------
#
# All three Operations refuse when an active execution would conflict (raised
# as ``ActiveExecutionRefusedError``, 409 ``active_executions_exist``, with extras naming
# the offender). Operator passes ``force=True`` to override.


class ClearSubmissionLabwareOperation:
    """Clear non-reuse-bound labware tied to a submission."""

    Request: ClassVar[type[BaseModel]] = CLEAR_SUBMISSION_LABWARE_ROUTE.request
    Response: ClassVar[type[BaseModel]] = CLEAR_SUBMISSION_LABWARE_ROUTE.response
    binding: ClassVar[RestBinding] = CLEAR_SUBMISSION_LABWARE_ROUTE.binding

    def __init__(self, runtime: ISystemRuntime):
        self._runtime = runtime

    async def run(
        self, req: ClearSubmissionLabwareRequest,
    ) -> ClearSubmissionLabwareResponse:
        result: ClearSubmissionResult = (
            await self._runtime.labware.clear_submission_labware(
                req.submission_id, force=req.force, reason=req.reason, confirm=True,
            )
        )
        return ClearSubmissionLabwareResponse(
            cleared=list(result.cleared),
            preserved_reuse_bound=list(result.preserved_reuse_bound),
        )


class ReleaseMoverHoldOperation:
    """Free one mover the record says is holding a labware."""

    Request: ClassVar[type[BaseModel]] = RELEASE_MOVER_HOLD_ROUTE.request
    Response: ClassVar[type[BaseModel]] = RELEASE_MOVER_HOLD_ROUTE.response
    binding: ClassVar[RestBinding] = RELEASE_MOVER_HOLD_ROUTE.binding

    def __init__(self, runtime: ISystemRuntime):
        self._runtime = runtime

    async def run(
        self, req: ReleaseMoverHoldRequest,
    ) -> ReleaseMoverHoldResponse:
        result = await self._runtime.labware.release_mover_hold(
            req.device_id, req.to_location,
            force=req.force, turned=req.turned, reason=req.reason, confirm=True,
        )
        return ReleaseMoverHoldResponse(
            mover_name=result.mover_name,
            labware_id=result.labware_id,
            labware_name=result.labware_name,
            released_to=result.released_to,
            discharged=result.discharged,
        )


class DischargeLabwareOperation:
    """Remove a single labware instance from runtime state."""

    Request: ClassVar[type[BaseModel]] = DISCHARGE_LABWARE_ROUTE.request
    Response: ClassVar[type[BaseModel]] = DISCHARGE_LABWARE_ROUTE.response
    binding: ClassVar[RestBinding] = DISCHARGE_LABWARE_ROUTE.binding

    def __init__(self, runtime: ISystemRuntime):
        self._runtime = runtime

    async def run(
        self, req: DischargeLabwareRequest,
    ) -> DischargeLabwareResponse:
        await self._runtime.labware.discharge_labware(
            req.labware_id, force=req.force, reason=req.reason, confirm=True,
        )
        return DischargeLabwareResponse(labware_id=req.labware_id)


class IClearsAllLabware(Protocol):
    """Anything that clears every labware: the runtime holder, or a runtime's labware facade."""

    async def clear_all_labware(
        self, *, force: bool = False, reason: str | None = None, confirm: bool = False,
    ) -> list[str]: ...


class ClearAllLabwareOperation:
    """Take every plate off the lab, whether or not a runtime is built."""

    Request: ClassVar[type[BaseModel]] = CLEAR_ALL_LABWARE_ROUTE.request
    Response: ClassVar[type[BaseModel]] = CLEAR_ALL_LABWARE_ROUTE.response
    binding: ClassVar[RestBinding] = CLEAR_ALL_LABWARE_ROUTE.binding

    def __init__(self, labware: IClearsAllLabware):
        self._labware = labware

    async def run(
        self, req: ClearAllLabwareRequest,
    ) -> ClearAllLabwareResponse:
        cleared = await self._labware.clear_all_labware(
            force=req.force, reason=req.reason, confirm=True,
        )
        return ClearAllLabwareResponse(cleared=list(cleared))


LABWARE_OPERATIONS = (
    GetLabwareByIdOperation,
    GetLabwareByBarcodeOperation,
    ListLabwareOperation,
    EditLabwareLocationOperation,
    MoveLabwareOperation,
    EditLabwareBarcodeOperation,
    SetLabwareCarryOverrideOperation,
    ClearLabwareCarryOverrideOperation,
    ResetLabwareLocationOperation,
    RegisterLabwareOperation,
    SetWellVolumesOperation,
    ResolveContentsOperation,
    MarkTipsUsedOperation,
    SetTipStateOperation,
    ConfirmWellVolumesOperation,
    ConfirmTipStateOperation,
    GetLabwareJourneyOperation,
    ClearSubmissionLabwareOperation,
    ReleaseMoverHoldOperation,
    DischargeLabwareOperation,
)
