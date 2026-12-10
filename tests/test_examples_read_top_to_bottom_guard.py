"""Guard: an example workflow reads top to bottom as labware, actions, methods, threads, workflow.

A new user reads the examples first. Each file under `examples/*/workflows/` has the five section
headings in that order, each decorator sits under its own heading, and prose stays short. Read as text.
"""

import re
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
_SECTIONS = ("Labware", "Actions", "Methods", "Threads", "Workflow")
_HEADING = re.compile(r"^\s*# -{10,} (\w+)$")
_DECORATOR = re.compile(r"^\s*@orca\.(action|method|thread|workflow)\b")
_SECTION_OF = {"action": "Actions", "method": "Methods", "thread": "Threads", "workflow": "Workflow"}
_MAX_DOCSTRING_LINES = 10
_MAX_COMMENT_LINES = 2
_MAX_HELPER_LINES = 40


def _workflow_files() -> list[Path]:
    return sorted((_ROOT / "examples").glob("*/workflows/*.py"))


def _headings(lines: list[str]) -> list[tuple[int, str]]:
    return [(n, m.group(1)) for n, line in enumerate(lines, start=1) if (m := _HEADING.match(line))]


def _module_docstring_length(lines: list[str]) -> int:
    if not lines or not lines[0].startswith('"""'):
        return 0
    if lines[0].count('"""') == 2:
        return 1
    for n, line in enumerate(lines[1:], start=2):
        if '"""' in line:
            return n
    return len(lines)


def _longest_comment_block(lines: list[str]) -> tuple[int, int]:
    longest, at, run = 0, 0, 0
    for n, line in enumerate(lines, start=1):
        text = line.strip()
        run = run + 1 if text.startswith("#") and not _HEADING.match(line) else 0
        if run > longest:
            longest, at = run, n - run + 1
    return longest, at


def _actions_without_a_docstring(lines: list[str]) -> list[int]:
    missing: list[int] = []
    pending = False
    for n, line in enumerate(lines, start=1):
        if re.match(r"^\s*@orca\.action\b", line):
            pending = True
        elif pending and re.match(r"^\s*async def \w+\(.*\).*:\s*$", line):
            following = lines[n].strip() if n < len(lines) else ""
            if not following.startswith('"""'):
                missing.append(n)
            pending = False
    return missing


def problems(source: str) -> list[str]:
    """What stops a workflow file from reading top to bottom. Empty when it does."""
    lines = source.splitlines()
    found: list[str] = []
    headings = _headings(lines)
    names = [name for _, name in headings]
    if [name for name in names if name in _SECTIONS] != list(_SECTIONS):
        found.append(f"section headings are {names}; they must include {list(_SECTIONS)} in that order")
        return found
    start = {name: n for n, name in headings}
    end = {name: start[_SECTIONS[i + 1]] if i + 1 < len(_SECTIONS) else len(lines) + 1 for i, name in enumerate(_SECTIONS)}
    for n, line in enumerate(lines, start=1):
        decorator = _DECORATOR.match(line)
        if decorator:
            section = _SECTION_OF[decorator.group(1)]
            if not start[section] < n < end[section]:
                found.append(f"line {n}: @orca.{decorator.group(1)} is outside the {section} section")
    docstring = _module_docstring_length(lines)
    if docstring == 0:
        found.append("the file has no docstring saying what the assay does")
    if docstring > _MAX_DOCSTRING_LINES:
        found.append(f"the file's docstring is {docstring} lines; the limit is {_MAX_DOCSTRING_LINES}")
    longest, at = _longest_comment_block(lines)
    if longest > _MAX_COMMENT_LINES:
        found.append(f"line {at}: a comment runs {longest} lines; the limit is {_MAX_COMMENT_LINES}")
    if "Helpers" in start:
        build =next((n for n, line in enumerate(lines, start=1) if line.startswith("def build_workflow")), start["Actions"])
        helper_lines = build - start["Helpers"]
        if helper_lines > _MAX_HELPER_LINES:
            found.append(f"the Helpers section is {helper_lines} lines; the limit is {_MAX_HELPER_LINES}")
    for n in _actions_without_a_docstring(lines):
        found.append(f"line {n}: the action has no docstring saying what it does to the labware")
    return found


