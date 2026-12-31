"""Why a confirm was refused. Each is a ValueError, so a plain catch still works."""

from pydantic import JsonValue

from orca.operator_error import ErrorCode, InvalidRequestError


class ConfirmRefusedError(InvalidRequestError, ValueError):
    code = ErrorCode.VALIDATION_ERROR

    def __init__(self, message: str, *, settle_with: str | None = None) -> None:
        super().__init__(message)
        self.settle_with = settle_with
        """The verb that settles it, spelled as the unsettled worklist spells it
        (`set-tip-state`), or None when no single verb does."""

    def extras(self) -> dict[str, JsonValue]:
        return {} if self.settle_with is None else {"settle_with": self.settle_with}


class NothingToConfirmError(ConfirmRefusedError):
    """Nothing has ever said what is there, so agreeing would assert an empty one."""

    code = ErrorCode.NOTHING_TO_CONFIRM


class WorkLostError(ConfirmRefusedError):
    """A stop, a timeout or a failure cut a command off at the device, so the read may be wrong by an amount nothing can state."""

    code = ErrorCode.WORK_LOST
