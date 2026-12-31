"""Operator verbs over the state nobody has settled."""

import typer

from orca.cli import output
from orca.cli.backend import get_client
from orca.operations.state_models import UnsettledSubjectDTO

app = typer.Typer(help="State an operator has to settle.")

# The server names the operation; the worklist prints the command to type, target and required options included.
_CLI_COMMAND = {
    "set-well-volumes": "orca labware set-volume {target} --well WELL=VOLUME --reason REASON",
    "set-tip-state": "orca labware set-tips {target} --position POSITION --reason REASON",
    "confirm-well-volumes": "orca labware confirm-volumes {target}",
    "confirm-tip-state": "orca labware confirm-tips {target}",
    "set-mounted-tips": "orca device set-mounted-tips {target} --tip CHANNEL=RACK:POSITION",
    "confirm-mounted-tips": "orca device confirm-mounted-tips {target}",
}


def settle_command(subject: UnsettledSubjectDTO) -> str:
    """The command line that settles this subject."""
    target = subject.subject_id or subject.subject
    return _CLI_COMMAND[subject.settle_with].format(target=target)


@app.command("unsettled")
def unsettled_state() -> None:
    """Everything nobody has stated, and everything that went unwatched.

    Reads only. This is the worklist for walking up to a paused system: each
    line names the thing and the verb that settles it.
    """
    client = get_client()
    result = client.state_unsettled()
    output.emit_json(result.model_dump(mode="json"))
    if not result.unsettled:
        output.info("nothing is unsettled; the record can answer for everything it tracks")
        return
    for subject in result.unsettled:
        output.info(f"{subject.subject}: {subject.detail}")
        output.info(f"  settle with: {settle_command(subject)}")
