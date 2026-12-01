"""A plate or trough a package describes in `labware/<name>.json`, with no PyLabRobot definition, builds from that file."""

import json
from pathlib import Path

import pytest
from cheshire_drivers.labware_seed import TipRackSeedEntry, load_labware_seed

from cheshire_drivers.plr.labware_converter import PLRLabwareConverter
from orca.resource_models.adhoc_labware import LabwareHasNoModel, build_adhoc_template
from orca.runtime.labware_catalog import StoreBackedLabwareCatalog
from orca.runtime.labware_catalog_service import LabwareCatalogService
from orca.runtime.labware_store import InMemoryLabwareStore
from orca.runtime.setup_file_stores import LabwareCatalogFileStore
from orca.runtime.store_factory import default_package_root
from orca.sdk.labware import PlateInstance, PlateTemplate, TipRackTemplate, TroughTemplate
from tests.labware_catalog import bundled_labware_catalog
from tests.test_an_operator_can_introduce_new_labware import _recorder, _runtime


def _well(identifier: str, row: int, col: int, x: float, y: float) -> dict[str, str | int | float]:
    return {
        "identifier": identifier, "row": row, "col": col,
        "position_x": x, "position_y": y, "position_z": 2.5,
        "size_x": 16.0, "size_y": 16.0, "size_z": 17.4, "max_volume": 3400.0, "bottom_type": "flat",
    }


# Two rows of three wells. The gap between columns 2 and 3 is wider than between 1 and 2.
_PLATE = {
    "category": "plate", "labware_type": "our_6_well", "display_name": "Our 6-well plate",
    "num_rows": 2, "num_cols": 3, "size_x": 127.76, "size_y": 85.48, "size_z": 20.0,
    "wells": [
        _well("A1", 0, 0, 10.0, 50.0), _well("B1", 1, 0, 10.0, 20.0),
        _well("A2", 0, 1, 30.0, 50.0), _well("B2", 1, 1, 30.0, 20.0),
        _well("A3", 0, 2, 70.0, 50.0), _well("B3", 1, 2, 70.0, 20.0),
    ],
}
_TROUGH = {
    "category": "trough", "labware_type": "our_reservoir", "display_name": "Our 300 mL reservoir",
    "size_x": 127.0, "size_y": 85.0, "size_z": 44.0, "max_volume": 300000.0, "bottom_type": "V",
}


def _catalog_with(root: Path, *geometries: dict[str, object]) -> StoreBackedLabwareCatalog:
    folder = root / "labware"
    folder.mkdir(exist_ok=True)
    for geometry in geometries:
        file = {
            "labware_type": geometry["labware_type"], "display_name": geometry["display_name"],
            "category": geometry["category"], "geometry": geometry,
        }
        (folder / f"{geometry['labware_type']}.json").write_text(json.dumps(file), encoding="utf-8")
    return StoreBackedLabwareCatalog(LabwareCatalogService(LabwareCatalogFileStore(folder)))


async def test_a_plate_template_builds_the_plate_the_file_describes(tmp_path: Path) -> None:
    template = PlateTemplate("culture", labware_type="our_6_well")
    await template.bind_catalog(_catalog_with(tmp_path, _PLATE))

    plate = (await template.create_instance()).plate

    assert (plate.num_rows, plate.num_cols, plate.size_z) == (2, 3, 20.0)
    assert plate.well("B3").max_volume == 3400.0


async def test_a_trough_template_builds_the_trough_the_file_describes(tmp_path: Path) -> None:
    template = TroughTemplate("buffer", labware_type="our_reservoir")
    await template.bind_catalog(_catalog_with(tmp_path, _TROUGH))

    trough = (await template.create_instance()).trough

    assert (trough.size_x, trough.size_y, trough.size_z, trough.max_volume) == (127.0, 85.0, 44.0, 300000.0)


async def test_an_operator_can_place_a_plate_the_file_describes() -> None:
    _catalog_with(default_package_root(), _PLATE)
    runtime, build = await _runtime(_recorder(), wf_name="described_plate", store=InMemoryLabwareStore())

    snapshot = await runtime.labware.register(labware_type="our_6_well", location="pad", confirm=True)

    placed = build.system.system_map.get_location("pad").labware
    assert placed is not None and placed.id == snapshot.id
    assert isinstance(placed, PlateInstance)
    assert placed.plate.well("B3").max_volume == 3400.0
    assert [row.current_location for row in await runtime.labware.list_all() if row.id == snapshot.id] == ["pad"]


async def test_a_tip_rack_with_no_pylabrobot_definition_is_refused_and_told_why(tmp_path: Path) -> None:
    """A tip is a vendor's part: its fit on the pipette is not something a rack's geometry describes."""
    rack = next(e for e in load_labware_seed() if isinstance(e, TipRackSeedEntry))
    described = rack.model_copy(update={"labware_type": "our_tips", "display_name": "Our tips", "plr_class_name": None})
    catalog = _catalog_with(tmp_path, described.model_dump(mode="json"))
    template = TipRackTemplate("tips", labware_type="our_tips", with_tips=True)
    await template.bind_catalog(catalog)

    with pytest.raises(NotImplementedError, match="tip rack"):
        await template.create_instance()
    with pytest.raises(LabwareHasNoModel, match="our_tips"):
        await build_adhoc_template(catalog, "our_tips")


async def test_a_built_in_plate_still_builds_pylabrobots_own_definition() -> None:
    """Only PyLabRobot's definition knows the wall thickness and how full a well is at a liquid height."""
    template = PlateTemplate("assay", labware_type="Cor_96_wellplate_360ul_Fb")
    await template.bind_catalog(bundled_labware_catalog())

    plate = (await template.create_instance()).plate
    well = PLRLabwareConverter().to_plr_plate(plate).get_well("A1")

    assert well.material_z_thickness == 0.5
    assert well.compute_volume_from_height(10.95) == 360.0
