"""One tube or vial is labware. A built-in tube and a vial the package describes both build from size and volume."""

import json
from pathlib import Path

import pytest
from cheshire_drivers.labware_seed import load_labware_seed

from orca.resource_models.adhoc_labware import build_adhoc_template
from orca.resource_models.labware import TemplateCategoryMismatch
from orca.runtime.labware_catalog import InMemoryLabwareCatalog, StoreBackedLabwareCatalog
from orca.runtime.labware_catalog_service import LabwareCatalogService
from orca.runtime.setup_file_stores import LabwareCatalogFileStore
from orca.sdk.labware import PlateTemplate, TubeInstance, TubeTemplate
from tests.daemon.vial_package import VIAL_FILE, VIAL_TYPE


def _built_ins() -> InMemoryLabwareCatalog:
    return InMemoryLabwareCatalog(load_labware_seed())


def _package_catalog(root: Path) -> StoreBackedLabwareCatalog:
    return StoreBackedLabwareCatalog(LabwareCatalogService(LabwareCatalogFileStore(root / "labware")))


async def test_a_built_in_tube_builds_as_one_tube() -> None:
    template = TubeTemplate("sample", labware_type="Cor_Falcon_tube_14mL_Rb")
    await template.bind_catalog(_built_ins())

    instance = await template.create_instance()

    assert isinstance(instance, TubeInstance)
    assert instance.labware_type == "Cor_Falcon_tube_14mL_Rb"
    assert instance.size_z == 95.0
    assert instance.tube.max_volume == 14000.0


async def test_a_vial_described_in_the_labware_folder_builds_at_its_size(tmp_path: Path) -> None:
    (tmp_path / "labware").mkdir()
    (tmp_path / "labware" / f"{VIAL_TYPE}.json").write_text(json.dumps(VIAL_FILE), encoding="utf-8")
    template = TubeTemplate("vial", labware_type=VIAL_TYPE)
    await template.bind_catalog(_package_catalog(tmp_path))

    tube = (await template.create_instance()).tube

    assert (tube.size_x, tube.size_y, tube.size_z) == (12.0, 12.0, 32.0)
    assert tube.max_volume == 2000.0


async def test_a_restored_tube_keeps_its_id_and_name() -> None:
    template = TubeTemplate("sample", labware_type="Cor_Falcon_tube_14mL_Rb")
    await template.bind_catalog(_built_ins())
    first = await template.create_instance()

    restored = await template.restore_instance(first)

    assert (restored.id, restored.name) == (first.id, first.name)
    assert restored.tube.max_volume == 14000.0


async def test_an_operator_can_place_a_tube_nobody_declared() -> None:
    template = await build_adhoc_template(_built_ins(), "Cor_Falcon_tube_50mL_Vb")

    assert isinstance(template, TubeTemplate)
    assert isinstance(await template.create_instance(), TubeInstance)


async def test_a_plate_template_naming_a_tube_is_refused_and_told_to_use_a_tube_template() -> None:
    template = PlateTemplate("sample", labware_type="Cor_Falcon_tube_14mL_Rb")

    with pytest.raises(TemplateCategoryMismatch, match="TubeTemplate"):
        await template.bind_catalog(_built_ins())
