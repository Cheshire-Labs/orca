"""TeachpointFacade: the external CRUD surface over per-transporter
`ITeachpointStore` instances.

REST routes through `runtime.teachpoints.<method>(device_id, ...)`
rather than against any standalone repository class. The facade looks
up the transporter on the System graph and delegates to its bound
`teachpoint_store` -- the same store the runtime resolves against at
dispatch time. There is exactly one teachpoint registry per
(device, deployment) at any moment.

Reads pass through. A write asks the system map whether the teachpoint
reaches a site: a waypoint is saved with no `gripper_at`, and an add or
update that would give one mover a second teachpoint with the same
`gripper_at` and elbow side at one site is refused.

`KeyError` from `get_transporter` (unknown device_id) propagates so
REST can translate to 404.
"""

from typing import List, Protocol, Sequence, Tuple, runtime_checkable

from cheshire_drivers.move_parameters import MoveParameterField, MoveParameterPatch

from orca.resource_models.move_parameters import reject_contradiction
from cheshire_drivers.teachpoints import Teachpoint

from orca.resource_models.transporter import Transporter
from orca.system.system_map import SystemMap
from orca.runtime.danger import ActionDescriptor, DangerLevel, action_descriptor, dangerous
from orca.device_commands.exceptions import DeviceUnknownError
from orca.operator_error import ErrorCode, InvalidRequestError, OperatorError
from orca.runtime.errors import NotATransporterError, TeachpointNotFoundError
from orca.resource_models.store_interfaces import ITeachpointStore
from orca.runtime.facade_interfaces import ITeachpointFacade


class TeachpointGripTakenError(InvalidRequestError, ValueError):
    """A write would give a mover a second teachpoint with the same gripper_at and elbow side at one site."""

    code = ErrorCode.VALIDATION_ERROR

    def __init__(self, device_id: str, teachpoint: Teachpoint, already: Teachpoint) -> None:
        elbow = teachpoint.orientation or "no elbow side stated"
        super().__init__(
            f"{device_id} already has teachpoint {already.position_id!r} at {already.reaches} with gripper_at "
            f"{teachpoint.gripper_at.value} and {elbow}, so {teachpoint.position_id!r} cannot be saved there too. "
            f"One mover has at most one teachpoint per gripper_at per elbow side at a site: change this one's "
            f"gripper_at or elbow side, or update {already.position_id!r} instead."
        )
        self.already = already.position_id


async def _updated(store: ITeachpointStore, device_id: str, teachpoint: Teachpoint, waypoint: bool) -> None:
    # Every teachpoint store raises KeyError for a name it does not have; some cannot import Orca's errors.
    try:
        await store.update(teachpoint, waypoint=waypoint)
    except OperatorError:
        raise
    except KeyError as exc:
        raise TeachpointNotFoundError(device_id, teachpoint.position_id) from exc


def _with(taught: Sequence[Teachpoint], written: Sequence[Teachpoint]) -> List[Teachpoint]:
    names = {tp.position_id for tp in written}
    return [*(tp for tp in taught if tp.position_id not in names), *written]


@runtime_checkable
class _TransporterHost(Protocol):
    """Narrow ISystem subset the facade actually uses.

    The full ISystem ABC carries 60+ abstract members; the facade only
    needs `get_transporter` plus the ``transporters`` iterable for the
    list-all walk, and the map a new teachpoint has to reach. Depending on
    this narrow Protocol keeps test fakes lightweight and avoids
    `# type: ignore` on the call site.
    """
    def get_transporter(self, name: str) -> Transporter: ...

    @property
    def transporters(self) -> List[Transporter]: ...

    @property
    def system_map(self) -> SystemMap: ...


