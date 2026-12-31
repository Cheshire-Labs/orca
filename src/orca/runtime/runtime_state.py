"""The lifecycle phase of a SystemRuntime, on its own so the wire can read it.

Lives apart from `system_runtime.py` because that module is the engine, and a
caller that only reports the state would pay for all of it.
"""

from enum import Enum


class RuntimeState(str, Enum):
    """Lifecycle phase of a `SystemRuntime`.

    Inheriting from ``str`` (with explicit string values that match each
    member's ``.name``) makes the JSON wire shape intrinsic: Pydantic v2's
    default ``model_dump(mode="json")`` emits ``.value`` (now identical to
    ``.name``) and the daemon schema's coercer accepts the string directly
    via the standard string-to-enum-value lookup. Matches the pattern used
    by every other status enum in ``orca/workflow_models/status_enums.py``.
    """
    CREATED = "CREATED"
    RUNNING = "RUNNING"
    STOPPED = "STOPPED"


class LastStop(Enum):
    """How the runtime before this one stopped, which says what went unwatched in between."""

    RELOAD = "reload"
    """Shut down in this process just before, so the record was watched throughout."""
    RESTART = "restart"
    """The process stopped, so nothing watched the lab until now."""
    CRASH = "crash"
    """The process stopped with a run going, so a command it was sending may have been cut off."""
