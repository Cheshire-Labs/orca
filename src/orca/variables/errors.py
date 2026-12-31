"""Variable system errors."""

from typing import Union


from orca.operator_error import ErrorCode, InvalidRequestError, NotFoundError

OptionValue = Union[str, int, float, bool]


class UndefinedVariableError(Exception):
    def __init__(self, name: str) -> None:
        super().__init__(f"Variable '{name}' is not defined in any layer and has no default")
        self.variable_name = name


class VariableTypeError(Exception):
    def __init__(self, name: str, expected: str, actual: str) -> None:
        super().__init__(
            f"Variable '{name}': expected type {expected}, got {actual}"
        )
        self.variable_name = name
        self.expected_type = expected
        self.actual_type = actual


class VariableScopeNotFoundError(NotFoundError, KeyError):
    """The variable store holds no layer for this execution: it ended, or never existed."""

    code = ErrorCode.EXECUTION_NOT_FOUND

    def __init__(self, execution_id: str) -> None:
        self.execution_id = execution_id
        super().__init__(f"Execution '{execution_id}' not found", execution_id=self.execution_id)


class VariableValidationError(InvalidRequestError):
    code = ErrorCode.VALIDATION_ERROR

    def __init__(self, name: str, value: OptionValue, reason: str) -> None:
        super().__init__(f"Variable '{name}' = {value!r}: {reason}")
        self.variable_name = name
        self.value = value


class SubmissionInputsRefusedError(InvalidRequestError, ValueError):
    code = ErrorCode.VALIDATION_ERROR

    def __init__(self, refusals: list[str]) -> None:
        super().__init__(" ".join(refusals))
        self.refusals = refusals
