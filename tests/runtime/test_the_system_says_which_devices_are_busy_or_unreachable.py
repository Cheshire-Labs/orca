"""The system answers who holds a device, and refuses a join only for an unreachable device no pool covers."""

import pytest

from orca.modes.device_modes import DeviceMode
from orca.system.errors import DevicesNotReadyError
from tests.runtime.test_an_offline_live_device_refuses_a_run_at_its_start import _device, _runtime


async def test_a_device_is_free_held_by_a_command_or_under_external_control() -> None:
    shaker, _ = _device("busy_a", powered=True, setting=DeviceMode.SIM)
    runtime, _workflow = await _runtime("busy", [shaker], ["pad1"])
    try:
        bring_up = runtime.system.device_bring_up
        assert bring_up.device_in_use_by("busy_a") is None

        async with shaker.lock.held_for("operator shake"):
            assert "operator shake" in (bring_up.device_in_use_by("busy_a") or "")

        shaker.hold_external_control("by hand")
        assert bring_up.device_in_use_by("busy_a") == "busy_a is under external control"
        shaker.release_external_control_hold()
        assert bring_up.device_in_use_by("busy_a") is None
    finally:
        await runtime.shutdown()


async def test_a_join_is_refused_only_for_an_unreachable_device_that_no_pool_covers() -> None:
    first, _ = _device("join_pool_a", powered=True, setting=DeviceMode.SIM)
    second, _ = _device("join_pool_b", powered=True, setting=DeviceMode.SIM)
    runtime, _workflow = await _runtime("join_pool", [first, second], ["pad1"])
    try:
        bring_up = runtime.system.device_bring_up
        bring_up.refuse_a_join_unless_its_devices_are_reachable({"join_pool_a": "lost"})
        bring_up.refuse_a_join_unless_its_devices_are_reachable({"nothing_by_this_name": "lost"})

        with pytest.raises(DevicesNotReadyError) as whole_pool:
            bring_up.refuse_a_join_unless_its_devices_are_reachable({"join_pool_a": "lost", "join_pool_b": "gone"})
        assert whole_pool.value.devices == {"join_pool_a": "lost", "join_pool_b": "gone"}

        with pytest.raises(DevicesNotReadyError) as arm:
            bring_up.refuse_a_join_unless_its_devices_are_reachable({"robot1": "lost"})
        assert arm.value.devices == {"robot1": "lost"}
    finally:
        await runtime.shutdown()
