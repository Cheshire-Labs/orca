"""A `CustomDevice` subclass that sets no `KIND` is refused when it is built, and told what to set."""

import pytest

from orca.sdk.devices import CustomDevice


def test_a_custom_device_with_no_kind_is_refused_and_told_to_set_it() -> None:
    class Heater(CustomDevice):
        pass

    with pytest.raises(TypeError, match="Heater must set KIND"):
        Heater("heater")
