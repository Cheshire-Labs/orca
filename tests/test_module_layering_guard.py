"""Guard: the layer order, one rule added each time the code has no violation of it left.

Read as text through `cheshire_source_text`, which blanks strings and comments and joins bracket continuations.

- No `orca` import sits inside a function or class in `workflow_models/`, `system/` or `resource_models/`.
- Nothing in `resource_models/`, `devices/`, `state/`, `driver_management/` or `device_commands/` imports the engine,
  the system, the runtime, the operations, the API, the CLI, the daemon or the SDK.
- Nothing in `workflow_models/` or `spawn/` imports the runtime, the operations, the API, the CLI, the daemon, the SDK,
  or a part of `system/` outside routing and reservations.
- Nothing in `events/` imports an `orca` package outside the foundation layer (`events`, `variables`, `modes`,
  `config`, `async_util`, `operator_error`, `str_enum`).
- Nothing from the system layer down imports `orca.gateway`.
- In `runtime/`, only `startup.py` and the stores import `orca.gateway`.
"""

import re
from collections.abc import Callable
from pathlib import Path

from cheshire_source_text import CodeLine, code_lines, code_lines_of, python_files

_SRC = Path(__file__).resolve().parent.parent / "src" / "orca"

_IMPORTS_ORCA = re.compile(r"^(?:from\s+orca\b|import\s+orca\b)")
_NO_INDENTED_IMPORTS_IN = ("workflow_models/", "system/", "resource_models/")

_RESOURCE_LAYER = ("resource_models/", "devices/", "state/", "driver_management/", "device_commands/")
_FOUNDATION = "events|variables|modes|config|async_util|operator_error|str_enum"
_OUTER_MODULES = "testing|orca|store_contract"
_RESOURCE_PACKAGES = "resource_models|devices|state|driver_management|device_commands"


# `from orca import a, b` where some name is not in `allowed`. A name re-exported from orca/__init__ counts.
def _from_orca_import_other_than(allowed: str) -> str:
    return rf"from\s+orca\s+import\s+\(?\s*(?:(?:{allowed})(?:\s+as\s+\w+)?\s*,\s*)*(?!(?:{allowed})\b)(?:\w+|\*)"


_HIGHER_PACKAGES = f"workflow_models|system|runtime|operations|api|cli|daemon|sdk|{_OUTER_MODULES}"
_IMPORTS_A_HIGHER_PACKAGE = re.compile(
    rf"^(?:from\s+orca\.(?:{_HIGHER_PACKAGES})\b|import\s+.*\borca\.(?:{_HIGHER_PACKAGES})\b"
    rf"|{_from_orca_import_other_than(f'{_RESOURCE_PACKAGES}|{_FOUNDATION}')})"
)

_ENGINE = ("workflow_models/", "spawn/")
_ABOVE_THE_ENGINE = f"runtime|operations|api|cli|daemon|sdk|{_OUTER_MODULES}"
_ROUTING = "reservation_manager|system_map|plate_routes"
_IMPORTS_ABOVE_THE_ENGINE = re.compile(
    rf"^(?:from\s+orca\.(?:{_ABOVE_THE_ENGINE})\b|import\s+.*\borca\.(?:{_ABOVE_THE_ENGINE})\b"
    rf"|{_from_orca_import_other_than(f'workflow_models|spawn|plugins|{_RESOURCE_PACKAGES}|{_FOUNDATION}')}"
    rf"|from\s+orca\.system\.(?!(?:{_ROUTING})\b)|import\s+.*\borca\.system\.(?!(?:{_ROUTING})\b)"
    rf"|import\s+.*\borca\.system\b(?!\.)"
    rf"|from\s+orca\.system\s+import\s+\(?\s*(?:(?:{_ROUTING})(?:\s+as\s+\w+)?\s*,\s*)*(?!(?:{_ROUTING})\b)(?:\w+|\*))"
)

