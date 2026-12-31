from pydantic import JsonValue

from orca.operator_error import ErrorCode, NotFoundError, RefusedError


class WorkflowNotFoundError(NotFoundError, KeyError):
    """No workflow is registered under that name."""

    code = ErrorCode.WORKFLOW_NOT_FOUND

    def __init__(self, workflow_name: str) -> None:
        self.workflow_name = workflow_name
        super().__init__(f"workflow not found: {workflow_name!r}", workflow_name=self.workflow_name)


class DeviceInitializationError(RuntimeError):
    """A device failed to come up during the lazy first-execution bring-up.

    Carries the device name because the driver error underneath rarely holds
    one, and an operator reading a failed execution has nothing else to go on.
    Stays a RuntimeError so callers that already catch bring-up failures that
    way keep working; the driver's own error is on ``cause``.
    """

    def __init__(self, device_name: str, cause: BaseException) -> None:
        super().__init__(f"device '{device_name}' failed to initialize: {cause}")
        self.device_name = device_name
        self.cause = cause


NOT_CONNECTED = "its orca-client is not connected"
_START_THE_CLIENT = (
    ". Start the orca-client that runs them, on its computer: `python -m orca_client --config <its config file>`."
    " The orca-client README shows the config file."
)


class DevicesNotReadyError(RefusedError, RuntimeError):
    """A run was refused at its start because devices it uses would not come up.

    ``devices`` maps each device to why. A pool is here only when none of its devices came up.
    """

    code = ErrorCode.DEVICES_NOT_READY

    def __init__(self, failures: list[DeviceInitializationError]) -> None:
        self.failures = failures
        self.devices = {f.device_name: str(f.cause) for f in failures}
        listed = "; ".join(f"{name}: {why}" for name, why in self.devices.items())
        super().__init__(f"The run was not started because these devices are not ready. {listed}")

    def extras(self) -> dict[str, JsonValue]:
        return {"devices": dict(self.devices)}

    def operator_message(self) -> str:
        waits_on_a_client = any(why.startswith(NOT_CONNECTED) for why in self.devices.values())
        return str(self) + (_START_THE_CLIENT if waits_on_a_client else "")
