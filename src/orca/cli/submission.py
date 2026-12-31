"""`orca submission ...` noun sub-app.

Expose the LabwareGroup/Submission API over the daemon:
    submit  : submit one or more groups against a workflow.
    plan    : show where a submission's plates would start; starts nothing.
    list    : list known submissions (optionally per-execution).
    detail  : show one submission by id.

To close an execution so further JOIN_EXISTING submissions are rejected,
use `orca execution close <execution_id>`. A submission is a unit of work
inside an execution, not a closable container.

Group JSON format (for `--groups-file` or `--groups-json`, on `submit` and `plan`):

    {
      "id": "batch-1",
      "name": "optional-display-name",
      "members": [
        {
          "thread_template_name": "sample_plate",
          "acquisition": {"kind": "pool"}
        },
        {
          "thread_template_name": "tip_rack",
          "acquisition": {
            "kind": "location",
            "source_location": "stack_1"
          }
        }
      ]
    }

Multiple groups in one submit: supply a JSON list instead of an object.
"""

from orca.modes.sim_pacing import SIM_SPEEDUP_RANGE
import json
from pathlib import Path

import typer
from pydantic import JsonValue
from rich.markup import escape

from orca.cli import output, resolve
from orca.cli.shared import STATE
from orca.cli.backend import get_client
from orca.cli.state import settle_command
from orca.operations.wire_models import (
    LabwareGroupDTO, OptionValueJson, is_run_mode_str,
)
from orca.operations.submission_models import SubmitExecutionRequest



app = typer.Typer(
    help="Submit labware groups and manage submissions.",
    no_args_is_help=True,
)


def _load_groups_spec(path: str | None, inline: str | None) -> list[dict[str, JsonValue]]:
    """Resolve --groups-file / --groups-json into a list of group dicts."""
    if path and inline:
        output.fail(
            "--groups-file and --groups-json are mutually exclusive",
            code=output.EXIT_USAGE,
        )
    source: str | None = None
    if path:
        p = Path(path)
        if not p.is_file():
            output.fail(
                f"--groups-file path {path!r} does not exist or is not a file",
                code=output.EXIT_USAGE,
            )
        source = p.read_text(encoding="utf-8")
    elif inline:
        source = inline
    if source is None:
        return []
    try:
        parsed = json.loads(source)
    except json.JSONDecodeError as e:
        output.fail(
            f"invalid group JSON: {e}",
            code=output.EXIT_USAGE,
        )
    if isinstance(parsed, dict):
        parsed = [parsed]
    if not isinstance(parsed, list):
        output.fail(
            "group JSON must be an object or list of objects",
            code=output.EXIT_USAGE,
        )
    for i, g in enumerate(parsed):
        if not isinstance(g, dict):
            output.fail(
                f"group entry {i} is not a JSON object",
                code=output.EXIT_USAGE,
            )
    return parsed


_WORKFLOW = typer.Argument(..., help="Workflow name.")
_GROUPS_FILE = typer.Option(
    "", "--groups-file", help="Path to a JSON file with one group or a list of groups.",
)
_GROUPS_JSON = typer.Option(
    "", "--groups-json", help="Inline JSON string (object or list of objects).",
)
_BATCH_MODE = typer.Option(
    "STANDALONE", "--batch-mode",
    help="STANDALONE | JOIN_EXISTING. JOIN_EXISTING merges into live batch receivers.",
)
_PROFILE = typer.Option(
    "", "--profile", help="Name of a saved deployment profile to load into the new execution.",
)
_VARS = typer.Option("", "--vars", help="KEY=VAL,KEY2=VAL2 submission-scope overrides.")
_RUN_MODE = typer.Option(
    "", "--run-mode",
    help="CHECK_RUN | SIM | LIVE. REQUIRED per submission: there "
         "is no deployment-level fallback.",
)
_SIM_SPEEDUP = typer.Option(
    None, "--sim-speedup", min=SIM_SPEEDUP_RANGE[0], max=SIM_SPEEDUP_RANGE[1],
    help="How many times faster than real time, 0.1 to 1000: 1 is real time. "
         "Omit for the deployment default. Sim runs only.",
)


