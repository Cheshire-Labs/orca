"""When a vendor method may run: only on a real head the record knows is empty.

Orca cannot see the tips a vendor method takes on or off, so it assumes one starts and ends with an empty head.
Nothing Orca records during the method touches the head, so a head known empty before it is still empty after, unless
the method fails: then every head is in doubt until someone states it.

Time passing with nobody watching moves no tip, so a clean restart, a reconnect or a switch to sim never asks on its own.
A crash during a run and a switch to live do, because work on the head may have been lost.
A simulated head never touches a real tip, so it is asked about only when the record says it carries tips.
"""

from collections.abc import Callable
from typing import Protocol

from orca.device_commands.mode_resolution import mode_of
from orca.device_commands.pipeline import Check
from orca.modes.run_modes import WorkflowRunMode
from orca.resource_models.device_error import HeadNotReadyError
from orca.resource_models.devices import Device
from orca.state.mounted import VENDOR_METHOD, MountedTips
from orca.state.provenance import Provenance
from orca.state.records import why_work_was_lost


class IHeadRecord(Protocol):
    async def of(self, device_name: str) -> MountedTips: ...


def why_a_vendor_method_cannot_run(head: MountedTips, mode: WorkflowRunMode) -> str | None:
    """Why the record does not let a vendor method run on this head in this mode, or None when it does."""
    if head.by_channel or head.head96:
        return "the record says tips are on it"
    if mode is not WorkflowRunMode.LIVE:
        return None
    if head.provenance is Provenance.UNKNOWN:
        return "nothing has ever stated what it carries"
    return why_work_was_lost(head.gaps) or None


class VendorProtocolHeadCheck:
    """The one place that refuses a vendor method on a head: just before the method is sent.

    There is no check when a run is submitted. Orca cannot know which handlers a workflow uses before it runs, device
    initialize does not always run, and several workflows may be submitted, so no single earlier moment is right.
    """

    def __init__(
        self, mounted_tips: IHeadRecord, handlers: Callable[[], list[str]], device_named: Callable[[str], Device],
    ) -> None:
        self._mounted_tips = mounted_tips
        self._handlers = handlers
        self._device_named = device_named

    def checks_for(self, device_name: str, command: str) -> tuple[Check, ...]:
        if command != VENDOR_METHOD or device_name not in self._handlers():
            return ()
        return (lambda: self._refuse_unless_ready(device_name),)

    async def _refuse_unless_ready(self, device_name: str) -> None:
        head = await self._mounted_tips.of(device_name)
        mode = await mode_of(self._device_named(device_name))
        why = why_a_vendor_method_cannot_run(head, mode)
        if why is not None:
            raise HeadNotReadyError(device_name, why, in_a_check_run=mode is WorkflowRunMode.CHECK_RUN)
