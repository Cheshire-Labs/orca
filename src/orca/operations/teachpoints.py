"""Teachpoints on a transporter. Every route but delete needs a built runtime."""

from collections.abc import Collection, Mapping, Sequence
from typing import ClassVar

from cheshire_drivers.plate_side import DEFAULT_GRIPPER_AT, PlateSide
from cheshire_drivers.move_parameters import MoveParameterPatch
from cheshire_drivers.teachpoints import Teachpoint
from pydantic import BaseModel, JsonValue

from orca.operations.binding import RestBinding
from orca.operations.catalog_models import NoContent
from orca.operator_error import ErrorCode, InvalidRequestError, OperatorError
from orca.operations.protocol import OperationError
from orca.operator_error import message_of
from orca.operations.wire_models import TeachpointDTO
from orca.runtime.danger import record_audit
from orca.runtime.facades.teachpoints import DELETE_TEACHPOINT
from orca.runtime.facade_interfaces import IAccessConfigFacade, ITeachpointFacade
from orca.runtime.runtime_interface import ISystemRuntime
from orca.runtime.setup_files import SetupEntryExistsError
from orca.runtime.store_factory import IRuntimeStoreFactory
from orca.runtime.teachpoint_wire import CoordValue, build_teachpoint, coord_type_for, validate_coords
from orca.operations.teachpoint_models import (
    CLEAR_LABWARE_OVERRIDE_ROUTE,
    DELETE_TEACHPOINT_ROUTE,
    GET_TEACHPOINT_ROUTE,
    LIST_TEACHPOINTS_ROUTE,
    SET_LABWARE_OVERRIDE_ROUTE,
    UPDATE_TEACHPOINT_ROUTE,
)
from orca.operations.teachpoint_models import (
    ClearLabwareOverrideRequest,
    DeleteTeachpointRequest,
    GetTeachpointRequest,
    ListTeachpointsRequest,
    SetLabwareOverrideRequest,
    TeachpointListResponse,
    UpdateTeachpointRequest,
)


def validation_error(message: str, device_id: str | None = None, **extras: JsonValue) -> OperationError:
    """`validation_error`, for a teachpoint refused before it reaches storage."""
    if device_id is not None:
        extras["device_id"] = device_id
    return OperationError.of(ErrorCode.VALIDATION_ERROR, message, **extras)


class TeachpointRefusedError(InvalidRequestError, ValueError):
    """A teachpoint that cannot be built as sent: an unknown access config, or fields the teachpoint refuses."""

    code = ErrorCode.VALIDATION_ERROR


def _not_found(message: str, device_id: str) -> OperationError:
    return OperationError.of(
        ErrorCode.TEACHPOINT_NOT_FOUND, message, device_id=device_id,
    )


def _no_such_teachpoint(device_id: str, name: str) -> OperationError:
    return _not_found(f"Teachpoint {name!r} not found for device {device_id!r}", device_id)


def already_exists(exc: SetupEntryExistsError, device_id: str) -> OperationError:
    """409 `already_exists` for a taken teachpoint name."""
    return OperationError.of(
        ErrorCode.ALREADY_EXISTS, str(exc), device_id=device_id,
    )


async def build_from_wire(
    access_configs: IAccessConfigFacade,
    *,
    position_id: str,
    coord_type: str,
    coords: Mapping[str, CoordValue],
    access_config_name: str | None,
    gateway: str | None,
    orientation: str | None,
    by_labware: Mapping[str, MoveParameterPatch] | None = None,
    gripper_at: PlateSide | None = None,
    site: str | None = None,
) -> Teachpoint:
    """Look up the access config by name, then build. ``gripper_at`` left out is COLUMN_1. Raises TeachpointRefusedError."""
    access = None
    if access_config_name is not None:
        access = await access_configs.get(access_config_name)
        if access is None:
            raise TeachpointRefusedError(f"AccessConfig {access_config_name!r} not found; create it first")
    try:
        return build_teachpoint(
            coord_type=coord_type,
            position_id=position_id,
            coords=coords,
            access=access,
            orientation=orientation,
            gateway=gateway,
            by_labware=by_labware,
            gripper_at=DEFAULT_GRIPPER_AT if gripper_at is None else gripper_at,
            site=site,
        )
    except OperatorError:
        raise
    except ValueError as exc:
        # The teachpoint model checks the caller's fields, and it lives in cheshire-drivers, so it raises ValueError.
        raise TeachpointRefusedError(message_of(exc)) from exc


