from abc import ABC, abstractmethod
import logging
import uuid
from dataclasses import dataclass
from typing import List, Protocol, Sequence
from cheshire_drivers.plate_side import PlateSide
from orca.resource_models.device_error import DeviceStateDivergenceError, DeviceUnderExternalControlError
from orca.resource_models.external_control import device_under_external_control
from orca.resource_models.labware import LabwareInstance
from orca.resource_models.arm_paths import ReachPath
from orca.resource_models.command_effects import (
    Sender,
    SiteEvent,
    SiteNotice,
    SystemCommandPipeline,
    path_of_a_reach,
    paths_of_a_carry,
    pick_with_the_arm,
    place_with_the_arm,
    refuse_a_carry_the_arm_cannot_make,
    reach_record,
)
from orca.resource_models.labware_location_service import ILabwareLocationService
from orca.state.placement import PlacementState
from orca.resource_models.location import Location
from orca.events.execution_context import MoveActionExecutionContext, ThreadExecutionContext
from orca.device_commands.exceptions import CommandNotSavedError, MoveNotSavedError
from orca.resource_models.transporter_base import TransporterBase
from orca.system.plate_routes import ArmReach, PutDown, Reach
from orca.system.reservation_manager.location_reservation import (
    LocationReservation,
    ReservationPriority,
)
from orca.workflow_models.action_state_machine import ActionEvent, ActionStateMachine
from orca.workflow_models.pause_checkpoint import IPauseCheckpoint
from orca.workflow_models.status_manager import StatusManager
from orca.workflow_models.status_enums import ActionStatus


orca_logger = logging.getLogger("orca")


class LabwareNotAtSourceError(Exception):
    """The move's source no longer holds the labware the move was planned for.

    A source is fixed when the path is planned and the grant can be hours later,
    so an operator has every chance to move the plate in between. Raised rather
    than picking whatever is there: a stranger at the source would otherwise be
    carried away under our labware's name.

    Reaching this means the ledger was not told. Once it is, the thread plans a
    fresh move from wherever the plate now is, so the refusal is only ever seen
    for a plate whose whereabouts nobody recorded.
    """

    def __init__(
        self, labware_name: str, source_position_id: str,
        occupant_name: str | None, ledger_position_id: str | None,
    ) -> None:
        self.labware_name = labware_name
        self.source_position_id = source_position_id
        self.occupant_name = occupant_name
        self.ledger_position_id = ledger_position_id
        holds = (
            f"holds {occupant_name} instead" if occupant_name is not None
            else "is empty"
        )
        whereabouts = (
            f"the ledger has it at {ledger_position_id}"
            if ledger_position_id is not None
            else "the ledger does not place it anywhere"
        )
        super().__init__(
            f"move of {labware_name} from {source_position_id}: that site "
            f"{holds}, and {whereabouts}. Say where the plate really is with "
            f"labware edit-location and RETRY -- the move is planned again "
            f"from there, wherever there is. CONTINUE instead only if you "
            f"carried it to the target yourself."
        )


class IHoldsTheSourceSlot(Protocol):
    """Takes the slot a move's plate is still standing in, for as long as it is."""

    async def hold_the_source(
        self, thread_id: str, labware: LabwareInstance, source: Location,
    ) -> LocationReservation | None:
        ...


class IPositionClaims(IHoldsTheSourceSlot, Protocol):
    """Claims a position in one attempt, never waiting for it."""

    def reservation_at(self, position_id: str) -> LocationReservation | None:
        """The reservation holding ``position_id`` now, whoever holds it, or None."""
        ...

    async def try_acquire_placement_reservation(
        self, thread_id: str, labware: LabwareInstance, location: Location,
        *, priority: ReservationPriority,
    ) -> LocationReservation | None:
        ...


class IMoveStatusPublisher(Protocol):
    """Where a move's status changes are announced: under its thread, or as an operator's move."""

    def publish(self, action_id: str, status: ActionStatus) -> None:
        ...


class ThreadMoveStatusPublisher(IMoveStatusPublisher):
    """Publishes a thread's move as an ACTION of that thread."""

    def __init__(self, status_manager: StatusManager, context: ThreadExecutionContext) -> None:
        self._status_manager = status_manager
        self._context = context

    def publish(self, action_id: str, status: ActionStatus) -> None:
        context = MoveActionExecutionContext(
            execution_id=self._context.execution_id,
            workflow_name=self._context.workflow_name,
            thread_id=self._context.thread_id,
            thread_name=self._context.thread_name,
            template_name=self._context.template_name,
            group_id=self._context.group_id,
            action_id=action_id,
            action_status=status.name.upper(),
        )
        self._status_manager.set_status("ACTION", action_id, status.name, context)


