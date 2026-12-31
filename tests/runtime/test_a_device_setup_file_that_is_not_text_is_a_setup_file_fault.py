"""A device setup file that is not UTF-8 is a fault in the file, and a NUL in a device name is a refused name."""

from pathlib import Path

import pytest

from orca.runtime.setup_file_stores import DeviceSetupFileStore
from orca.runtime.setup_files import SetupFileError, SetupNameRefusedError


def test_a_setup_file_that_is_not_utf8_is_a_setup_file_fault(tmp_path: Path) -> None:
    (tmp_path / "shk1.json").write_bytes(b"\xff\xfe{not text")

    with pytest.raises(SetupFileError, match="not UTF-8"):
        DeviceSetupFileStore(tmp_path, "local").read("shk1")


def test_a_device_name_with_a_nul_is_a_refused_name(tmp_path: Path) -> None:
    with pytest.raises(SetupNameRefusedError):
        DeviceSetupFileStore(tmp_path, "local").read("shk\x001")