def test_every_example_workflow_reads_top_to_bottom() -> None:
    found = [
        f"{path.relative_to(_ROOT).as_posix()}: {problem}"
        for path in _workflow_files()
        for problem in problems(path.read_text(encoding="utf-8"))
    ]
    assert found == [], (
        "an example workflow must read as labware, actions, methods, threads, workflow, with short prose. "
        "Copy the layout of examples/custom_device/workflows/heat_a_plate.py:\n" + "\n".join(found)
    )


def test_the_scan_finds_the_example_workflows() -> None:
    assert "hamilton_smc_assay.py" in {path.name for path in _workflow_files()}


_GOOD = '''"""Shake a plate."""

import orca.orca as orca

# ---------------------------------------------------------------- Labware

plate = PlateTemplate("plate", labware_type="x")


def build_workflow(topology):
    shaker = topology.device("shaker", Shaker)

    # ------------------------------------------------------------ Actions
    # An action is one visit to one device.

    @orca.action(device=shaker, inputs=[plate])
    async def shake(ctx: ActionContext):
        """Shake for 5 seconds."""
        await ctx.device().shake(duration=5, speed=300)

    # ------------------------------------------------------------ Methods

    @orca.method
    async def shake_plate(ctx):
        yield shake

    # ------------------------------------------------------------ Threads

    @orca.thread(labware=plate, start="a", end="b")
    async def plate_thread(ctx):
        yield shake_plate

    # ------------------------------------------------------------ Workflow

    @orca.workflow(name="w")
    def workflow(wf):
        wf.start(plate_thread)

    return workflow
'''


def test_a_file_in_the_layout_passes() -> None:
    assert problems(_GOOD) == []


def test_a_missing_or_misordered_section_is_reported() -> None:
    no_methods = _GOOD.replace("    # ------------------------------------------------------------ Methods\n", "")
    assert len(problems(no_methods)) == 1
    swapped = _GOOD.replace("------------ Methods", "------------ X").replace("------------ Threads", "------------ Methods")
    swapped = swapped.replace("------------ X", "------------ Threads")
    assert len(problems(swapped)) == 1


def test_a_decorator_under_the_wrong_heading_is_reported() -> None:
    moved = _GOOD.replace("    @orca.method\n    async def shake_plate(ctx):\n        yield shake\n\n", "")
    moved = moved.replace("    @orca.workflow(name", "    @orca.method\n    async def shake_plate(ctx):\n        yield shake\n\n    @orca.workflow(name")
    assert problems(moved) == ["line 31: @orca.method is outside the Methods section"]


def test_a_long_docstring_and_a_long_comment_are_reported() -> None:
    long_docstring = _GOOD.replace('"""Shake a plate."""', '"""Shake a plate.\n' + "more\n" * 10 + '"""')
    assert problems(long_docstring) == ["the file's docstring is 12 lines; the limit is 10"]
    long_comment = _GOOD.replace("    # An action is one visit to one device.\n", "    # one\n    # two\n    # three\n")
    assert problems(long_comment) == ["line 14: a comment runs 3 lines; the limit is 2"]
    assert problems(_GOOD.replace('"""Shake a plate."""\n', "")) == ["the file has no docstring saying what the assay does"]


def test_an_action_without_a_docstring_is_reported() -> None:
    bare = _GOOD.replace('        """Shake for 5 seconds."""\n', "")
    assert problems(bare) == ["line 17: the action has no docstring saying what it does to the labware"]


def test_a_long_helpers_section_is_reported() -> None:
    helpers = "# ---------------------------------------------------------------- Helpers\n\n" + "x = 1\n" * 45 + "\n\n"
    assert problems(_GOOD.replace("def build_workflow", helpers + "def build_workflow")) == [
        "the Helpers section is 49 lines; the limit is 40"
    ]
    short = "# ---------------------------------------------------------------- Helpers\n\nx = 1\n\n\n"
    assert problems(_GOOD.replace("def build_workflow", short + "def build_workflow")) == []