_IMPORTS_ABOVE_THE_FOUNDATION = re.compile(
    rf"^(?:from\s+orca\.(?!(?:{_FOUNDATION})\b)\w+|import\s+.*\borca\.(?!(?:{_FOUNDATION})\b)\w+"
    rf"|from\s+orca\s+import\s+\(?\s*(?:(?:{_FOUNDATION})(?:\s+as\s+\w+)?\s*,\s*)*(?!(?:{_FOUNDATION})\b)\w+)"
)
_BELOW_THE_GATEWAY = (
    "system/", "workflow_models/", "spawn/", "plugins/", *_RESOURCE_LAYER,
    "events/", "variables/", "modes/", "config.py", "async_util.py",
)
_IMPORTS_THE_GATEWAY = re.compile(
    r"^(?:from\s+orca\.gateway\b|import\s+.*\borca\.gateway\b|from\s+orca\s+import\s+.*\bgateway\b)"
)
_RUNTIME_FILES_THAT_MAY_IMPORT_THE_GATEWAY = (
    "runtime/startup.py", "runtime/db/", "runtime/sqlite_", "runtime/sql_", "runtime/activity_database.py",
    "runtime/setup_file_stores.py",
)

Rule = Callable[[str, list[CodeLine]], list[str]]


def _indented_imports(relative: str, lines: list[CodeLine]) -> list[str]:
    if not relative.startswith(_NO_INDENTED_IMPORTS_IN):
        return []
    return [f"{relative}:{line.lineno}: {line.text}" for line in lines if line.indent > 0 and _IMPORTS_ORCA.match(line.text)]


def _imports_of_a_higher_layer(relative: str, lines: list[CodeLine]) -> list[str]:
    if not relative.startswith(_RESOURCE_LAYER):
        return []
    return [f"{relative}:{line.lineno}: {line.text}" for line in lines if _IMPORTS_A_HIGHER_PACKAGE.match(line.text)]


def _imports_above_the_engine(relative: str, lines: list[CodeLine]) -> list[str]:
    if not relative.startswith(_ENGINE):
        return []
    return [f"{relative}:{line.lineno}: {line.text}" for line in lines if _IMPORTS_ABOVE_THE_ENGINE.match(line.text)]


def _imports_above_the_foundation(relative: str, lines: list[CodeLine]) -> list[str]:
    if not relative.startswith("events/"):
        return []
    return [f"{relative}:{line.lineno}: {line.text}" for line in lines if _IMPORTS_ABOVE_THE_FOUNDATION.match(line.text)]


def _imports_of_the_gateway(relative: str, lines: list[CodeLine]) -> list[str]:
    if not relative.startswith(_BELOW_THE_GATEWAY):
        return []
    return [f"{relative}:{line.lineno}: {line.text}" for line in lines if _IMPORTS_THE_GATEWAY.match(line.text)]


def _runtime_imports_of_the_gateway(relative: str, lines: list[CodeLine]) -> list[str]:
    if not relative.startswith("runtime/") or relative.startswith(_RUNTIME_FILES_THAT_MAY_IMPORT_THE_GATEWAY):
        return []
    return [f"{relative}:{line.lineno}: {line.text}" for line in lines if _IMPORTS_THE_GATEWAY.match(line.text)]


def _scan_the_tree(rule: Rule) -> list[str]:
    found: list[str] = []
    for path in python_files(_SRC):
        found += rule(path.relative_to(_SRC).as_posix(), code_lines_of(path))
    return found


def test_no_orca_import_is_written_inside_a_function_in_the_engine_system_or_resources() -> None:
    found = _scan_the_tree(_indented_imports)
    assert found == [], (
        "an `orca` import inside a function or class in workflow_models/, system/ or resource_models/. "
        "Move it to the top of the file; if that makes a cycle, move the name it imports down a layer:\n"
        + "\n".join(found)
    )


def test_the_resource_layer_imports_nothing_above_it() -> None:
    found = _scan_the_tree(_imports_of_a_higher_layer)
    assert found == [], (
        "a file in resource_models/, devices/, state/, driver_management/ or device_commands/ imports a higher layer. "
        "Move the name it needs down, or the code that needs it up:\n" + "\n".join(found)
    )


