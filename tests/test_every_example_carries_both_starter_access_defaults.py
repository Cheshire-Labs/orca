from pathlib import Path

import pytest
from pydantic import JsonValue, TypeAdapter

_EXAMPLES = sorted((Path(__file__).resolve().parent.parent / "examples").glob("*/access_configs.json"))
_CONFIGS: TypeAdapter[dict[str, dict[str, JsonValue]]] = TypeAdapter(dict[str, dict[str, JsonValue]])


def _starter(access_type: str) -> dict[str, JsonValue]:
    name = f"default_{access_type}"
    # On a shelf the vertical clearance is the lift inside it, under the shelf above.
    lift = 10.0 if access_type == "horizontal" else 20.0
    return {"access_type": access_type, "gripper_offset": 20.0, "horizontal_clearance": 100.0, "name": name, "vertical_clearance": lift}


def test_the_examples_folder_has_access_configs() -> None:
    assert {path.parent.name for path in _EXAMPLES} >= {"regrip_pad", "opentrons_flex_smc"}


@pytest.mark.parametrize("access_configs", _EXAMPLES, ids=lambda path: path.parent.name)
def test_an_example_carries_both_starter_access_defaults(access_configs: Path) -> None:
    configs = _CONFIGS.validate_json(access_configs.read_bytes())
    assert configs.get("default_vertical") == _starter("vertical")
    assert configs.get("default_horizontal") == _starter("horizontal")
