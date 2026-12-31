"""Every teachpoint is taught holding the teaching plate; other labware is gripped higher or lower by the difference."""

import json
from dataclasses import fields
from collections.abc import Callable

import pytest
from cheshire_drivers.move_parameters import MoveParameterPatch
from cheshire_drivers.teachpoints import CartesianCoordinates, Teachpoint

from orca.events.event_bus import EventBus
from orca.resource_models.grip_height import TEACHING_PLATE, NoGripHeightForThisLabware
from orca.resource_models.move_parameters import MoveParameterEditRefused, reject_a_labware_z_offset, resolve_move_parameters
from orca.resource_models.plate_pad import PlatePad
from orca.driver_management.drivers.human_transfer import HumanTransfer
from orca.resource_models.transporter import Transporter
from orca.runtime.setup_file_stores import GripProfileFileStore
from orca.runtime.setup_files import SetupFileError
from orca.runtime.system_build import Topology
from orca.sdk.build import build_system_over
from tests.memory_activity import memory_labware_service, memory_ops_store, memory_unsaved_positions
from tests.setup_package import fresh_grip_profiles, fresh_root, package_stores
from tests.test_helpers import create_test_transporter, with_the_packages_grip_profiles

FALCON = MoveParameterPatch(resource_height=14.4, grip_distance_from_top=2.0)
DEEP_WELL = MoveParameterPatch(resource_height=41.3, grip_distance_from_top=19.1)


def _teachpoint(by_labware: dict[str, MoveParameterPatch] | None = None) -> Teachpoint:
    return Teachpoint(
        position_id="nest_1",
        coordinates=CartesianCoordinates(x=1.0, y=2.0, z=3.0, yaw=0.0, pitch=90.0, roll=-180.0),
        orientation="left",
        by_labware=by_labware,
    )


def _carrying(
    labware_type: str, labware: MoveParameterPatch | None, *, teachpoint: Teachpoint | None = None,
    carry: MoveParameterPatch | None = None, defaults: MoveParameterPatch | None = None,
) -> tuple[float, str]:
    resolved = resolve_move_parameters(defaults or MoveParameterPatch(), teachpoint or _teachpoint(), labware, labware_type, carry)
    return resolved.parameters.z_offset, resolved.sources["z_offset"]


def test_the_teaching_plate_is_gripped_where_it_was_taught() -> None:
    its_profile = MoveParameterPatch(resource_height=14.2, grip_distance_from_top=7.1)

    assert _carrying(TEACHING_PLATE.labware_type, its_profile) == (0.0, "teaching_plate")


def test_a_lab_that_carries_only_the_teaching_plate_needs_no_grip_profile() -> None:
    assert _carrying(TEACHING_PLATE.labware_type, None) == (0.0, "teaching_plate")


def test_the_teaching_plate_is_held_at_its_known_grip_depth_with_no_grip_profile() -> None:
    resolved = resolve_move_parameters(MoveParameterPatch(), _teachpoint(), None, TEACHING_PLATE.labware_type)

    assert (resolved.parameters.resource_height, resolved.parameters.grip_distance_from_top) == (14.2, 7.1)
    assert resolved.sources["grip_distance_from_top"] == "labware"


def test_a_grip_profile_for_the_teaching_plate_overrules_its_known_grip_depth() -> None:
    resolved = resolve_move_parameters(
        MoveParameterPatch(), _teachpoint(), MoveParameterPatch(grip_distance_from_top=5.0), TEACHING_PLATE.labware_type,
    )

    assert (resolved.parameters.grip_distance_from_top, resolved.parameters.z_offset) == (5.0, pytest.approx(7.1 - 5.0))


def test_the_teaching_plate_gripped_at_another_depth_for_one_plate_moves_by_the_difference() -> None:
    its_profile = MoveParameterPatch(resource_height=14.2, grip_distance_from_top=7.1)

    z_offset, _ = _carrying(TEACHING_PLATE.labware_type, its_profile, carry=MoveParameterPatch(grip_distance_from_top=3.0))

    assert z_offset == pytest.approx(7.1 - 3.0)


