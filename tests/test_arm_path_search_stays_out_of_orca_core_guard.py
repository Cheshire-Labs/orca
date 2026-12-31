"""Guard: orca-core returns an arm's saved waypoints and holds no code that searches for a path.

The search for a path belongs to a hosted server. orca-core has `IArmPaths` and `StoredArmPaths`, and a
hosted server binds its own source with `Transporter.bind_arm_paths`.
"""

import re
from pathlib import Path

from cheshire_source_text import code_lines, python_files

_SRC = Path(__file__).resolve().parent.parent / "src" / "orca"
_PATH_SEARCH = re.compile(r"arm_path_planner|GeneratedArmPaths|SphereRoutes|IRouteProposer", re.IGNORECASE)


def names_of_the_path_search(source: str) -> list[str]:
    return [f"line {line.lineno}: {line.text.strip()}" for line in code_lines(source) if _PATH_SEARCH.search(line.text)]


def test_the_scanner_reports_an_import_and_a_use_of_the_path_search() -> None:
    assert names_of_the_path_search("from src.arm_path_planner.route import solve_route\n")
    assert names_of_the_path_search("arm.bind_arm_paths(GeneratedArmPaths(arm, saved, context, SphereRoutes()))\n")


def test_the_scanner_passes_the_stored_source_and_ignores_comments_and_strings() -> None:
    assert not names_of_the_path_search("self._arm_paths = StoredArmPaths(store, str(self))\n")
    assert not names_of_the_path_search("# see the arm_path_planner\nnote = 'GeneratedArmPaths'\n")


def test_nothing_in_orca_core_names_the_path_search() -> None:
    files = python_files(_SRC)
    assert files
    found = {str(path): hits for path in files if (hits := names_of_the_path_search(path.read_text(encoding="utf-8")))}
    assert not found
