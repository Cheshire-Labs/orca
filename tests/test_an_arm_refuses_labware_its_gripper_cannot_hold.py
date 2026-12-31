"""An arm whose setup file states a grip range refuses labware gripped outside it, before it sends any command."""

import json

import pytest
from cheshire_drivers import CartesianCoordinates as C
from cheshire_drivers.move_parameters import MoveParameterPatch
from cheshire_drivers.plate_side import PlateSide
from cheshire_drivers.teachpoints import Teachpoint

from orca.operations.error_mapping import operator_answer
from orca.resource_models.device_error import GripOutOfRangeError
from orca.resource_models.location import Location
from orca.resource_models.transporter import Transporter
from orca.runtime.store_factory import default_package_root
from orca.resource_models.move_parameters import ResolvedMoveParameters
from orca.sdk.labware import LabwareInstance, PlateInstance, PlateTemplate, TubeInstance, TubeTemplate
from tests.labware_catalog import bundled_labware_catalog
from tests.setup_package import package_stores, with_teachpoints, write_teachpoints
from tests.test_helpers import create_test_transporter
from tests.arm_reach import pick_by_its_own_path

_PLATE = "Cor_96_wellplate_360ul_Fb"
_VIAL_ARM: dict[str, float] = {"min_mm": 8.0, "max_mm": 30.0}
_PLATE_ARM: dict[str, float] = {"min_mm": 60.0, "max_mm": 130.0}


def _arm(grip_range: dict[str, float] | None) -> Transporter:
    arm = create_test_transporter("robot1", ["pad1", "pad2"])
    if grip_range is not None:
        devices = default_package_root() / "devices"
        devices.mkdir(parents=True, exist_ok=True)
        (devices / "robot1.json").write_text(json.dumps({"grip_range": grip_range}), encoding="utf-8")
    arm.bind_device_setups(package_stores().device_setups())
    arm.bind_grip_profiles(package_stores().grip_profiles())
    return arm


async def _measured(labware_type: str, patch: MoveParameterPatch) -> None:
    """Adds `patch` to the type's grip profile in the test package, keeping its grip depth."""
    profiles = package_stores().grip_profiles()
    held = await profiles.get(labware_type) or MoveParameterPatch()
    await profiles.set(labware_type, held.model_copy(update=patch.model_dump(exclude_none=True)))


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


async def test_a_plate_arm_refuses_to_pick_a_tube_before_it_sends_a_command() -> None:
    """No orca-client is connected here, so a command sent first would fail as offline, not as this refusal."""
    arm = _arm(_PLATE_ARM)
    pad = Location("pad1")
    await pad.place_labware(await _a_tube())

    with pytest.raises(GripOutOfRangeError) as refused:
        await pick_by_its_own_path(arm, pad)

    assert str(refused.value) == (
        "Arm 'robot1' cannot hold Cor_Falcon_tube_15mL_Vb: it is gripped at 17 mm, and the gripper holds "
        "60 to 130 mm (grip_range in devices/robot1.json). If the width is wrong, set resource_width in the "
        "labware's grip profile."
    )
    assert arm.labware is None


async def test_a_tube_with_no_grip_profile_is_gripped_at_its_diameter() -> None:
    arm = _arm(None)
    tube = await _a_tube()

    handling = await _handling(arm, tube, "pad1")

    assert handling.parameters.resource_width == 17.0


async def test_a_grip_profile_for_a_tube_overrides_its_diameter() -> None:
    arm = _arm(None)
    await _measured("Cor_Falcon_tube_15mL_Vb", MoveParameterPatch(resource_width=16.2))

    handling = await _handling(arm, await _a_tube(), "pad1")

    assert handling.parameters.resource_width == 16.2


async def test_a_vial_arm_holds_a_tube_and_refuses_a_plate() -> None:
    arm = _arm(_VIAL_ARM)

    await _handling(arm, await _a_tube(), "pad1")
    with pytest.raises(GripOutOfRangeError, match="gripped at 75 mm.*holds 8 to 30 mm"):
        await _handling(arm, await _a_plate(), "pad1")