def test_a_lid_raises_what_the_arm_clears_but_not_where_it_grips() -> None:
    """A carry height covers the lid on top; the jaws still close on the plate body below it."""
    lidded = MoveParameterPatch(resource_height=20.4)

    z_offset, _ = _carrying("falcon_96", FALCON, carry=lidded)

    assert z_offset == pytest.approx((14.4 - 2.0) - (14.2 - 7.1))


def test_a_mover_that_does_not_grip_at_a_taught_height_needs_no_grip_depth() -> None:
    resolved = resolve_move_parameters(
        MoveParameterPatch(), _teachpoint(), MoveParameterPatch(resource_height=14.4), "falcon_96", None,
        grips_at_its_taught_height=False,
    )

    assert resolved.sources["z_offset"] != "teaching_plate"


def test_a_falcon_plate_is_gripped_by_the_difference_in_jaw_height_above_the_seat() -> None:
    z_offset, source = _carrying("falcon_96", FALCON)

    assert z_offset == pytest.approx((14.4 - 2.0) - (14.2 - 7.1))
    assert source == "teaching_plate"


def test_a_deep_well_plate_is_gripped_far_higher() -> None:
    z_offset, _ = _carrying("deep_well", DEEP_WELL)

    assert z_offset == pytest.approx((41.3 - 19.1) - (14.2 - 7.1))


def test_a_z_offset_for_this_labware_at_this_position_wins() -> None:
    teachpoint = _teachpoint(by_labware={"deep_well": MoveParameterPatch(z_offset=4.0)})

    assert _carrying("deep_well", DEEP_WELL, teachpoint=teachpoint) == (4.0, "site_labware")


def test_a_z_offset_for_this_one_plate_wins() -> None:
    assert _carrying("deep_well", DEEP_WELL, carry=MoveParameterPatch(z_offset=6.0)) == (6.0, "carry")


def test_a_grip_depth_set_for_this_labware_at_this_position_is_used() -> None:
    teachpoint = _teachpoint(by_labware={"deep_well": MoveParameterPatch(grip_distance_from_top=10.0)})

    z_offset, _ = _carrying("deep_well", DEEP_WELL, teachpoint=teachpoint)

    assert z_offset == pytest.approx((41.3 - 10.0) - (14.2 - 7.1))


def test_an_arm_wide_z_offset_does_not_reach_a_move_carrying_labware() -> None:
    assert _carrying("falcon_96", FALCON, defaults=MoveParameterPatch(z_offset=9.0))[1] == "teaching_plate"


def test_a_move_carrying_nothing_keeps_the_arm_s_z_offset() -> None:
    resolved = resolve_move_parameters(MoveParameterPatch(z_offset=9.0), _teachpoint())

    assert (resolved.parameters.z_offset, resolved.sources["z_offset"]) == (9.0, "defaults")


def test_labware_with_no_grip_depth_is_gripped_half_way_down() -> None:
    z_offset, source = _carrying("falcon_96", MoveParameterPatch(resource_height=14.4))

    assert (z_offset, source) == (pytest.approx((14.4 - 7.2) - (14.2 - 7.1)), "teaching_plate")


def test_labware_with_no_height_of_its_own_is_refused_not_given_the_seed_s() -> None:
    with pytest.raises(NoGripHeightForThisLabware, match="'falcon_96' has no resource_height"):
        _carrying("falcon_96", MoveParameterPatch(grip_distance_from_top=2.0))


def test_a_grip_profile_refuses_a_z_offset_of_its_own() -> None:
    with pytest.raises(MoveParameterEditRefused, match="Set grip_distance_from_top instead"):
        reject_a_labware_z_offset(MoveParameterPatch(z_offset=2.0))


