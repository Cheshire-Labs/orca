"""Run only by test_a_hung_test_fails_at_its_time_limit.py. The name keeps them out of the suite's collection."""

import ctypes
import sys
import time

_AN_HOUR_S = 3600


def test_sleeps_past_its_limit() -> None:
    time.sleep(_AN_HOUR_S)


def test_runs_after_the_one_that_sleeps() -> None:
    pass


def test_swallows_the_timeout() -> None:
    while True:
        try:
            time.sleep(0.1)
        except BaseException:
            pass


def _sleep_holding_the_gil() -> None:
    # PyDLL keeps the GIL for the call, so no Python code in any thread runs until it returns.
    if sys.platform == "win32":
        ctypes.PyDLL("kernel32").Sleep(_AN_HOUR_S * 1000)
    else:
        ctypes.PyDLL(None).sleep(_AN_HOUR_S)


def test_holds_the_gil_in_c() -> None:
    # On Linux the timeout's signal cuts the C sleep short and raises; swallowing it goes back into C.
    while True:
        try:
            _sleep_holding_the_gil()
        except BaseException:
            pass
