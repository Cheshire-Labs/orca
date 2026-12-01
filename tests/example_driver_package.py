"""Installs the custom_device example's driver package the way `pip install` would, until the test ends."""

import sys
from pathlib import Path

import pytest

DRIVER_PACKAGE = Path(__file__).resolve().parents[1] / "examples" / "custom_device" / "driver_package"
_ENTRY_POINTS_TABLE = '[project.entry-points."cheshire_drivers.custom_drivers"]'


def registered_drivers() -> dict[str, str]:
    """The name = "module:Class" lines under the entry point table of the example's pyproject.toml."""
    lines = (DRIVER_PACKAGE / "pyproject.toml").read_text(encoding="utf-8").splitlines()
    table = lines[lines.index(_ENTRY_POINTS_TABLE) + 1:]
    entries: dict[str, str] = {}
    for line in table:
        if not line.strip():
            break
        name, target = line.split("=", 1)
        entries[name.strip()] = target.strip().strip('"')
    return entries


def install_example_driver_package(folder: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    dist_info = folder / "my_lab_drivers-0.1.0.dist-info"
    dist_info.mkdir()
    (dist_info / "METADATA").write_text("Metadata-Version: 2.1\nName: my-lab-drivers\nVersion: 0.1.0\n", encoding="utf-8")
    entries = "\n".join(f"{name} = {target}" for name, target in registered_drivers().items())
    (dist_info / "entry_points.txt").write_text(f"[cheshire_drivers.custom_drivers]\n{entries}\n", encoding="utf-8")
    monkeypatch.syspath_prepend(str(folder))
    monkeypatch.syspath_prepend(str(DRIVER_PACKAGE))
    for module in [name for name in sys.modules if name.split(".")[0] == "my_lab_drivers"]:
        monkeypatch.delitem(sys.modules, module)
