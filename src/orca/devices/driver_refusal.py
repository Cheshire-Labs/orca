"""Telling a driver saying "not now" apart from a driver going wrong.

A handler refuses to park while it still holds tips or a plate: it checked its
own state, declined, and moved nothing. The caller waits and asks again. That
is not a failure, and treating it as one stops work that is fine.

A command the device bridge could not act on at all moved nothing either, and
that one is never worth waiting on. The driver says which. Orca's own refusals
do not clear by waiting on the handler, so the park never waits on one.
"""

from orca.device_commands.exceptions import CommandExecutionError, instrument_outcome_of
from orca.operator_error import OperatorError


def is_busy_refusal(exc: BaseException) -> bool:
    """Is this the handler saying "not now" rather than something going wrong?

    Any driver that declares a refusal, so a second driver meaning the same
    thing needs no second case here. Only a refusal: waiting on a command the
    device bridge does not have spends the whole patience budget and then
    reports a handler holding tips that nothing established.
    """
    if isinstance(exc, OperatorError) and not isinstance(exc, CommandExecutionError):
        return False
    return instrument_outcome_of(exc).worth_asking_again
