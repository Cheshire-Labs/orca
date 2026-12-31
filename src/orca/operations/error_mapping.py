"""The one function that turns an exception into the answer every surface sends."""

from cheshire_drivers.move_parameters import NoJawWidthForThisGrip

from orca.operations.protocol import OperationError
from orca.operator_error import ErrorCode, OperatorError, message_of

# Errors cheshire-drivers defines, which cannot take orca-core's base class.
_DRIVER_PACKAGE_ERRORS: dict[type[Exception], ErrorCode] = {
    NoJawWidthForThisGrip: ErrorCode.VALIDATION_ERROR,
}


def answer_for(exc: BaseException, device_id: str | None = None) -> OperationError | None:
    """What a caller is told about `exc`, or None when it is our bug and only the log gets it.

    `device_id` names the device when the route knows it and the error does not already name one.
    """
    if isinstance(exc, OperationError):
        return exc
    if isinstance(exc, OperatorError):
        return operator_answer(exc, device_id)
    code = next((c for cls, c in _DRIVER_PACKAGE_ERRORS.items() if isinstance(exc, cls)), None)
    if code is None:
        return None
    return _naming_the_device(OperationError.of(code, message_of(exc)), device_id)


def operator_answer(exc: OperatorError, device_id: str | None = None) -> OperationError:
    """What a caller is told about an error written for an operator."""
    return _naming_the_device(OperationError.of(exc.code, exc.operator_message(), **exc.extras()), device_id)


def _naming_the_device(answer: OperationError, device_id: str | None) -> OperationError:
    if device_id is not None and "device_id" not in (answer.extras or {}):
        answer.extras = {"device_id": device_id, **(answer.extras or {})}
    return answer


def error_label(exc: BaseException) -> str:
    """`code: message` under the code the operator surface answers with, for every command's events."""
    answer = answer_for(exc)
    return f"unknown: {exc}" if answer is None else f"{answer.surface_code()}: {exc}"
