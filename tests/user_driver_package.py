"""A user's own driver package, installed the way pip installs one: a module, and a dist-info folder that registers its classes."""

import sys
from pathlib import Path

import pytest

_MODULE = '''
from pydantic import BaseModel

from cheshire_drivers.interfaces import BaseDriver

REAL_COMMANDS: list[str] = []
SIM_COMMANDS: list[str] = []


class Reading(BaseModel):
    celsius: float


class _Heater(BaseDriver):
    commands: list[str]

    def __init__(self) -> None:
        self._ready = False
        self._target = 22.0

    @property
    def is_initialized(self) -> bool:
        return self._ready

    async def initialize(self) -> None:
        self._ready = True

    async def open(self) -> None:
        return None

    async def close(self) -> None:
        return None

    async def heat(self, celsius: float) -> None:
        self.commands.append(f"heat {celsius}")
        self._target = celsius

    async def temperature(self) -> Reading:
        self.commands.append("temperature")
        return Reading(celsius=self._target)


class HeaterDriver(_Heater):
    commands = REAL_COMMANDS

    def __init__(self, host: str) -> None:
        super().__init__()
        self.host = host


class SimHeaterDriver(_Heater):
    commands = SIM_COMMANDS

    def __init__(self, name: str) -> None:
        super().__init__()
        self.name = name


class NotADriver:
    pass
'''

_ENTRY_POINTS = """
[cheshire_drivers.custom_drivers]
bench_heater = bench_heater_package:HeaterDriver
bench_heater_sim = bench_heater_package:SimHeaterDriver
not_a_driver = bench_heater_package:NotADriver
"""

HEATER_ON_THE_LAB_PC_SETUP = (
    '{"real": {"type": "custom", "driver": "on_the_lab_pc", "connection": {"type": "tcp", "host": "10.0.0.7"}}, '
    '"sim": {"driver": "on_the_lab_pc_sim"}}'
)

HEATER_SETUP = (
    '{"real": {"type": "custom", "driver": "bench_heater", "connection": {"type": "tcp", "host": "10.0.0.7"}}, '
    '"sim": {"driver": "bench_heater_sim"}}'
)


def install_user_driver_package(folder: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Make `bench_heater_package` importable and registered until the test ends."""
    (folder / "bench_heater_package.py").write_text(_MODULE, encoding="utf-8")
    dist_info = folder / "bench_heater_package-1.0.dist-info"
    dist_info.mkdir()
    (dist_info / "METADATA").write_text("Metadata-Version: 2.1\nName: bench-heater-package\nVersion: 1.0\n", encoding="utf-8")
    (dist_info / "entry_points.txt").write_text(_ENTRY_POINTS, encoding="utf-8")
    monkeypatch.syspath_prepend(str(folder))
    monkeypatch.delitem(sys.modules, "bench_heater_package", raising=False)
