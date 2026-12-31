"""A start spot chosen for a thread that does not exist yet."""

from dataclasses import dataclass

from orca.resource_models.location import Location


@dataclass
class StartClaim:
    spot: Location
    held_by: str
    owner: str
    """The execution the thread will run in, or a submission's own key until that execution is known."""
    thread_id: str | None = None
