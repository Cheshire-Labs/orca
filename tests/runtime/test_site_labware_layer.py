"""This labware, at this one position: the narrowest layer there is."""

from cheshire_drivers.move_parameters import MoveParameterPatch
from cheshire_drivers.teachpoints import AccessConfig, CartesianCoordinates, Teachpoint

from orca.resource_models.grip_height import TEACHING_PLATE
from orca.resource_models.move_parameters import resolve_move_parameters


# Gripped where the teaching plate is, so the worked-out grip height is zero.
_GRIPPED_LIKE_THE_TEACHING_PLATE = MoveParameterPatch(resource_height=14.2, grip_distance_from_top=7.1)


def _teachpoint(
    clearance: float = 20.0,
    by_labware: dict[str, MoveParameterPatch] | None = None,
) -> Teachpoint:
    return Teachpoint(
        position_id="hotel_3",
        coordinates=CartesianCoordinates(x=1.0, y=2.0, z=3.0, yaw=0.0, pitch=90.0, roll=-180.0),
        orientation="left",
        access=AccessConfig(
            name="taught_vertical",
            access_type="vertical",
            gripper_offset=20.0,
            vertical_clearance=clearance,
            horizontal_clearance=100.0,
        ),
        by_labware=by_labware,
    )


class TestTheNarrowestLayerWins:
    def test_one_plate_gets_an_exception_at_one_nest(self) -> None:
        """The case the layer exists for: a nest that suits everything except
        one deep-well plate, which needs more clearance here and nowhere else."""
        resolved = resolve_move_parameters(
            MoveParameterPatch(),
            _teachpoint(by_labware={"deep_well": MoveParameterPatch(clearance=45.0)}),
            _GRIPPED_LIKE_THE_TEACHING_PLATE,
            "deep_well",
        )

        assert resolved.parameters.clearance == 45.0
        assert resolved.sources["clearance"] == "site_labware"

    def test_it_beats_the_site_itself(self) -> None:
        """Both name clearance. "This labware here" is narrower than "here"."""
        resolved = resolve_move_parameters(
            MoveParameterPatch(),
            _teachpoint(
                clearance=30.0,
                by_labware={"deep_well": MoveParameterPatch(clearance=45.0)},
            ),
            _GRIPPED_LIKE_THE_TEACHING_PLATE,
            "deep_well",
        )

        assert resolved.parameters.clearance == 45.0

    def test_it_beats_the_labware_s_own_profile(self) -> None:
        """The plate asks for 5 everywhere; this nest overrides it to 45 here."""
        resolved = resolve_move_parameters(
            MoveParameterPatch(),
            _teachpoint(by_labware={"deep_well": MoveParameterPatch(z_offset=4.0)}),
            MoveParameterPatch(z_offset=1.0),
            "deep_well",
        )

        assert resolved.parameters.z_offset == 4.0
        assert resolved.sources["z_offset"] == "site_labware"


class TestItAppliesToTheRightLabwareOnly:
    def test_a_different_labware_at_the_same_nest_is_untouched(self) -> None:
        """An override keyed to the wrong labware silently applying to every
        move through that nest is the failure this guards."""
        resolved = resolve_move_parameters(
            MoveParameterPatch(),
            _teachpoint(
                clearance=30.0,
                by_labware={"deep_well": MoveParameterPatch(clearance=45.0)},
            ),
            None,
            TEACHING_PLATE.labware_type,
        )

        assert resolved.parameters.clearance == 30.0
        assert resolved.sources["clearance"] == "site"

    def test_a_move_carrying_nothing_takes_no_override(self) -> None:
        """A reposition with an empty gripper must not pick up a plate's override."""
        resolved = resolve_move_parameters(
            MoveParameterPatch(),
            _teachpoint(
                clearance=30.0,
                by_labware={"deep_well": MoveParameterPatch(clearance=45.0)},
            ),
        )

        assert resolved.parameters.clearance == 30.0

    def test_a_nest_with_no_overrides_resolves_as_before(self) -> None:
        with_none = resolve_move_parameters(MoveParameterPatch(), _teachpoint(), _GRIPPED_LIKE_THE_TEACHING_PLATE, "deep_well")
        without_labware = resolve_move_parameters(MoveParameterPatch(), _teachpoint(), _GRIPPED_LIKE_THE_TEACHING_PLATE)

        assert with_none.parameters == without_labware.parameters
        assert with_none.sources == {**without_labware.sources, "z_offset": "teaching_plate"}


class TestTheOverridesSurviveTheWire:
    def test_a_round_trip_keeps_them(self) -> None:
        teachpoint = _teachpoint(by_labware={"deep_well": MoveParameterPatch(clearance=45.0)})

        restored = Teachpoint.from_dict(teachpoint.to_dict())

        assert restored.by_labware["deep_well"] == MoveParameterPatch(clearance=45.0)