@dataclass(frozen=True)
class MoveOwner:
    """Who a move runs for.

    ``holder_id`` holds its reservations. ``execution_id`` is the run its records
    are saved under, None for an operator's move. ``held_movers`` names the movers
    the owner has under external control itself, which therefore do not refuse it.
    """

    holder_id: str
    execution_id: str | None
    held_movers: frozenset[str] = frozenset()


class IMoveAction(ABC):
    @property
    @abstractmethod
    def id(self) -> str:
        pass

    @property
    @abstractmethod
    def labware(self) -> LabwareInstance:
        pass

    @property
    @abstractmethod
    def source(self) -> Location:
        pass

    @property
    @abstractmethod
    def target(self) -> Location:
        pass

    @property
    @abstractmethod
    def transporter(self) -> TransporterBase:
        pass

    @property
    @abstractmethod
    def reach(self) -> Reach | None:
        """The gripper sides the planner chose for this move, or None for a move made with no plan."""
        pass

    @property
    @abstractmethod
    def release_reservation_on_place(self) -> bool:
        pass

    @property
    @abstractmethod
    def reservation(self) -> LocationReservation:
        pass

    @abstractmethod
    def set_reservation(self, reservation: LocationReservation) -> None:
        pass

    @abstractmethod
    def set_release_reservation_on_place(self, release: bool) -> None:
        pass

    @property
    @abstractmethod
    def target_still_to_be_told(self) -> bool:
        """This move set the plate down and the call telling the target so did
        not return. Survives the pause: the retry that owes that call is a
        fresh executable over the same action."""
        pass

    @abstractmethod
    def set_target_still_to_be_told(self, owed: bool) -> None:
        pass

