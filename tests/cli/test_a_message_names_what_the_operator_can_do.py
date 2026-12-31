"""A refusal or a worklist line names the thing that is wrong and a verb that exists."""

from typing import get_args
from unittest.mock import AsyncMock, MagicMock

import pytest
from typer.testing import CliRunner

from tests.operation_answers import answered
from orca.runtime.errors import ThreadTemplateNotFoundError
from orca.cli import labware, state
from orca.cli.app import app
from orca.operations.state_models import UnsettledStateResponse, UnsettledSubjectDTO
from orca.operations.thread import SpawnThreadOperation
from orca.operations.thread_models import SpawnThreadRequest
from orca.state.provenance import Provenance
from orca.state.unsettled import SettleNoun


def test_mark_tips_used_with_no_position_asks_for_one(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(labware, "get_client", MagicMock)

    result = CliRunner().invoke(app, ["labware", "mark-tips-used", "rack1", "--reason", "a hand took a column"])

    assert result.exit_code == 2, result.output
    assert "--position" in result.output


_EVERY_SETTLE_VERB = [f"{kind}-{noun}" for kind in ("set", "confirm") for noun in get_args(SettleNoun)]


def _subject_settled_by(verb: str) -> UnsettledSubjectDTO:
    on_a_head = verb.endswith("mounted-tips")
    return UnsettledSubjectDTO(
        subject="ml_star" if on_a_head else "plate_1", subject_id=None if on_a_head else "lw1",
        subject_kind="device_head" if on_a_head else "labware", provenance=Provenance.STALE,
        detail="it went unwatched", settle_with=verb,
    )


def _printed_command(monkeypatch: pytest.MonkeyPatch, verb: str) -> str:
    client = MagicMock()
    client.state_unsettled.return_value = UnsettledStateResponse(unsettled=[_subject_settled_by(verb)])
    monkeypatch.setattr(state, "get_client", lambda: client)
    result = CliRunner().invoke(app, ["state", "unsettled"])
    return result.output.split("settle with: ", 1)[1].splitlines()[0]


@pytest.mark.parametrize("verb", _EVERY_SETTLE_VERB)
def test_the_unsettled_worklist_prints_a_command_that_exists_with_its_target(
    monkeypatch: pytest.MonkeyPatch, verb: str,
) -> None:
    command = _printed_command(monkeypatch, verb).split()
    target = "ml_star" if verb.endswith("mounted-tips") else "lw1"

    assert command[0] == "orca"
    assert command[3] == target
    assert CliRunner().invoke(app, [*command[1:3], "--help"]).exit_code == 0


@pytest.mark.parametrize("verb", [v for v in _EVERY_SETTLE_VERB if v.startswith("set-")])
def test_a_printed_set_command_cannot_be_pasted_without_filling_in_what_to_state(
    monkeypatch: pytest.MonkeyPatch, verb: str,
) -> None:
    # A set verb with nothing filled in states an empty rack or head, so the line carries a placeholder.
    command = _printed_command(monkeypatch, verb).split()
    content_option = {"set-well-volumes": "--well", "set-tip-state": "--position", "set-mounted-tips": "--tip"}[verb]

    assert command[command.index(content_option) + 1].split("=")[-1].isupper()


@pytest.mark.asyncio
async def test_a_spawn_of_an_unknown_template_says_only_what_is_missing() -> None:
    said = "No thread template named 'nope' in workflow 'learn_orca'. Known: ['tips']"
    runtime = MagicMock()
    runtime.threads.spawn_thread = AsyncMock(side_effect=ThreadTemplateNotFoundError("nope", "learn_orca", ["tips"]))

    with answered() as refused:
        await SpawnThreadOperation(runtime).run(SpawnThreadRequest(execution_id="e", template_name="nope", reason="r"))

    assert refused.value.message == said
