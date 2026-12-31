"""What a caller is told when an Operation run directly raises: the same mapping the mounted route applies."""

from collections.abc import Iterator
from contextlib import contextmanager

import pytest

from orca.operations.error_mapping import answer_for
from orca.operations.protocol import OperationError


class Answer:
    def __init__(self) -> None:
        self._value: OperationError | None = None

    @property
    def value(self) -> OperationError:
        assert self._value is not None, "the block raised nothing"
        return self._value


@contextmanager
def answered(device_id: str | None = None) -> Iterator[Answer]:
    """Expect the block to raise an error a route answers; `device_id` is the one the request named."""
    answer = Answer()
    try:
        yield answer
    except Exception as exc:
        known = answer_for(exc, device_id)
        if known is None:
            raise
        if known is not exc:
            known.__cause__ = exc
        answer._value = known
        return
    pytest.fail("the block raised nothing")
