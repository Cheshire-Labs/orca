"""Which start spot a new thread may take: not one with labware on it, one already chosen, or one a live thread needs."""

from dataclasses import dataclass, field

import pytest

from orca.resource_models.labware import LabwareInstance
from orca.resource_models.location import Location
from orca.resource_models.plate_pad import PlatePad
from orca.workflow_models.start_candidates import StartSpots, StartSpotsTakenError


@dataclass
class _Instance:
    id: str
    name: str


@dataclass
class _Thread:
    """The parts of a running thread the spot rule reads."""

    thread_instance: _Instance
    start_location: Location
    end_locations: list[Location]
    has_reached_its_start: bool = True
    completed: bool = False
    labware: LabwareInstance = field(default_factory=lambda: LabwareInstance("plate", "96_well"))

    def has_completed(self) -> bool:
        return self.completed


def _spot(name: str) -> Location:
    return Location(name, resource=PlatePad(name))


def _spots(threads: list[_Thread]) -> StartSpots:
    return StartSpots(lambda: threads)


def test_two_threads_made_one_after_the_other_take_different_spots_and_a_third_is_refused() -> None:
    a, b = _spot("a"), _spot("b")
    spots = _spots([])
    first = spots.take([a, b], thread_name="assay", held_by="receiver 1", owner="run")
    second = spots.take([a, b], thread_name="assay", held_by="receiver 2", owner="run")

    assert (first.spot, second.spot) == (a, b)
    with pytest.raises(StartSpotsTakenError) as refused:
        spots.take([a, b], thread_name="assay", held_by="receiver 3", owner="run")
    assert refused.value.held_by == {"a": "receiver 1", "b": "receiver 2"}


def test_a_claim_ends_when_its_thread_exists_or_its_run_lets_go() -> None:
    a = _spot("a")
    threads: list[_Thread] = []
    spots = _spots(threads)
    claim = spots.take([a], thread_name="assay", held_by="receiver 1", owner="run")
    claim.thread_id = "t1"
    threads.append(_Thread(_Instance("t1", "assay-1"), start_location=_spot("elsewhere"), end_locations=[]))
    assert spots.held_by([a]) == {}

    spots.take([a], thread_name="assay", held_by="receiver 2", owner="run")
    spots.release("run")
    assert spots.held_by([a]) == {}


def test_a_spot_a_live_thread_is_heading_to_or_coming_back_to_is_taken() -> None:
    a, b, c = _spot("a"), _spot("b"), _spot("c")
    threads = [
        _Thread(_Instance("t1", "sample-1"), start_location=_spot("pad"), end_locations=[a]),
        _Thread(_Instance("t2", "assay-1"), start_location=b, end_locations=[b]),
        _Thread(_Instance("t3", "done-1"), start_location=c, end_locations=[c], completed=True),
    ]
    assert _spots(threads).held_by([a, b, c]) == {"a": "thread sample-1", "b": "thread assay-1"}


def test_the_labware_a_member_brings_does_not_block_its_own_spot() -> None:
    a = _spot("a")
    plate = LabwareInstance("plate", "96_well")
    a.initialize_labware(plate)
    spots = _spots([])

    assert spots.take([a], thread_name="sample", held_by="g1", owner="run", bringing=plate).spot is a


def test_a_named_spot_another_claim_or_a_live_thread_holds_is_refused() -> None:
    claimed, coming_back, standing = _spot("claimed"), _spot("coming_back"), _spot("standing")
    threads = [_Thread(_Instance("t1", "assay-1"), start_location=coming_back, end_locations=[coming_back])]
    spots = _spots(threads)
    spots.hold(claimed, thread_name="assay", held_by="group 'g1'", owner="run")

    with pytest.raises(StartSpotsTakenError) as refused:
        spots.hold(claimed, thread_name="assay", held_by="group 'g2'", owner="run")
    assert refused.value.held_by == {"claimed": "group 'g1'"}
    with pytest.raises(StartSpotsTakenError) as refused:
        spots.hold(coming_back, thread_name="assay", held_by="group 'g3'", owner="other run")
    assert refused.value.held_by == {"coming_back": "thread assay-1"}

    standing.initialize_labware(LabwareInstance("plate", "96_well"))
    assert spots.hold(standing, thread_name="assay", held_by="group 'g4'", owner="run").spot is standing


def test_a_member_bringing_labware_takes_the_listed_spot_it_stands_on() -> None:
    a, b, c = _spot("a"), _spot("b"), _spot("c")
    plate = LabwareInstance("plate", "96_well")
    c.initialize_labware(plate)

    assert _spots([]).take([a, b, c], thread_name="sample", held_by="g1", owner="run", bringing=plate).spot is c
