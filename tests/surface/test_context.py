"""The pause poll predicates: wait before the entry threads register, and spot a shared in-progress method."""

from pydantic import JsonValue

from tests.surface.context import _dest_plate_shares_its_method, _settled_with_dest_plate_paused


def _thread(name: str, status: str, method_id: str | None) -> dict[str, JsonValue]:
    method: JsonValue = None
    if method_id is not None:
        method = {"id": method_id, "name": "a_method", "status": "IN_PROGRESS",
                  "current_action": None, "completed_action_count": 0}
    return {"name": name, "status": status, "current_method": method}


def test_the_shared_method_poll_waits_when_no_thread_is_registered_yet() -> None:
    assert _dest_plate_shares_its_method([]) is False


def test_the_settle_poll_waits_when_no_thread_is_registered_yet() -> None:
    assert _settled_with_dest_plate_paused([]) is False


def test_a_method_dest_plate_shares_with_another_thread_is_detected() -> None:
    threads = [_thread("dest_plate_1", "EXECUTING_ACTION", "m1"), _thread("source_plate_1", "EXECUTING_ACTION", "m1")]

    assert _dest_plate_shares_its_method(threads) is True


def test_a_method_only_dest_plate_is_in_is_not_shared() -> None:
    threads = [_thread("dest_plate_1", "EXECUTING_ACTION", "m2"), _thread("tips_1", "AWAITING_START_LOCATION", None)]

    assert _dest_plate_shares_its_method(threads) is False


def test_settled_needs_dest_plate_paused_and_every_thread_settled() -> None:
    paused = [_thread("dest_plate_1", "PAUSED", "m1"), _thread("tips_1", "AWAITING_START_LOCATION", None)]
    still_moving = [_thread("dest_plate_1", "PAUSED", "m1"), _thread("tips_1", "MOVING", "m1")]

    assert _settled_with_dest_plate_paused(paused) is True
    assert _settled_with_dest_plate_paused(still_moving) is False