FALCON_TYPE = "Cor_Falcon_96_wellplate_340ul_Fb_Black"
UNMEASURED_TYPE = "Cor_96_wellplate_2mL_Vb"


def test_the_teaching_plate_is_the_costar_96_and_no_topology_names_another() -> None:
    assert TEACHING_PLATE.labware_type == "Cor_96_wellplate_360ul_Fb"
    assert "teaching_plate" not in {field.name for field in fields(Topology)}


@pytest.mark.asyncio
async def test_the_teaching_plate_s_height_is_its_catalog_height() -> None:
    assert (await package_stores().labware_catalog().get(TEACHING_PLATE.labware_type)).size_z == TEACHING_PLATE.height


@pytest.mark.asyncio
async def test_a_built_arm_carries_the_teaching_plate_in_a_lab_with_no_grip_profiles() -> None:
    arm = Transporter("arm")
    topology = Topology(locations={"pad": PlatePad("pad")}, transporters=[arm])
    await build_system_over(
        name="teaching plate", topology=topology, stores=package_stores(), event_bus=EventBus(),
        ops_history_store=memory_ops_store(), labware_service=memory_labware_service(),
        unsaved_positions=memory_unsaved_positions(),
    )
    arm.bind_grip_profiles(fresh_grip_profiles())

    resolved = await arm.resolve_handling(_teachpoint(), TEACHING_PLATE.labware_type)

    assert (resolved.parameters.z_offset, resolved.sources["z_offset"]) == (0.0, "teaching_plate")


@pytest.mark.asyncio
async def test_an_arm_reads_a_height_the_grip_profile_leaves_out_from_the_catalog() -> None:
    """A plate reloaded from the store has no height of its own, so the catalog supplies it."""
    stores = package_stores()
    profiles = fresh_grip_profiles()
    await profiles.set(FALCON_TYPE, MoveParameterPatch(grip_distance_from_top=2.0))
    arm = Transporter("arm")
    arm.bind_grip_profiles(profiles)
    arm.bind_labware_catalog(stores.labware_catalog())
    falcon_height = (await stores.labware_catalog().get(FALCON_TYPE)).size_z

    resolved = await arm.resolve_handling(_teachpoint(), FALCON_TYPE)

    assert resolved.parameters.z_offset == pytest.approx((falcon_height - 2.0) - (14.2 - 7.1))


def _a_person() -> Transporter:
    return with_the_packages_grip_profiles(HumanTransfer("person"))


def _a_shuttle() -> Transporter:
    return create_test_transporter("shuttle", ["start", "end"], single_carriage=True)


@pytest.mark.asyncio
@pytest.mark.parametrize("mover", [_a_person, _a_shuttle], ids=["person", "shuttle"])
async def test_a_person_or_a_shuttle_carries_labware_with_no_grip_depth(mover: Callable[[], Transporter]) -> None:
    """Neither grips at a taught height, so neither needs a grip depth."""
    resolved = await mover().resolve_handling(_teachpoint(), UNMEASURED_TYPE)

    assert resolved.sources["z_offset"] != "teaching_plate"


@pytest.mark.asyncio
async def test_an_arm_grips_the_same_labware_half_way_down() -> None:
    arm = with_the_packages_grip_profiles(Transporter("arm"))
    catalog = package_stores().labware_catalog()
    arm.bind_labware_catalog(catalog)
    height = (await catalog.get(UNMEASURED_TYPE)).size_z

    resolved = await arm.resolve_handling(_teachpoint(), UNMEASURED_TYPE)

    assert resolved.parameters.z_offset == pytest.approx((height - height / 2) - (14.2 - 7.1))


@pytest.mark.asyncio
async def test_a_grip_profile_file_holding_a_z_offset_is_refused_when_it_loads() -> None:
    path = fresh_root() / "grip_profiles.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({FALCON_TYPE: {"z_offset": 2.5}}), encoding="utf-8")

    with pytest.raises(SetupFileError, match="grip_distance_from_top"):
        await GripProfileFileStore(path).list()
