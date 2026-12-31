"""Reading a plate side from a command line: a teachpoint's gripper_at, or the side a gripper holds."""

import typer
from cheshire_drivers.plate_side import PlateSide


def plate_side_option(value: str) -> PlateSide:
    try:
        return PlateSide(value.upper())
    except ValueError:
        raise typer.BadParameter(f"{value} is not one of ROW_A, ROW_LAST, COLUMN_1, COLUMN_LAST.") from None