class GripperAtOnAWaypointError(InvalidRequestError, ValueError):
    code = ErrorCode.VALIDATION_ERROR

    def __init__(self, names: Sequence[str]) -> None:
        super().__init__(
            f"{', '.join(repr(name) for name in names)} reach no site, so they are waypoints, and a waypoint has no "
            "gripper_at. Leave gripper_at out, or name the site the teachpoint reaches with site."
        )


async def refuse_a_gripper_at_on_a_waypoint(
    teachpoints: ITeachpointFacade, device_id: str, written: Sequence[Teachpoint], stated: Collection[str],
) -> None:
    """Raises GripperAtOnAWaypointError when a teachpoint in ``stated``, the ones whose write named a gripper_at,
    reaches no site once ``written`` is saved."""
    named = sorted((await teachpoints.waypoints(device_id, written)) & set(stated))
    if named:
        raise GripperAtOnAWaypointError(named)


async def dtos_of(teachpoints: ITeachpointFacade, device_id: str, values: Sequence[Teachpoint]) -> list[TeachpointDTO]:
    """The wire rows for ``values``, a waypoint's with no gripper_at."""
    waypoints = await teachpoints.waypoints(device_id)
    return [TeachpointDTO.from_value(device_id, tp, waypoint=tp.position_id in waypoints) for tp in values]


class ListTeachpointsOperation:
    Request: ClassVar[type[BaseModel]] = LIST_TEACHPOINTS_ROUTE.request
    Response: ClassVar[type[BaseModel]] = LIST_TEACHPOINTS_ROUTE.response
    binding: ClassVar[RestBinding] = LIST_TEACHPOINTS_ROUTE.binding

    def __init__(self, *, runtime: ISystemRuntime) -> None:
        self._teachpoints: ITeachpointFacade = runtime.teachpoints

    async def run(self, req: ListTeachpointsRequest) -> TeachpointListResponse:
        if req.device_id is None:
            rows = await self._teachpoints.list_all()
            dtos: list[TeachpointDTO] = []
            for device_id in dict.fromkeys(d for d, _tp in rows):
                dtos.extend(await dtos_of(self._teachpoints, device_id, [tp for d, tp in rows if d == device_id]))
            return TeachpointListResponse(dtos)
        teachpoints = await self._teachpoints.list(req.device_id)
        return TeachpointListResponse(await dtos_of(self._teachpoints, req.device_id, teachpoints))


class GetTeachpointOperation:
    Request: ClassVar[type[BaseModel]] = GET_TEACHPOINT_ROUTE.request
    Response: ClassVar[type[BaseModel]] = GET_TEACHPOINT_ROUTE.response
    binding: ClassVar[RestBinding] = GET_TEACHPOINT_ROUTE.binding

    def __init__(self, *, runtime: ISystemRuntime) -> None:
        self._teachpoints = runtime.teachpoints

    async def run(self, req: GetTeachpointRequest) -> TeachpointDTO:
        teachpoint = await self._teachpoints.get(req.device_id, req.name)
        if teachpoint is None:
            raise _no_such_teachpoint(req.device_id, req.name)
        [dto] = await dtos_of(self._teachpoints, req.device_id, [teachpoint])
        return dto


class UpdateTeachpointOperation:
    """Replace the coords. The other fields change only when their update_ flag is set."""

    Request: ClassVar[type[BaseModel]] = UPDATE_TEACHPOINT_ROUTE.request
    Response: ClassVar[type[BaseModel]] = UPDATE_TEACHPOINT_ROUTE.response
    binding: ClassVar[RestBinding] = UPDATE_TEACHPOINT_ROUTE.binding

    def __init__(self, *, runtime: ISystemRuntime, access_configs: IAccessConfigFacade) -> None:
        self._teachpoints = runtime.teachpoints
        self._access_configs = access_configs

    async def run(self, req: UpdateTeachpointRequest) -> TeachpointDTO:
        existing = await self._teachpoints.get(req.device_id, req.name)
        if existing is None:
            raise _no_such_teachpoint(req.device_id, req.name)
        coord_type = coord_type_for(existing)
        validate_coords(coord_type, req.coords)
        teachpoint = await build_from_wire(
            self._access_configs,
            position_id=req.name,
            coord_type=coord_type,
            coords=req.coords,
            access_config_name=(
                req.access_config_name if req.update_access_config else existing.access_config_name
            ),
            gateway=req.gateway if req.update_gateway else existing.gateway,
            orientation=req.orientation if req.update_orientation else existing.orientation,
            by_labware=existing.by_labware,
            gripper_at=req.gripper_at if req.update_gripper_at else existing.gripper_at,
            site=req.site if req.update_site else existing.site,
        )
        stated = [teachpoint.position_id] if req.update_gripper_at else []
        await refuse_a_gripper_at_on_a_waypoint(self._teachpoints, req.device_id, [teachpoint], stated)
        await self._teachpoints.update(req.device_id, teachpoint, reason=req.reason, confirm=True)
        [dto] = await dtos_of(self._teachpoints, req.device_id, [teachpoint])
        return dto


