"""Which spot of a `start=[...]` list a new thread takes, and who holds the others."""

import asyncio
from collections.abc import Callable, Iterable, Sequence
from typing import Protocol

from pydantic import JsonValue

from orca.operator_error import ErrorCode, RefusedError
from orca.resource_models.labware import LabwareInstance
from orca.resource_models.location import Location
from orca.workflow_models.start_claim import StartClaim


class StartSpotsTakenError(RefusedError, RuntimeError):
    """Every spot of a thread's start list is taken, so a new thread has nowhere to start."""

    code = ErrorCode.START_LOCATION_OCCUPIED

    def __init__(self, thread_name: str, held_by: dict[str, str]) -> None:
        self.thread_name = thread_name
        self.held_by = dict(held_by)
        spots = "; ".join(f"{spot}: {who}" for spot, who in self.held_by.items())
        super().__init__(
            f"Thread '{thread_name}' has no free start spot. Every listed spot is taken: {spots}. "
            f"Clear one, wait for its thread to finish, or give the thread more start spots or an end elsewhere."
        )

    def extras(self) -> dict[str, JsonValue]:
        return {"held_by": dict(self.held_by)}


class _ThreadIdentity(Protocol):
    @property
    def id(self) -> str: ...
    @property
    def name(self) -> str: ...


class RunningThread(Protocol):
    """What the spot rule reads from a running thread."""

    @property
    def thread_instance(self) -> _ThreadIdentity: ...
    @property
    def start_location(self) -> Location: ...
    @property
    def end_locations(self) -> list[Location]: ...
    @property
    def has_reached_its_start(self) -> bool: ...
    @property
    def labware(self) -> LabwareInstance: ...
    def has_completed(self) -> bool: ...


class StartSpots:
    """The start spots in use: a spot is taken from the moment it is chosen until its thread no longer needs it."""

    def __init__(self, threads: Callable[[], Iterable[RunningThread]]) -> None:
        self._threads = threads
        self._claims: list[StartClaim] = []
        self.lock = asyncio.Lock()

    def held_by(self, spots: Sequence[Location], *, bringing: LabwareInstance | None = None) -> dict[str, str]:
        """Who holds each of ``spots`` that is taken, by position id; the labware ``bringing`` does not count."""
        reserved = self._claimed_or_needed()
        holders: dict[str, str] = {}
        for spot in spots:
            position = spot.position_id
            if spot.labware is not None and spot.labware is not bringing:
                holders[position] = f"{spot.labware.name} stands there"
            elif position in reserved:
                holders[position] = reserved[position]
        return holders

    def holder_of(self, spot: Location) -> str | None:
        """Who claims ``spot`` or still needs it, whatever stands there."""
        return self._claimed_or_needed().get(spot.position_id)

    def on_their_way_to(self, spots: Sequence[Location]) -> int:
        """Live threads that may end on one of ``spots`` and whose labware is not on one yet."""
        ids = {spot.position_id for spot in spots}
        standing = [spot.labware for spot in spots if spot.labware is not None]
        return sum(
            1 for thread in self._threads()
            if not thread.has_completed()
            and any(end.position_id in ids for end in thread.end_locations)
            and not any(labware is thread.labware for labware in standing)
        )

    def take(
        self, spots: Sequence[Location], *, thread_name: str, held_by: str, owner: str,
        bringing: LabwareInstance | None = None,
    ) -> StartClaim:
        """Claim the spot ``bringing`` stands on if it is free, else the first free spot; refuses when every spot is
        taken."""
        holders = self.held_by(spots, bringing=bringing)
        free_spots = [spot for spot in spots if spot.position_id not in holders]
        where_it_stands = [spot for spot in free_spots if bringing is not None and spot.labware is bringing]
        free = next(iter(where_it_stands or free_spots), None)
        if free is None:
            raise StartSpotsTakenError(thread_name, holders)
        claim = StartClaim(free, held_by, owner)
        self._claims.append(claim)
        return claim

    def hold(self, spot: Location, *, thread_name: str, held_by: str, owner: str) -> StartClaim:
        """Claim a spot a submission named; refuses when another claim or a live thread holds it.

        Labware standing there is left to the start-location check, which knows whether it will be carried off.
        """
        holder = self.holder_of(spot)
        if holder is not None:
            raise StartSpotsTakenError(thread_name, {spot.position_id: holder})
        claim = StartClaim(spot, held_by, owner)
        self._claims.append(claim)
        return claim

    def claimed_by(self, owner: str, spots: Sequence[Location]) -> int:
        """How many of ``spots`` this owner holds."""
        ids = {spot.position_id for spot in spots}
        return sum(1 for claim in self._claims if claim.owner == owner and claim.spot.position_id in ids)

    def hand_over(self, owner: str, to: str) -> None:
        """A submission's claims now belong to the execution it joined or started."""
        for claim in self._claims:
            if claim.owner == owner:
                claim.owner = to

    def give_back(self, claim: StartClaim) -> None:
        """Drop one claim whose thread was refused before it was made."""
        self._claims = [held for held in self._claims if held is not claim]

    def release(self, owner: str) -> None:
        """Drop the claims of a submission that was refused, or of an execution that has ended."""
        self._claims = [claim for claim in self._claims if claim.owner != owner]

    def _claimed_or_needed(self) -> dict[str, str]:
        return {**self._needed_by_threads(), **self._live_claims()}

    def _live_claims(self) -> dict[str, str]:
        made = {thread.thread_instance.id for thread in self._threads()}
        self._claims = [c for c in self._claims if c.thread_id is None or c.thread_id not in made]
        return {claim.spot.position_id: claim.held_by for claim in self._claims}

    def _needed_by_threads(self) -> dict[str, str]:
        """Spots a live thread still needs: its start before it gets there or when it may end back there, and a
        single end it is heading to."""
        needed: dict[str, str] = {}
        for thread in self._threads():
            if thread.has_completed():
                continue
            who = f"thread {thread.thread_instance.name}"
            start = thread.start_location.position_id
            ends = [end.position_id for end in thread.end_locations]
            if not thread.has_reached_its_start or start in ends:
                needed.setdefault(start, who)
            if len(ends) == 1:
                needed.setdefault(ends[0], who)
        return needed
