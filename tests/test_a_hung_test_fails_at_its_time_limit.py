"""A test past its time limit fails and the run goes on; a test that outlives that failure ends the process with every
thread's stack, whatever its main thread is stuck in."""

import subprocess
import sys
from pathlib import Path

import pytest

from tests.conftest import BACKSTOP_AFTER_LIMIT_S

_REPO = Path(__file__).resolve().parents[1]
_NEVER_END = "tests/tests_that_never_end.py"
_LIMIT_S = 10
# The child's own startup and collection, on a loaded runner, on top of its limit and the backstop.
_CHILD_LIMIT_S = _LIMIT_S + BACKSTOP_AFTER_LIMIT_S + 110

pytestmark = pytest.mark.timeout(_CHILD_LIMIT_S + 60)


def _run_child(*args: str) -> str:
    try:
        child = subprocess.run(
            [sys.executable, "-m", "pytest", *args, f"--timeout={_LIMIT_S}", "-p", "no:cacheprovider"],
            cwd=_REPO, capture_output=True, text=True, timeout=_CHILD_LIMIT_S,
        )
    except subprocess.TimeoutExpired as hung:
        pytest.fail(f"{args} ran past its {_LIMIT_S}s limit and was not stopped:\n{hung.stdout!r}\n{hung.stderr!r}")
    output = child.stdout + child.stderr
    assert child.returncode != 0, output
    return output


@pytest.mark.skipif(sys.platform == "win32", reason="pytest-timeout on Windows ends the process at the limit")
def test_a_test_past_its_limit_fails_and_the_next_test_still_runs() -> None:
    output = _run_child(
        f"{_NEVER_END}::test_sleeps_past_its_limit", f"{_NEVER_END}::test_runs_after_the_one_that_sleeps", "-n", "1",
    )
    assert "1 failed, 1 passed" in output, output
    assert f"Timeout (>{_LIMIT_S}.0s)" in output, output


@pytest.mark.parametrize("hang", ["test_swallows_the_timeout", "test_holds_the_gil_in_c"])
def test_a_test_that_outlives_its_limit_ends_with_its_stack(hang: str) -> None:
    output = _run_child(f"{_NEVER_END}::{hang}")
    assert f"in {hang}" in output, f"no stack shows where {hang} hung:\n{output}"


def test_a_worker_whose_test_hung_ends_the_run_instead_of_running_the_test_again() -> None:
    output = _run_child(f"{_NEVER_END}::test_holds_the_gil_in_c", "-n", "1")
    assert "crashed while running" in output, output
    assert "replacing crashed worker" not in output, output