class ExecutableMoveAction(IMoveAction):
    def __init__(self,
                 status_publisher: IMoveStatusPublisher,
                 owner: MoveOwner,
                 action: IMoveAction,
                 labware_location_service: ILabwareLocationService,
                 command_pipeline: SystemCommandPipeline,
                 slot_holder: IHoldsTheSourceSlot,
                 pause_checkpoint: IPauseCheckpoint | None = None) -> None:
        super().__init__()
        self._status_publisher = status_publisher
        self._action = action
        self._owner = owner
        self._slot_holder = slot_holder
        self._pause_checkpoint = pause_checkpoint
        self._labware_location_service = labware_location_service
        self._pipeline = command_pipeline
        self._state_machine = ActionStateMachine()
        self._status_publisher.publish(self._action.id, self._state_machine.current)
        # CREATED is transitional for moves: the wrapper immediately fires
        # MOVE_RESERVATION_AWAITED so AWAITING_MOVE_RESERVATION is the steady
        # state observers see. This mirrors the pre-2A property-setter
        # double-write at construction. Don't "simplify" the two-call init
        # into a single publish -- the dual events are part of the wire shape.
        self._fire(ActionEvent.MOVE_RESERVATION_AWAITED)

    @property
    def status(self) -> ActionStatus:
        return self._state_machine.current

    def _fire(self, event: ActionEvent) -> None:
        # Two-step orchestrator: validate the transition, then publish.
        # MUST stay sync (no awaits between the two steps); inserting an
        # await opens a window where state_machine.current and the
        # StatusManager registry would disagree, and the legal-events set
        # at the time of the next ``_fire`` would be derived from a state
        # that hasn't been published yet.
        new_status = self._state_machine.transition(event)
        self._status_publisher.publish(self._action.id, new_status)

    def _jaws_hold_our_labware(self) -> bool:
        """True when this move's plate is already in the mover's jaws.

        It must be this move's plate, not any plate: "any plate at all" makes
        every move queued behind an in-flight one skip its wait.
        """
        return self._action.transporter.labware == self._action.labware

    def _move_is_already_done(self) -> bool:
        """True when the labware is already resting at this move's target.

        Two witnesses, either one enough. The target itself holds the labware,
        which an operator asserting the position writes and so does a place
        whose arrival got as far as the slot. Or the ledger names the target
        and the slot does not, which is a place whose arrival failed before
        the slot write.

        Neither witness says the target was TOLD. When this move set the
        plate down and the call saying so raised, ``target_still_to_be_told``
        carries that debt and the retry pays it without actuating.

        Labware still in the jaws is never done however the rest reads, so the
        gripper is checked first: that move still owes a place.
        """
        if self._jaws_hold_our_labware():
            return False
        if self._action.target.labware is self._action.labware:
            return True
        return self._ledger_position_id() == self._action.target.position_id

    def _require_labware_at_source(self) -> None:
        """Refuse a pick whose source no longer holds this move's labware."""
        occupant = self._action.source.labware
        if occupant is self._action.labware:
            return
        raise LabwareNotAtSourceError(
            labware_name=self._action.labware.name,
            source_position_id=self._action.source.position_id,
            occupant_name=occupant.name if occupant is not None else None,
            ledger_position_id=self._ledger_position_id(present_only=False),
        )

    def _ledger_position_id(self, *, present_only: bool = True) -> str | None:
        """The position the ledger has this labware at, or None.

        By position id, not object identity: the location service itself treats
        two Locations sharing one position id as the same place.

        ``present_only`` is what "is this move already done" needs: only a
        PRESENT placement is a claim that the labware is really there. A
        refusal message wants the position whatever the placement says, because
        naming where the engine last had it is the point.
        """
        try:
            if (
                present_only
                and self._labware_location_service.placement(self._action.labware)
                is not PlacementState.PRESENT
            ):
                return None
            return self._labware_location_service.get(self._action.labware).position_id
        except KeyError:
            return None

    async def _execute_action(self) -> None:
        await self._make_room_at_both_ends()
        async with self._action.transporter.lock.held_for(
            f"move to {self._action.target.name}"
        ):
            if self._move_is_already_done():
                if self._action.target_still_to_be_told:
                    await self._finish_telling_the_target()
            else:
                source_hold = await self._hold_the_slot_the_plate_is_still_in()
                try:
                    await self._actuate()
                finally:
                    if source_hold is not None:
                        source_hold.release_reservation()

        if self._action.release_reservation_on_place:
            self._action.reservation.release_reservation()

    async def _finish_telling_the_target(self) -> None:
        """Re-make the arrival call this move already owes the target.

        The arm let go and then the call saying so raised. Nothing is left to
        carry, so the whole actuation is skipped; this call is re-made on its own,
        because a retry still owes it.

        Only ever for a plate THIS move set down. A plate an operator carried
        was never handed over by an arm, and the hooks behind this call open
        doors and park gantries, so making them on somebody's hand-placed plate
        moves hardware for an arrival that already happened.
        """
        self._refuse_a_hand_in_the_machine(source_too=False)
        await self._pipeline.tell_the_site_again(SiteNotice(
            self._action.target, self._action.labware, self._action.transporter, SiteEvent.PLACED,
        ))
        self._action.set_target_still_to_be_told(False)

    async def _make_room_at_both_ends(self) -> None:
        """Wait for both devices to be able to take an arm, before the arm commits.

        Outside the mover's lock and before the pick, so a device that is
        minutes or hours from ready costs neither the jaws nor the arm. A slot
        reservation says the site is not claimed; it does not say the device
        behind it will let an arm in.

        The pick and the place still take their own reach-in lease. A device
        ready now can be busy again by the time the arm gets there, and those
        leases are what the actuation depends on. This one only decides whether
        to commit.

        Skipped when there is nothing left to commit to: this move's plate is
        already in the jaws, so the retry owes a place rather than a wait, or
        the move is already done. A mover carrying somebody else's plate is
        neither. That is an ordinary move in flight, and skipping on it would
        skip the wait for every move queued behind one -- which is when it is
        needed most.

        The refusals run first, before anything is asked to move: parking a
        device an operator has taken moves a gantry with their hands in it, and
        parking for a move that was never going to run moves one for nothing.
        """
        mover = self._action.transporter
        if self._jaws_hold_our_labware() or self._move_is_already_done():
            return
        self._refuse_before_anything_moves(source_too=True)
        await self._refuse_a_carry_the_arm_cannot_make()
        await mover.make_room_at(self._action.source)
        await mover.make_room_at(self._action.target)

    def _refuse_before_anything_moves(self, *, source_too: bool) -> None:
        """The three refusals that must land before an arm or a gantry moves.

        Asked before the arm commits and again under the lock, because none of
        them is lock-synchronized with the reservation. In order: a stranger on
        the target, then a hand in the machine, then a plate that is no longer
        on its source. The hand outranks the plate because while somebody is
        hands-on the ledger is expected to lag anyway.

        The source is skipped on a retry that already holds the plate: no pick
        will run, so a flag on the source is not interference.
        """
        occupant = self._action.target.labware
        if occupant is not None:
            raise ValueError(
                f"Target location {self._action.target.position_id} is occupied "
                f"by {occupant.name}"
            )
        self._refuse_a_hand_in_the_machine(source_too=source_too)
        if source_too:
            self._require_labware_at_source()

    def _refuse_a_hand_in_the_machine(self, *, source_too: bool) -> None:
        """Refuse while an operator has taken a device this move would touch.

        Its own method because every path that reaches a device owes it, not
        only the paths that send the arm.
        """
        locations = (
            (self._action.source, self._action.target) if source_too
            else (self._action.target,)
        )
        for location in locations:
            blocked = device_under_external_control(location)
            if blocked is not None:
                raise DeviceUnderExternalControlError(blocked.name)
        mover = self._action.transporter
        if mover.under_external_control and mover.name not in self._owner.held_movers:
            raise DeviceUnderExternalControlError(mover.name)

    async def _hold_the_slot_the_plate_is_still_in(self) -> LocationReservation | None:
        """Take the source for the length of the actuation, when the plate has
        not left it yet. Why, and why it cannot deadlock, is on
        ``MoveHandler.hold_the_source``.
        """
        if self._action.transporter.pick_moves_the_plate:
            return None
        return await self._slot_holder.hold_the_source(
            self._owner.holder_id, self._action.labware, self._action.source,
        )

    def _sides(self, already_picked: bool) -> tuple[PlateSide | None, PlateSide | None]:
        """The gripper sides this move picks and places through; None leaves the choice to the mover."""
        reach = self._action.reach
        pick_through = reach.pick_through if isinstance(reach, ArmReach) else None
        # A plate found in the jaws was picked some other way, unless the move was planned from the jaws.
        picked_some_other_way = already_picked and isinstance(reach, ArmReach)
        place_through = None if reach is None or picked_some_other_way else reach.place_through
        return pick_through, place_through

    async def _refuse_a_carry_the_arm_cannot_make(self) -> None:
        """The arm cannot grip the labware at either end, or cannot set it down at the target the way it would land."""
        mover = self._action.transporter
        pick_through, place_through = self._sides(already_picked=False)
        await refuse_a_carry_the_arm_cannot_make(
            self._pipeline, mover, self._action.source, self._action.target, self._action.labware,
            pick_through, place_through,
        )

    async def _actuate(self) -> None:
        """Carry the labware to the target. Runs under the mover's lock.

        The pick and the place each go through the pipeline, which saves the command, then where the plate is, then
        tells the site: the same records an operator's pick and place leave.
        """
        # If the transporter already holds our labware (from a previous
        # failed attempt), skip pick and go straight to place.
        already_picked = self._jaws_hold_our_labware()
        mover = self._action.transporter
        if already_picked and self._action.target_still_to_be_told:
            # This move's place already ran and the arm let go, so the jaws are empty whatever the record says.
            raise MoveNotSavedError(
                f"{mover.name} already set {self._action.labware.name} down at "
                f"{self._action.target.position_id}, but the record still has it in the jaws. Say where it is, "
                f"then retry; the place is not sent again."
            )
        self._refuse_before_anything_moves(source_too=not already_picked)
        reach = self._action.reach
        if isinstance(reach, PutDown) and not already_picked:
            raise DeviceStateDivergenceError(
                f"this move sets {self._action.labware.name} down from the jaws, but the jaws do not hold it. "
                f"Say where it is, then retry.",
                device_name=mover.name,
            )
        pick_through, place_through = self._sides(already_picked)

        if not already_picked:
            await self._refuse_a_carry_the_arm_cannot_make()
            # Both paths are asked before a site is prepared, so a path that cannot be had moves nothing.
            paths = await paths_of_a_carry(
                self._pipeline, mover, self._action.source, self._action.target, self._action.labware,
                pick_through, place_through,
            )
            pick_path, place_path = paths.pick, paths.place
            if pick_path is None or place_path is None:
                raise RuntimeError(f"{mover.name} returned no path for one end of its move")
            self._fire(ActionEvent.MOVE_PREPARING)
            await self._action.source.prepare_for_pick(self._action.labware, mover)
            await self._action.target.prepare_for_place(self._action.labware, mover)

            self._fire(ActionEvent.MOVE_PICKING)
            try:
                await pick_with_the_arm(
                    self._pipeline, mover, self._action.source, self._action.labware,
                    self._sender(mover, "pick_at_coords", self._action.source, pick_path), pick_path, pick_through,
                )
            except CommandNotSavedError as not_saved:
                raise MoveNotSavedError(str(not_saved)) from not_saved
        else:
            place_path = await path_of_a_reach(
                self._pipeline, mover, self._action.target, self._action.labware, False, place_through,
            )
        self._fire(ActionEvent.MOVE_PLACING)
        # A plate this action found already in the jaws was not put there by it, so a failed place leaves it there.
        picked_from = None if already_picked else self._action.source
        try:
            await place_with_the_arm(
                self._pipeline, mover, self._action.target, self._action.labware, picked_from,
                self._sender(mover, "place_at_coords", self._action.target, place_path), place_path, place_through,
            )
        except CommandNotSavedError as not_saved:
            # The arm let go at the target; the record of it, or the target's own notice, is still owed.
            self._action.set_target_still_to_be_told(True)
            raise MoveNotSavedError(str(not_saved)) from not_saved

    def _sender(self, mover: TransporterBase, command: str, site: Location, path: ReachPath) -> Sender:
        return Sender(
            record=self._pipeline.record_by_name(mover.name, command, reach_record(site.position_id, path)), checks=(),
            execution_id=self._owner.execution_id, events=None,
        )

    async def execute(self) -> None:
        if self.status == ActionStatus.COMPLETED:
            return
        if self.status == ActionStatus.ERRORED:
            raise ValueError("Action has errored, cannot execute")
        try:
            await self._execute_action()
        except Exception as e:
            self._fire(ActionEvent.ACTION_ERRORED)
            raise e
        self._fire(ActionEvent.ACTION_COMPLETED)

    @property
    def id(self) -> str:
        return self._action.id

    @property
    def labware(self) -> LabwareInstance:
        return self._action.labware

    @property
    def source(self) -> Location:
        return self._action.source

    @property
    def target(self) -> Location:
        return self._action.target

    @property
    def transporter(self) -> TransporterBase:
        return self._action.transporter

    @property
    def reach(self) -> Reach | None:
        return self._action.reach

    @property
    def release_reservation_on_place(self) -> bool:
        return self._action.release_reservation_on_place

    @property
    def reservation(self) -> LocationReservation:
        return self._action.reservation

    def set_reservation(self, reservation: LocationReservation) -> None:
        self._action.set_reservation(reservation)

    def set_release_reservation_on_place(self, release: bool) -> None:
        self._action.set_release_reservation_on_place(release)

    @property
    def target_still_to_be_told(self) -> bool:
        return self._action.target_still_to_be_told

    def set_target_still_to_be_told(self, owed: bool) -> None:
        self._action.set_target_still_to_be_told(owed)