def test_the_engine_imports_nothing_above_it_but_routing_and_reservations() -> None:
    found = _scan_the_tree(_imports_above_the_engine)
    assert found == [], (
        "a file in workflow_models/ or spawn/ imports the runtime, a higher layer, or a part of system/ outside "
        "routing and reservations. Move the name it needs down, or the code that needs it up:\n" + "\n".join(found)
    )


def test_events_imports_nothing_above_the_foundation_layer() -> None:
    found = _scan_the_tree(_imports_above_the_foundation)
    assert found == [], (
        "a file in events/ imports a package above the foundation layer. "
        "Move the class that needs it up into that layer:\n" + "\n".join(found)
    )


def test_nothing_from_the_system_layer_down_imports_the_gateway() -> None:
    found = _scan_the_tree(_imports_of_the_gateway)
    assert found == [], (
        "a file in system/ or a lower layer imports orca.gateway. "
        "Move the name it needs into orca.device_commands, or the code that needs it up:\n" + "\n".join(found)
    )


def test_runtime_imports_the_gateway_only_in_startup_and_the_stores() -> None:
    found = _scan_the_tree(_runtime_imports_of_the_gateway)
    assert found == [], (
        "a file in runtime/ other than startup.py and the stores imports orca.gateway. "
        "Type it against orca.device_commands.gateway_interfaces, or move that code into startup.py:\n"
        + "\n".join(found)
    )


def test_every_folder_the_rules_name_holds_python_files() -> None:
    for folder in (*_NO_INDENTED_IMPORTS_IN, *_RESOURCE_LAYER, *_ENGINE, *_BELOW_THE_GATEWAY):
        assert any((_SRC / folder).rglob("*.py")) or (_SRC / folder).is_file(), folder
    relatives = [path.relative_to(_SRC).as_posix() for path in python_files(_SRC)]
    for prefix in _RUNTIME_FILES_THAT_MAY_IMPORT_THE_GATEWAY:
        assert any(relative.startswith(prefix) for relative in relatives), prefix


def test_the_indented_import_rule_fires_on_an_import_inside_a_function() -> None:
    source = "def f():\n    from orca.runtime.x import Y\n    return Y\n"
    assert len(_indented_imports("workflow_models/a.py", code_lines(source))) == 1
    assert len(_indented_imports("system/a.py", code_lines("class C:\n    import orca.foo\n"))) == 1
    assert len(_indented_imports("resource_models/a.py", code_lines("if x:\n    from orca import y\n"))) == 1


def test_the_indented_import_rule_fires_on_a_bracketed_import_inside_a_function() -> None:
    source = "def f():\n    from orca.runtime.x import (\n        Y,\n        Z,\n    )\n"
    assert len(_indented_imports("system/a.py", code_lines(source))) == 1


def test_the_indented_import_rule_passes_a_top_level_import_and_text_that_only_mentions_one() -> None:
    assert _indented_imports("workflow_models/a.py", code_lines("from orca.runtime.x import Y\n")) == []
    quoted = 'def f():\n    """\n    from orca.runtime.x import Y\n    """\n    # from orca.runtime.x import Y\n'
    assert _indented_imports("workflow_models/a.py", code_lines(quoted)) == []
    assert _indented_imports("workflow_models/a.py", code_lines("def f():\n    from other import orca_thing\n")) == []


def test_the_indented_import_rule_ignores_packages_it_does_not_cover() -> None:
    source = "def f():\n    from orca.runtime.x import Y\n"
    assert _indented_imports("runtime/a.py", code_lines(source)) == []