def _submission_request(
    *,
    workflow: str,
    groups_file: str,
    groups_json: str,
    batch_mode: str,
    operator_id: str | None,
    profile: str,
    vars_: str,
    run_mode: str,
    speedup: float | None,
) -> SubmitExecutionRequest:
    if batch_mode not in ("STANDALONE", "JOIN_EXISTING"):
        output.fail(
            f"--batch-mode must be STANDALONE or JOIN_EXISTING, got {batch_mode!r}",
            code=output.EXIT_USAGE,
        )
    if not run_mode:
        output.fail(
            "--run-mode is required; pass one of "
            "CHECK_RUN, SIM, or LIVE.",
            code=output.EXIT_USAGE,
        )
    if not is_run_mode_str(run_mode):
        output.fail(
            f"--run-mode must be CHECK_RUN, SIM, or LIVE; got {run_mode!r}",
            code=output.EXIT_USAGE,
        )
    groups_spec = _load_groups_spec(groups_file or None, groups_json or None)
    variables: dict[str, OptionValueJson] | None = None
    if vars_.strip():
        variables = {}
        for pair in vars_.split(","):
            if "=" not in pair:
                output.fail(
                    f"invalid --vars entry {pair!r}; expected KEY=VALUE",
                    code=output.EXIT_USAGE,
                )
            k, _, v = pair.partition("=")
            k = k.strip()
            v = v.strip()
            if v.lower() == "true":
                variables[k] = True
            elif v.lower() == "false":
                variables[k] = False
            else:
                try:
                    variables[k] = int(v)
                except ValueError:
                    try:
                        variables[k] = float(v)
                    except ValueError:
                        variables[k] = v
    return SubmitExecutionRequest(
        workflow_name=workflow,
        groups=[LabwareGroupDTO.model_validate(g) for g in groups_spec],
        variables=variables or None,
        batch_mode=batch_mode,
        operator_id=operator_id,
        deployment_profile=profile or None,
        run_mode=run_mode,
        sim_speedup=speedup,
    )


@app.command("submit")
def submit(
    workflow: str = _WORKFLOW,
    groups_file: str = _GROUPS_FILE,
    groups_json: str = _GROUPS_JSON,
    batch_mode: str = _BATCH_MODE,
    operator_id: str | None = typer.Option(None, "--operator-id"),
    profile: str = _PROFILE,
    vars_: str = _VARS,
    run_mode: str = _RUN_MODE,
    speedup: float | None = _SIM_SPEEDUP,
) -> None:
    """Submit a workflow with zero or more labware groups.

    Zero groups: one-shot submission (same as `orca run`).
    One-plus groups: multi-group batch. JOIN_EXISTING may merge into a
    live receiver when the workflow already has an active execution.

    `--run-mode`: required CHECK_RUN / SIM / LIVE selector. Under LIVE each
    device runs as its own sim or live setting (`orca device mode`).
    """
    request = _submission_request(
        workflow=workflow, groups_file=groups_file, groups_json=groups_json, batch_mode=batch_mode,
        operator_id=operator_id, profile=profile, vars_=vars_, run_mode=run_mode, speedup=speedup,
    )
    if not STATE.force:
        msg = (
            f"Submit workflow '{workflow}' with {len(request.groups or [])} group(s), "
            f"batch_mode={batch_mode}?"
        )
        if not typer.confirm(msg, default=False):
            output.confirmation_denied()

    client = get_client()
    snap = client.submission_submit(request)
    resolve.record_last_execution(snap.execution_id)
    if output.get_mode().value == "json":
        output.emit_json(snap.model_dump(mode="json"))
        return
    output.info(
        f"submission [cyan]{snap.id[:8]}[/cyan] accepted "
        f"(execution={snap.execution_id[:8]}, groups={snap.group_count})",
    )
    if snap.unsettled:
        # Said here because this is the moment somebody is looking. The same
        # list needs `orca state unsettled` and somebody remembering to ask.
        output.info(
            f"{len(snap.unsettled)} thing(s) nobody has settled. Nothing is "
            f"blocked; settle what this run depends on:",
        )
        for subject in snap.unsettled:
            output.info(f"  {subject.subject}: {subject.detail}")
            output.info(f"    settle with: {settle_command(subject)}")


