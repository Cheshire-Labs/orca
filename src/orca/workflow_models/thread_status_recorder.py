from typing import Protocol

from orca.resource_models.labware import LabwareInstance


class IThreadStatusRecorder(Protocol):
    """Saves a thread's status change in its run's record, as part of the change."""

    def record_thread_status(
        self, execution_id: str, *, thread_id: str, name: str,
        template_name: str, status: str,
        last_error: str | None, pause_reason: str | None, group_id: str | None,
    ) -> None: ...

    async def record_labware_taken(self, execution_id: str, labware: LabwareInstance) -> None:
        """Save that the run's thread took this labware, so the labware counts as used from now on."""
        ...