def test_the_higher_layer_rule_fires_on_each_package_it_names() -> None:
    for package in ("workflow_models", "system", "runtime", "operations", "api", "cli", "daemon", "sdk"):
        source = f"from orca.{package}.thing import Name\n"
        assert len(_imports_of_a_higher_layer("resource_models/a.py", code_lines(source))) == 1, package
    assert len(_imports_of_a_higher_layer("devices/a.py", code_lines("import orca.system.system\n"))) == 1
    assert len(_imports_of_a_higher_layer("state/a.py", code_lines("from orca import sdk\n"))) == 1
    assert len(_imports_of_a_higher_layer("driver_management/a.py", code_lines("from orca import (\n    cli,\n)\n"))) == 1
    assert len(_imports_of_a_higher_layer("state/a.py", code_lines("from orca import config, sdk\n"))) == 1
    assert len(_imports_of_a_higher_layer("state/a.py", code_lines("import orca.config, orca.sdk\n"))) == 1
    for source in ("from orca.testing import Name\n", "import orca.orca\n", "from orca import Topology\n"):
        assert len(_imports_of_a_higher_layer("devices/a.py", code_lines(source))) == 1, source
    indented = "def f():\n    from orca.operations.x import Y\n"
    assert len(_imports_of_a_higher_layer("state/a.py", code_lines(indented))) == 1


def test_the_higher_layer_rule_passes_an_import_of_its_own_layer_or_below() -> None:
    for source in (
        "from orca.resource_models.labware import LabwareInstance\n",
        "from orca.events.event_bus import EventBus\n",
        "from orca.systems_of_units import Name\n",
        "from orca.api_keys import Name\n",
        "from orca import config\n",
    ):
        assert _imports_of_a_higher_layer("resource_models/a.py", code_lines(source)) == [], source


def test_the_higher_layer_rule_ignores_a_package_it_does_not_cover() -> None:
    assert _imports_of_a_higher_layer("workflow_models/a.py", code_lines("from orca.system.x import Y\n")) == []
    assert _imports_of_a_higher_layer("runtime/a.py", code_lines("from orca.operations.x import Y\n")) == []


def test_the_engine_rule_fires_on_the_runtime_a_higher_layer_and_the_rest_of_system() -> None:
    for source in (
        "from orca.runtime.recoverable_timeout import time_limit\n",
        "from orca.sdk.build import add_workflow_template\n",
        "import orca.operations.x\n",
        "from orca.system.thread_manager import ThreadManager\n",
        "from orca.system.system_interface import ISystem\n",
        "import orca.system.system\n",
        "from orca import system\n",
        "from orca import (\n    runtime,\n)\n",
        "from orca.system import system_interface\n",
        "from orca.system import plate_routes, system_interface\n",
        "from orca.system import (\n    system_map,\n    system,\n)\n",
        "from orca.system import *\n",
        "import orca.system\n",
        "import orca.system as s\n",
        "from orca.testing import Name\n",
        "import orca.orca\n",
        "from orca.store_contract import Name\n",
        "from orca import Topology\n",
        "from orca import modes, runtime\n",
        "def f():\n    from orca.system.system import System\n",
    ):
        assert len(_imports_above_the_engine("workflow_models/a.py", code_lines(source))) == 1, source
    assert len(_imports_above_the_engine("spawn/a.py", code_lines("from orca.runtime.x import Y\n"))) == 1


def test_the_engine_rule_passes_routing_its_own_layer_and_below() -> None:
    for source in (
        "from orca.system.reservation_manager.errors import IThreadIncidentDeclarer\n",
        "from orca.system.system_map import SystemMap\n",
        "from orca.system.plate_routes import ArmReach\n",
        "from orca.system import plate_routes\n",
        "from orca.system import (\n    plate_routes,\n    system_map as m,\n)\n",
        "import orca.system.system_map\n",
        "from orca import modes, plugins\n",
        "from orca.workflow_models.status_enums import ActionStatus\n",
        "from orca.device_commands.time_limit import time_limit\n",
        "from orca.systems_of_units import Name\n",
        "from orca.runtimes import Name\n",
        "# from orca.runtime.x import Y\n",
    ):
        assert _imports_above_the_engine("workflow_models/a.py", code_lines(source)) == [], source


def test_the_engine_rule_ignores_packages_it_does_not_cover() -> None:
    assert _imports_above_the_engine("system/a.py", code_lines("from orca.runtime.x import Y\n")) == []