class TeachpointFacade(ITeachpointFacade):
    """Concrete ITeachpointFacade implementation."""

    def __init__(self, system: _TransporterHost) -> None:
        self._system = system

    async def get(
        self, device_id: str, position_id: str,
    ) -> Teachpoint | None:
        return await self._store_for(device_id).get(position_id)

    async def list(self, device_id: str) -> List[Teachpoint]:
        return await self._store_for(device_id).list()

    async def list_all(self) -> List[Tuple[str, Teachpoint]]:
        """Cross-transporter walk -- yields ``(device_id, teachpoint)``
        for every transporter on the system that has a teachpoint store.
        Empty teachpoint stores contribute zero rows. Stable ordering by
        transporter declaration order.
        """
        results: List[Tuple[str, Teachpoint]] = []
        for transporter in self._system.transporters:
            for tp in await transporter.teachpoint_store.list():
                results.append((transporter.name, tp))
        return results

    @dangerous(
        name="teachpoints.add",
        level=DangerLevel.OPERATOR,
        message="Register a new teachpoint '{teachpoint.position_id}' for "
                "device '{device_id}'. The driver picks up the new "
                "coordinates on the next dispatch lookup.",
    )
    async def add(
        self, device_id: str, teachpoint: Teachpoint,
        *, reason: str | None = None,
    ) -> None:
        del reason  # consumed by @dangerous audit
        transporter = self._get_transporter(device_id)
        await transporter.teachpoint_store.add(teachpoint, waypoint=await self._refuse_a_taken_grip(device_id, teachpoint))
        # The route graph is built from the teachpoints that existed at
        # startup. Wire the new one in now, or the arm that was just taught
        # this position cannot plan a move to it.
        await self._system.system_map.add_taught_position(
            transporter, teachpoint.position_id,
        )

    @dangerous(
        name="teachpoints.update",
        level=DangerLevel.CRITICAL,
        message="Update teachpoint '{teachpoint.position_id}' for device "
                "'{device_id}'. The driver picks up the new coordinates "
                "on the next dispatch lookup; in-flight motions to the "
                "old coordinates are NOT auto-cancelled.",
    )
    async def update(
        self, device_id: str, teachpoint: Teachpoint,
        *, reason: str | None = None,
    ) -> None:
        del reason  # consumed by @dangerous audit
        transporter = self._get_transporter(device_id)
        waypoint = await self._refuse_a_taken_grip(device_id, teachpoint)
        await _updated(transporter.teachpoint_store, device_id, teachpoint, waypoint)
        # Coordinates live in the store, not in the edges, so a re-teach leaves
        # the graph alone. This covers an update that names a position the
        # graph never had.
        await self._system.system_map.add_taught_position(
            transporter, teachpoint.position_id,
        )

    @dangerous(
        name="teachpoints.delete",
        level=DangerLevel.CRITICAL,
        message="Delete teachpoint '{position_id}' for device '{device_id}'. "
                "Workflows that move to this position_id will fail at "
                "dispatch time after deletion.",
    )
    async def delete(self, device_id: str, position_id: str, *, reason: str | None = None) -> bool:
        del reason  # consumed by @dangerous audit
        deleted = await self._store_for(device_id).delete(position_id)
        await self._system.system_map.refresh_gripper_sides(self._get_transporter(device_id))
        return deleted

    @dangerous(
        name="teachpoints.apply_labware_override",
        level=DangerLevel.PHYSICAL,
        message="Change how labware '{labware_type}' is handled at position "
                "'{position_id}' on device '{device_id}'. This is the narrowest "
                "layer there is: it wins over the labware's own profile and over "
                "the arm's defaults, and it takes effect on the next move.",
    )
    async def apply_labware_override(
        self, device_id: str, position_id: str, labware_type: str,
        patch: MoveParameterPatch,
        clear: Sequence[MoveParameterField] = (),
        *, reason: str | None = None,
    ) -> Teachpoint:
        """Merge an exception for one labware type at one position.

        Setting and clearing land in one write for the same reason the grip
        profiles do it: a move that happened between two writes would resolve
        against a mixture neither call intended. An override edited down to
        nothing is dropped, so "no exception here" has one representation.
        """
        del reason  # consumed by @dangerous audit
        reject_contradiction(patch, clear)
        store = self._store_for(device_id)
        existing = await self._require(store, device_id, position_id)
        merged = patch.over(
            existing.by_labware.get(labware_type, MoveParameterPatch()),
        ).without(clear)
        if merged.model_dump(exclude_none=True):
            existing.by_labware[labware_type] = merged
        else:
            existing.by_labware.pop(labware_type, None)
        await self._save(device_id, existing)
        return existing

    @dangerous(
        name="teachpoints.clear_labware_override",
        level=DangerLevel.PHYSICAL,
        message="Drop the exception for labware '{labware_type}' at position "
                "'{position_id}' on device '{device_id}'. That labware goes back "
                "to being handled the way every other labware is here.",
    )
    async def clear_labware_override(
        self, device_id: str, position_id: str, labware_type: str,
        *, reason: str | None = None,
    ) -> bool:
        """Remove one labware's exception. False when there was none."""
        del reason  # consumed by @dangerous audit
        store = self._store_for(device_id)
        existing = await self._require(store, device_id, position_id)
        if labware_type not in existing.by_labware:
            return False
        del existing.by_labware[labware_type]
        await self._save(device_id, existing)
        return True

    async def waypoints(self, device_id: str, adding: Sequence[Teachpoint] = ()) -> frozenset[str]:
        taught = _with(await self._store_for(device_id).list(), adding)
        system_map = self._system.system_map
        return frozenset(tp.position_id for tp in taught if not system_map.reaches_a_site(taught, tp))

    async def _refuse_a_taken_grip(self, device_id: str, teachpoint: Teachpoint) -> bool:
        """Raises TeachpointGripTakenError for a write that adds a second teachpoint for one grip at a site, and
        answers whether ``teachpoint`` is a waypoint. A conflict the file already held is not this write's."""
        store = self._store_for(device_id)
        before = await store.list()
        after = _with(before, [teachpoint])
        system_map = self._system.system_map
        taken = system_map.teachpoint_with_the_same_grip(device_id, after, teachpoint)
        previous = next((tp for tp in before if tp.position_id == teachpoint.position_id), None)
        held_already = previous is not None and system_map.teachpoint_with_the_same_grip(
            device_id, before, previous,
        ) is not None
        if taken is not None and not held_already:
            raise TeachpointGripTakenError(device_id, teachpoint, taken)
        return not system_map.reaches_a_site(after, teachpoint)

    async def _save(self, device_id: str, teachpoint: Teachpoint) -> None:
        """Write back a teachpoint whose grip did not change."""
        store = self._store_for(device_id)
        taught = _with(await store.list(), [teachpoint])
        await _updated(store, device_id, teachpoint, not self._system.system_map.reaches_a_site(taught, teachpoint))

    @staticmethod
    async def _require(
        store: ITeachpointStore, device_id: str, position_id: str,
    ) -> Teachpoint:
        teachpoint = await store.get(position_id)
        if teachpoint is None:
            raise TeachpointNotFoundError(device_id, position_id)
        return teachpoint

    def _store_for(self, device_id: str) -> ITeachpointStore:
        transporter = self._get_transporter(device_id)
        return transporter.teachpoint_store

    def _get_transporter(self, device_id: str) -> Transporter:
        try:
            return self._system.get_transporter(device_id)
        except KeyError as exc:
            raise DeviceUnknownError(f"Device {device_id!r} not found") from exc
        except ValueError as exc:
            raise NotATransporterError(device_id) from exc


# Audits a delete done on the file while no runtime is built.
DELETE_TEACHPOINT: ActionDescriptor = action_descriptor(TeachpointFacade.delete)
