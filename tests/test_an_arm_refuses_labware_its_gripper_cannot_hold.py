"""An arm whose setup file states a grip range refuses labware gripped outside it, before it sends any command."""

import json
from pathlib import Path

import pytest
from cheshire_drivers.move_parameters import MoveParameterPatch

from orca.operations.error_mapping import pipeline_error
from orca.resource_models.device_error import GripOutOfRangeError
from orca.resource_models.location import Location
from orca.resource_models.transporter import Transporter
from orca.runtime.setup_file_stores import GripProfileFileStore
from orca.runtime.store_factory import default_package_root
from orca.resource_models.move_parameters import ResolvedMoveParameters
from orca.sdk.labware import LabwareInstance, PlateInstance, PlateTemplate, TubeInstance, TubeTemplate
from tests.labware_catalog import bundled_labware_catalog
from tests.setup_package import package_stores
from tests.test_helpers import create_test_transporter

_PLATE = "Cor_96_wellplate_360ul_Fb"
_VIAL_ARM: dict[str, float] = {"min_mm": 8.0, "max_mm": 30.0}
_PLATE_ARM: dict[str, float] = {"min_mm": 60.0, "max_mm": 130.0}


def _arm(grip_range: dict[str, float] | None, tmp_path: Path) -> Transporter:
    arm = create_test_transporter("robot1", ["pad1", "pad2"])
    if grip_range is not None:
        devices = default_package_root() / "devices"
        devices.mkdir(parents=True, exist_ok=True)
        (devices / "robot1.json").write_text(json.dumps({"grip_range": grip_range}), encoding="utf-8")
    arm.bind_device_setups(package_stores().device_setups())
    arm.bind_grip_profiles(GripProfileFileStore(tmp_path / "grip_profiles.json"))
    return arm


async def _handling(arm: Transporter, labware: LabwareInstance, position_id: str) -> ResolvedMoveParameters:
    """What a pick or place of this labware resolves, as `Transporter` resolves it for a run."""
    teachpoint = await arm.teachpoint_store.resolve(position_id)
    assert teachpoint is not None
    await arm.refuse_unless_it_can_hold(labware, position_id)
    return await arm.resolve_handling(
        teachpoint, labware.labware_type, labware.carry_override, labware.size_z, labware.grip_width,
    )


async def _a_tube() -> TubeInstance:
    template = TubeTemplate("sample", labware_type="Cor_Falcon_tube_15mL_Vb")
    await template.bind_catalog(bundled_labware_catalog())
    return await template.create_instance()


async def _a_plate() -> PlateInstance:
    template = PlateTemplate("assay", labware_type=_PLATE)
    await template.bind_catalog(bundled_labware_catalog())
    return await template.create_instance()


async def test_a_plate_arm_refuses_to_pick_a_tube_before_it_sends_a_command(tmp_path: Path) -> None:
    """No orca-client is connected here, so a command sent first would fail as offline, not as this refusal."""
    arm = _arm(_PLATE_ARM, tmp_path)
    pad = Location("pad1")
    await pad.place_labware(await _a_tube())

    with pytest.raises(GripOutOfRangeError) as refused:
        await arm.pick(pad)

    assert str(refused.value) == (
        "Arm 'robot1' cannot hold Cor_Falcon_tube_15mL_Vb: it is gripped at 17 mm, and the gripper holds "
        "60 to 130 mm (grip_range in devices/robot1.json). If the width is wrong, set resource_width in the "
        "labware's grip profile."
    )
    assert arm.labware is None


async def test_a_tube_with_no_grip_profile_is_gripped_at_its_diameter(tmp_path: Path) -> None:
    arm = _arm(None, tmp_path)
    tube = await _a_tube()

    handling = await _handling(arm, tube, "pad1")

    assert handling.parameters.resource_width == 17.0


async def test_a_grip_profile_for_a_tube_overrides_its_diameter(tmp_path: Path) -> None:
    arm = _arm(None, tmp_path)
    await GripProfileFileStore(tmp_path / "grip_profiles.json").set(
        "Cor_Falcon_tube_15mL_Vb", MoveParameterPatch(resource_width=16.2),
    )

    handling = await _handling(arm, await _a_tube(), "pad1")

    assert handling.parameters.resource_width == 16.2


async def test_a_vial_arm_holds_a_tube_and_refuses_a_plate(tmp_path: Path) -> None:
    arm = _arm(_VIAL_ARM, tmp_path)

    await _handling(arm, await _a_tube(), "pad1")
    with pytest.raises(GripOutOfRangeError, match="gripped at 75 mm.*holds 8 to 30 mm"):
        await _handling(arm, await _a_plate(), "pad1")


async def test_a_plate_arm_holds_a_plate(tmp_path: Path) -> None:
    arm = _arm(_PLATE_ARM, tmp_path)

    handling = await _handling(arm, await _a_plate(), "pad1")

    assert handling.parameters.resource_width == 75.0


async def test_an_arm_that_states_no_grip_range_holds_both(tmp_path: Path) -> None:
    arm = _arm(None, tmp_path)

    await _handling(arm, await _a_tube(), "pad1")
    await _handling(arm, await _a_plate(), "pad1")


async def test_asking_how_an_arm_would_hold_a_labware_type_is_never_refused(tmp_path: Path) -> None:
    """A question moves nothing, so a drawing of the lab can ask it of any arm."""
    arm = _arm(_VIAL_ARM, tmp_path)

    handling = await arm.resolve_handling_at("pad1", _PLATE)

    assert handling.parameters.resource_width == 75.0


def test_the_refusal_answers_rest_as_a_validation_error_with_the_numbers() -> None:
    answer = pipeline_error(GripOutOfRangeError("robot1", _PLATE, 75.0, 8.0, 30.0))

    assert answer is not None
    assert answer.code.value == "validation_error"
    assert answer.extras == {
        "device_id": "robot1", "labware_type": _PLATE, "width_mm": 75.0, "min_mm": 8.0, "max_mm": 30.0,
    }