@app.command("plan")
def plan(
    workflow: str = _WORKFLOW,
    groups_file: str = _GROUPS_FILE,
    groups_json: str = _GROUPS_JSON,
    batch_mode: str = _BATCH_MODE,
    profile: str = _PROFILE,
    vars_: str = _VARS,
    run_mode: str = _RUN_MODE,
    speedup: float | None = _SIM_SPEEDUP,
) -> None:
    """Show where a submission's plates would start, and whether they fit.

    Takes the same options as `submit`, except `--operator-id`. Starts nothing.
    """
    request = _submission_request(
        workflow=workflow, groups_file=groups_file, groups_json=groups_json, batch_mode=batch_mode,
        operator_id=None, profile=profile, vars_=vars_, run_mode=run_mode, speedup=speedup,
    )
    answer = get_client().submission_plan(request)
    if output.get_mode().value == "json":
        output.emit_json(answer.model_dump(mode="json"))
        return
    output.emit_table(
        "Start plan",
        ["position", "thread", "verdict", "reason", "labware", "group"],
        [
            [
                line.position_id, line.thread_template_name, line.verdict, line.reason,
                line.labware.name if line.labware else None, line.group_id,
            ]
            for line in answer.lines
        ],
    )
    if answer.refusal is not None:
        output.info(f"submit would refuse: {escape(answer.refusal)}")
        if answer.fits is not None:
            output.info(f"plates that fit: {answer.fits}")


@app.command("list")
def list_submissions(
    execution: str = typer.Option(
        "", "--execution", help="Filter to one execution (id or prefix).",
    ),
) -> None:
    """List all submissions or filter by execution."""
    client = get_client()
    eid: str | None = None
    if execution:
        ids = [r.id for r in client.list_executions()]
        eid = resolve.resolve_execution_id(execution, ids)
    items = client.submissions_list(execution_id=eid)
    if output.get_mode().value == "json":
        output.emit_json([s.model_dump(mode="json") for s in items])
        return
    output.emit_table(
        "Submissions",
        ["id", "execution", "workflow", "groups", "status", "batch_mode", "submitted_at"],
        [
            [
                s.id[:8], s.execution_id[:8], s.workflow_name,
                str(s.group_count), s.status, s.batch_mode, s.submitted_at,
            ]
            for s in items
        ],
    )


@app.command("detail")
def detail(
    submission_id: str = typer.Argument(
        ..., help="Submission id (full or 4+ char prefix).",
    ),
) -> None:
    """Show one submission.

    Resolves prefix against `submissions_list`.
    """
    client = get_client()
    ids = [s.id for s in client.submissions_list()]
    resolved = resolve.resolve_id(submission_id, ids, what="submission")
    snap = client.submission_get(resolved)
    if output.get_mode().value == "json":
        output.emit_json(snap.model_dump(mode="json"))
        return
    output.emit_kv(
        f"submission {snap.id[:8]}",
        [
            ("execution", snap.execution_id[:8]),
            ("workflow", snap.workflow_name),
            ("status", snap.status),
            ("batch_mode", snap.batch_mode),
            ("groups", str(snap.group_count)),
            ("submitted_at", snap.submitted_at),
            ("operator_id", snap.operator_id),
            ("deployment_profile", snap.deployment_profile),
        ],
    )