def test_the_foundation_rule_fires_on_an_import_of_each_kind_of_higher_package() -> None:
    for source in (
        "from orca.system.system_interface import ISystem\n",
        "from orca.workflow_models.status_enums import ActionStatus\n",
        "from orca.state.clock import utc_now\n",
        "import orca.runtime.x\n",
        "from orca import system\n",
        "from orca import events, system\n",
        "from orca import config as c, system as s\n",
        "import orca.events, orca.system\n",
        "from orca import (\n    system,\n)\n",
        "def f():\n    from orca.operations.x import Y\n",
    ):
        assert len(_imports_above_the_foundation("events/a.py", code_lines(source))) == 1, source


def test_the_foundation_rule_passes_an_import_of_the_foundation_layer_and_lookalike_names() -> None:
    for source in (
        "from orca.events.event_bus import EventBus\n",
        "from orca.modes.run_modes import WorkflowRunMode\n",
        "from orca.variables.x import Y\n",
        "from orca.config import Settings\n",
        "from orca import config\n",
        "from orca import events, modes\n",
        "from orca import (\n    events,\n    config as c,\n)\n",
        "from other import orca_thing\n",
    ):
        assert _imports_above_the_foundation("events/a.py", code_lines(source)) == [], source


def test_the_foundation_rule_ignores_packages_it_does_not_cover() -> None:
    assert _imports_above_the_foundation("runtime/a.py", code_lines("from orca.system.x import Y\n")) == []


def test_the_gateway_rule_fires_on_each_way_of_importing_it() -> None:
    assert len(_imports_of_the_gateway("system/a.py", code_lines("from orca.gateway.controller import X\n"))) == 1
    assert len(_imports_of_the_gateway("device_commands/a.py", code_lines("import orca.gateway.device_gateway\n"))) == 1
    assert len(_imports_of_the_gateway("events/a.py", code_lines("from orca import gateway\n"))) == 1
    assert len(_imports_of_the_gateway("config.py", code_lines("from orca import (\n    config,\n    gateway,\n)\n"))) == 1
    indented = "def f():\n    from orca.gateway.x import Y\n"
    assert len(_imports_of_the_gateway("workflow_models/a.py", code_lines(indented))) == 1


def test_the_gateway_rule_passes_the_device_command_package_and_text_that_only_mentions_the_gateway() -> None:
    for source in (
        "from orca.device_commands.exceptions import DeviceOfflineError\n",
        "from orca.gateway_names import Name\n",
        '"""from orca.gateway.controller import X"""\n',
        "# from orca.gateway.controller import X\n",
    ):
        assert _imports_of_the_gateway("system/a.py", code_lines(source)) == [], source


def test_the_gateway_rule_ignores_the_layers_allowed_to_import_it() -> None:
    for relative in ("runtime/a.py", "operations/a.py", "gateway/a.py", "daemon/a.py"):
        assert _imports_of_the_gateway(relative, code_lines("from orca.gateway.x import Y\n")) == [], relative


def test_the_runtime_gateway_rule_fires_on_runtime_files_outside_startup_and_the_stores() -> None:
    for relative, source in (
        ("runtime/system_runtime.py", "from orca.gateway.device_gateway import DeviceGateway\n"),
        ("runtime/operator/commands.py", "from orca import gateway\n"),
        ("runtime/facades/devices.py", "import orca.gateway.controller\n"),
        ("runtime/server_parts.py", "def f():\n    from orca.gateway.x import Y\n"),
    ):
        assert len(_runtime_imports_of_the_gateway(relative, code_lines(source))) == 1, relative


def test_the_runtime_gateway_rule_passes_startup_the_stores_and_the_gateway_interfaces() -> None:
    gateway_import = code_lines("from orca.gateway.device_gateway import DeviceGateway\n")
    for relative in ("runtime/startup.py", "runtime/db/models.py", "runtime/sqlite_stores.py", "runtime/setup_file_stores.py"):
        assert _runtime_imports_of_the_gateway(relative, gateway_import) == [], relative
    interfaces = code_lines("from orca.device_commands.gateway_interfaces import IDeviceGateway\n")
    assert _runtime_imports_of_the_gateway("runtime/system_runtime.py", interfaces) == []
    assert _runtime_imports_of_the_gateway("operations/a.py", gateway_import) == []