class MoveAction(IMoveAction):
    """One planned move. ``reach`` is the gripper sides the planner chose for it; a move made with none goes
    through the mover's first teachpoint at each end."""

    def __init__(self,
                 labware: LabwareInstance,
                 source: Location,
                 target: Location,
                 transporter: TransporterBase,
                 onward_seats: Sequence[Location] = (),
                 terminal_candidates: Sequence[Location] = (),
                 reach: Reach | None = None):
        self._id = str(uuid.uuid4())
        self._labware = labware
        self._source = source
        self._target = target
        self._transporter = transporter
        self._reach = reach
        self._release_reservation_on_place = True
        # The one reservation that is a plate arriving somewhere. The seats
        # and resting candidates below are options this route may not take.
        self._reservation = LocationReservation(
            self.target, self.labware,
            priority=ReservationPriority.MOVE_TARGET,
        )
        # Corridor boarding: the seat chain plus ANY ONE terminal resting
        # candidate is granted WITH the boarding.
        self._onward_seat_reservations = [
            LocationReservation(location, labware) for location in onward_seats
        ]
        self._terminal_reservations = [
            LocationReservation(location, labware) for location in terminal_candidates
        ]
        self._substituted_onward_ids: set[str] = set()
        self._shared_onward_ids: set[str] = set()
        self._target_still_to_be_told = False

    @property
    def id(self) -> str:
        return self._id

    @property
    def labware(self) -> LabwareInstance:
        return self._labware

    @property
    def source(self) -> Location:
        return self._source

    @property
    def target(self) -> Location:
        return self._target

    @property
    def transporter(self) -> TransporterBase:
        return self._transporter

    @property
    def target_still_to_be_told(self) -> bool:
        return self._target_still_to_be_told

    def set_target_still_to_be_told(self, owed: bool) -> None:
        self._target_still_to_be_told = owed

    @property
    def release_reservation_on_place(self) -> bool:
        return self._release_reservation_on_place

    @property
    def reservation(self) -> LocationReservation:
        return self._reservation

    @property
    def onward_seat_reservations(self) -> List[LocationReservation]:
        return list(self._onward_seat_reservations)

    @property
    def terminal_reservations(self) -> List[LocationReservation]:
        return list(self._terminal_reservations)

    @property
    def reach(self) -> Reach | None:
        return self._reach

    @property
    def has_corridor_run(self) -> bool:
        return bool(self._onward_seat_reservations) or bool(self._terminal_reservations)

    @property
    def owned_onward_reservations(self) -> List[LocationReservation]:
        """Onward entries this move may attempt, release, and clear itself.

        Excludes entries substituted with an action-owned reservation (the
        action's lifecycle owns those) and entries shared with a sibling
        candidate move (the first carrier owns those); attempting, releasing,
        or clearing either from here would tear a hold out from under its
        owner.
        """
        return [
            r for r in [*self._onward_seat_reservations, *self._terminal_reservations]
            if r.id not in self._substituted_onward_ids
            and r.id not in self._shared_onward_ids
        ]

    @property
    def shared_onward_reservations(self) -> List[LocationReservation]:
        """Onward entries borrowed from a sibling candidate move (one
        reservation object per position across a collection)."""
        return [
            r for r in [*self._onward_seat_reservations, *self._terminal_reservations]
            if r.id in self._shared_onward_ids
        ]

    def substitute_onward_reservation(
        self, position_id: str, reservation: LocationReservation
    ) -> None:
        if self._replace_onward(position_id, reservation):
            self._substituted_onward_ids.add(reservation.id)

    def share_onward_reservation(
        self, position_id: str, reservation: LocationReservation
    ) -> None:
        """Borrow a sibling candidate move's reservation for ``position_id``.

        Sibling moves in one collection sharing a position must reference ONE
        reservation object; separate objects displace each other at attempt
        time and the collection rejects a free route forever.
        """
        if self._replace_onward(position_id, reservation):
            self._shared_onward_ids.add(reservation.id)

    def _replace_onward(
        self, position_id: str, reservation: LocationReservation
    ) -> bool:
        for reservations in (self._onward_seat_reservations, self._terminal_reservations):
            for index, existing in enumerate(reservations):
                if existing.requested_location.position_id == position_id:
                    reservations[index] = reservation
                    return True
        return False

    def is_substituted_onward(self, reservation: LocationReservation) -> bool:
        return reservation.id in self._substituted_onward_ids

    def set_reservation(self, reservation: LocationReservation) -> None:
        self._reservation = reservation

    def set_release_reservation_on_place(self, release: bool) -> None:
        self._release_reservation_on_place = release

    def executable(
        self,
        status_publisher: IMoveStatusPublisher,
        owner: MoveOwner,
        labware_location_service: ILabwareLocationService,
        command_pipeline: SystemCommandPipeline,
        slot_holder: IHoldsTheSourceSlot,
        pause_checkpoint: IPauseCheckpoint | None = None,
    ) -> ExecutableMoveAction:
        """Two-stage lifecycle parallel to the LocationAction chain (W2):
        MoveAction (data) -> ExecutableMoveAction (execution-context bound).
        No AssignedMoveAction stage -- moves carry no labware-assignment slots."""
        return ExecutableMoveAction(
            status_publisher, owner, self, labware_location_service, command_pipeline,
            slot_holder, pause_checkpoint=pause_checkpoint,
        )
