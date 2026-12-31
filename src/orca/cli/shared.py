"""Global CLI flags and `--vars` parsing shared by the root app and the command modules."""

from orca.cli import output
from orca.variables.errors import OptionValue


class _GlobalState:
    force: bool = False
    verbose: bool = False
    backend: str | None = None  # None = use precedence (env/config/auto); else "local" or "cloud"


STATE = _GlobalState()


def parse_vars(vars_str: str) -> dict[str, OptionValue]:
    """Parse `--vars KEY=VAL,KEY2=VAL2` into a dict. Best-effort value typing."""
    if not vars_str.strip():
        return {}
    result: dict[str, OptionValue] = {}
    for pair in vars_str.split(","):
        if "=" not in pair:
            output.fail(
                f"invalid --vars entry {pair!r}; expected KEY=VALUE",
                code=output.EXIT_USAGE,
            )
        k, _, v = pair.partition("=")
        k = k.strip()
        v = v.strip()
        if v.lower() == "true":
            result[k] = True
        elif v.lower() == "false":
            result[k] = False
        else:
            try:
                result[k] = int(v)
            except ValueError:
                try:
                    result[k] = float(v)
                except ValueError:
                    result[k] = v
    return result