class SetLabwareOverrideOperation:
    """Make one labware an exception at this one position."""

    Request: ClassVar[type[BaseModel]] = SET_LABWARE_OVERRIDE_ROUTE.request
    Response: ClassVar[type[BaseModel]] = SET_LABWARE_OVERRIDE_ROUTE.response
    binding: ClassVar[RestBinding] = SET_LABWARE_OVERRIDE_ROUTE.binding

    def __init__(self, *, runtime: ISystemRuntime) -> None:
        self._teachpoints = runtime.teachpoints

    async def run(self, req: SetLabwareOverrideRequest) -> TeachpointDTO:
        teachpoint = await self._teachpoints.apply_labware_override(
            req.device_id, req.name, req.labware_type,
            req.set, req.clear, reason=req.reason, confirm=True,
        )
        [dto] = await dtos_of(self._teachpoints, req.device_id, [teachpoint])
        return dto


class ClearLabwareOverrideOperation:
    """Hand this labware back to how the position handles everything else."""

    Request: ClassVar[type[BaseModel]] = CLEAR_LABWARE_OVERRIDE_ROUTE.request
    Response: ClassVar[type[BaseModel]] = CLEAR_LABWARE_OVERRIDE_ROUTE.response
    binding: ClassVar[RestBinding] = CLEAR_LABWARE_OVERRIDE_ROUTE.binding

    def __init__(self, *, runtime: ISystemRuntime) -> None:
        self._teachpoints = runtime.teachpoints

    async def run(self, req: ClearLabwareOverrideRequest) -> NoContent:
        dropped = await self._teachpoints.clear_labware_override(
            req.device_id, req.name, req.labware_type, reason=req.reason, confirm=True,
        )
        if not dropped:
            raise _not_found(
                f"Teachpoint {req.name!r} on device {req.device_id!r} has no "
                f"override for labware {req.labware_type!r}",
                req.device_id,
            )
        return NoContent()


class DeleteTeachpointOperation:
    """Works with no built runtime, because a teachpoint under an unknown name breaks the build."""

    Request: ClassVar[type[BaseModel]] = DELETE_TEACHPOINT_ROUTE.request
    Response: ClassVar[type[BaseModel]] = DELETE_TEACHPOINT_ROUTE.response
    binding: ClassVar[RestBinding] = DELETE_TEACHPOINT_ROUTE.binding

    def __init__(
        self, *, runtime: ISystemRuntime | None, setup_stores: IRuntimeStoreFactory,
    ) -> None:
        self._runtime = runtime
        self._setup_stores = setup_stores

    async def run(self, req: DeleteTeachpointRequest) -> NoContent:
        if self._runtime is not None:
            deleted = await self._runtime.teachpoints.delete(
                req.device_id, req.name, reason=req.reason, confirm=True,
            )
        else:
            deleted = await self._delete_from_the_file(req)
        if not deleted:
            raise _no_such_teachpoint(req.device_id, req.name)
        return NoContent()

    async def _delete_from_the_file(self, req: DeleteTeachpointRequest) -> bool:
        deleted = await self._setup_stores.teachpoints(req.device_id).delete(req.name)
        if deleted:
            # The facade is not there to audit this delete.
            record_audit(
                DELETE_TEACHPOINT, req.reason,
                {"device_id": req.device_id, "position_id": req.name},
            )
        return deleted


TEACHPOINT_RUNTIME_OPERATIONS = (
    SetLabwareOverrideOperation,
    ClearLabwareOverrideOperation,
    ListTeachpointsOperation,
    GetTeachpointOperation,
)
