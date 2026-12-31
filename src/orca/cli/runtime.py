"""`orca runtime` CLI verbs: `status`, `reload` and `sim-speedup`.

`status` reports whether the runtime is built and, if not, the last build or
rebuild failure type, message and recovery hint. `reload` rebuilds the runtime
from the package files on disk. `sim-speedup` reads or sets the server's default sim speed-up.
"""

import typer

from orca.cli import output
from orca.cli.backend import get_client
from orca.modes.sim_pacing import NO_WAITING, parse_default_sim_speedup


app = typer.Typer(
    help="Runtime status, reload and default sim speed-up.",
    no_args_is_help=True,
)


@app.command("status")
def runtime_status() -> None:
    """Diagnostic snapshot of the runtime lifecycle. Works against both backends.

    Call after any operation that returns RUNTIME_NOT_READY. The
    response carries whether the runtime is built and, if not, the
    last build/rebuild failure (type, message, and a recovery hint
    derived from the exception class + message). On the local daemon the
    failure is the last mount's.
    """
    client = get_client()
    payload = client.runtime_status()
    if output.get_mode().value == "json":
        output.emit_json(payload.model_dump(mode="json"))
        return
    if payload.built:
        typer.echo("runtime built")
        return
    typer.echo("runtime NOT built")
    if payload.last_build_error is not None:
        err = payload.last_build_error
        typer.echo(f"  last error type: {err.get('type', '(unknown)')}")
        typer.echo(f"  message:         {err.get('message', '')}")
        typer.echo(f"  hint:            {err.get('hint', '')}")


@app.command("reload")
def runtime_reload(
    reason: str = typer.Option("", "--reason", help="Why, for the audit row."),
) -> None:
    """Shut the runtime down and build it again from the package files on disk.

    Refused while a run or a check run is active. Works against both backends.
    """
    payload = get_client().runtime_reload(reason)
    if output.get_mode().value == "json":
        output.emit_json(payload.model_dump(mode="json"))
        return
    output.info(f"reloaded; {len(payload.registered)} workflow(s) registered: {', '.join(payload.registered)}")


@app.command("sim-speedup")
def runtime_sim_speedup(
    sim_speedup: str = typer.Argument(
        "", help=f"0.1 to 1000 (1 is real time), or {NO_WAITING!r} for no waiting. Leave it out to read the default.",
    ),
) -> None:
    """Read or set the server's default sim speed-up. Works against both backends.

    A command sent by hand to a simulated device waits at it, and a sim run that names no speed-up starts at it.
    A change applies from the next command and the next run. A restart goes back to the configured default.
    """
    client = get_client()
    if sim_speedup.strip() == "":
        payload = client.default_sim_speedup()
    else:
        try:
            wanted = parse_default_sim_speedup(sim_speedup, 1.0)
        except ValueError as exc:
            raise typer.BadParameter(str(exc)) from exc
        payload = client.set_default_sim_speedup(wanted)
    if output.get_mode().value == "json":
        output.emit_json(payload.model_dump(mode="json"))
        return
    shown = NO_WAITING if payload.sim_speedup is None else f"{payload.sim_speedup:g}"
    output.info(f"default sim_speedup={shown} ({payload.message})")