async def test_a_plate_arm_holds_a_plate() -> None:
    arm = _arm(_PLATE_ARM)

    handling = await _handling(arm, await _a_plate(), "pad1")

    assert handling.parameters.resource_width == 75.0


async def test_an_arm_that_states_no_grip_range_holds_both() -> None:
    arm = _arm(None)

    await _handling(arm, await _a_tube(), "pad1")
    await _handling(arm, await _a_plate(), "pad1")


async def test_asking_how_an_arm_would_hold_a_labware_type_is_never_refused_for_the_grip_range() -> None:
    """A question moves nothing, so a drawing of the lab can ask it of any arm whose grip range the labware is outside."""
    arm = _arm(_VIAL_ARM)

    handling = await arm.resolve_handling_at("pad1", _PLATE)

    assert handling.parameters.resource_width == 75.0


def test_the_refusal_answers_rest_as_a_validation_error_with_the_numbers() -> None:
    answer = operator_answer(GripOutOfRangeError("robot1", _PLATE, 75.0, 8.0, 30.0))

    assert answer is not None
    assert answer.code.value == "validation_error"
    assert answer.extras == {
        "device_id": "robot1", "labware_type": _PLATE, "width_mm": 75.0, "min_mm": 8.0, "max_mm": 30.0,
    }


def _taught_at_pad2_by_a_row_side(arm: Transporter) -> Transporter:
    return with_teachpoints(arm, write_teachpoints(package_stores(), "robot1", [
        Teachpoint("pad1", C(100, 200, 300, 0, 90, 180), orientation="right", gripper_at=PlateSide.COLUMN_1),
        Teachpoint("pad2", C(200, 200, 300, 0, 90, 180), orientation="right", gripper_at=PlateSide.ROW_A),
    ]))


async def test_a_grip_by_a_row_side_is_checked_at_the_labware_length() -> None:
    """A row side holds a plate across its length, so a 75 mm wide, 150 mm long plate is too long for 60 to 130 mm."""
    arm = _taught_at_pad2_by_a_row_side(_arm(_PLATE_ARM))
    await _measured(_PLATE, MoveParameterPatch(resource_length=150.0))
    plate = await _a_plate()

    await arm.refuse_unless_it_can_hold(plate, "pad1")
    with pytest.raises(GripOutOfRangeError, match="gripped at 150 mm"):
        await arm.refuse_unless_it_can_hold(plate, "pad2")


async def test_planning_a_route_never_applies_an_arm_grip_range() -> None:
    """Another arm's route may carry labware this arm cannot hold; only a move this arm makes is refused."""
    arm = _taught_at_pad2_by_a_row_side(_arm(_PLATE_ARM))

    assert await arm.sites_without_a_row_side_jaw_width(await _a_tube()) == frozenset()


async def test_planning_a_route_never_needs_a_grip_depth() -> None:
    """Planning asks only for jaw widths, never a grip depth."""
    arm = _taught_at_pad2_by_a_row_side(_arm(None))
    template = PlateTemplate("deep", labware_type="Cor_96_wellplate_2mL_Vb")
    await template.bind_catalog(bundled_labware_catalog())

    assert await arm.sites_without_a_row_side_jaw_width(await template.create_instance()) == frozenset({"pad2"})


async def test_a_tube_grip_profile_width_holds_from_a_row_side_too() -> None:
    """A tube has no sides, so the width its profile states is its jaw width from every gripper side."""
    arm = _taught_at_pad2_by_a_row_side(_arm({"min_mm": 8.0, "max_mm": 16.5}))
    await _measured("Cor_Falcon_tube_15mL_Vb", MoveParameterPatch(resource_width=16.2))
    tube = await _a_tube()

    await arm.refuse_unless_it_can_hold(tube, "pad1")
    await arm.refuse_unless_it_can_hold(tube, "pad2")
