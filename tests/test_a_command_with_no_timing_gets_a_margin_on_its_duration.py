"""A command whose driver declares no timing, such as one on a user's own device, gets 10 minutes on top of its duration.

Without it, a two-hour heat that takes two hours and a few seconds would time out.
"""

from orca.gateway.controller.command_clock import DeviceCommandClock
from orca.runtime.recoverable_timeout import DEFAULT_COMMAND_TIMEOUT_SECONDS, time_limit
from tests.gateway.test_command_clock import _snapshot

TWO_HOURS = 7200.0


def test_a_run_gives_a_command_with_no_timing_its_duration_and_ten_minutes() -> None:
    assert time_limit(None, None, TWO_HOURS) == TWO_HOURS + DEFAULT_COMMAND_TIMEOUT_SECONDS


def test_an_operator_command_with_no_timing_gets_its_duration_and_ten_minutes() -> None:
    clock = DeviceCommandClock()

    assert clock.timeout_for(_snapshot({}), "heat", {"duration": TWO_HOURS}) == TWO_HOURS + DEFAULT_COMMAND_TIMEOUT_SECONDS


def test_a_command_with_no_timing_and_no_duration_gets_ten_minutes() -> None:
    assert time_limit(None, None, None) == DEFAULT_COMMAND_TIMEOUT_SECONDS
    assert DeviceCommandClock().timeout_for(_snapshot({}), "heat", {}) == DEFAULT_COMMAND_TIMEOUT_SECONDS
