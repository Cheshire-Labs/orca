"""What a device can run, and the refusals for a command an Operation of its own must send."""

from typing import ClassVar

from cheshire_drivers.driver_introspection import MethodInfo
from pydantic import BaseModel, JsonValue

from orca.device_commands.exceptions import DeviceUnknownError, InvalidCommandError
from orca.operations.binding import RestBinding
from orca.operations.error_mapping import operator_answer
from orca.operator_error import send_with
from orca.operations.protocol import OperationError
from orca.operations.wire_models import (
    DeviceIntrospectionDTO,
)
from orca.runtime.runtime_interface import ISystemRuntime
from orca.operations.device_models import (
    GET_DEVICE_INTROSPECTION_ROUTE,
)
from orca.operations.device_models import (
    GetDeviceIntrospectionRequest,
)


def _route_and_url(binding: RestBinding, device_id: str) -> tuple[str, str]:
    """The route as `send_with.rest` names it, by its template, and the url for this device."""
    url, _ = binding.fill_url({"device_id": device_id})
    return f"{binding.method} {binding.url}", f"{binding.method} {url}"


class LifecycleCommandByNameError(InvalidCommandError):
    """connect, initialize or disconnect sent as a command by name; each has an Operation of its own."""

    def __init__(self, command: str, device_id: str, binding: RestBinding) -> None:
        self.rest, url = _route_and_url(binding, device_id)
        self.cli: str | None = f"orca device {command} {device_id}"
        super().__init__(
            f"{command!r} on {device_id!r} has its own Operation, which brings the deck in line after it. "
            f"Send it with {url}, or on the command line with `{self.cli}`."
        )

    def extras(self) -> dict[str, JsonValue]:
        return send_with(self.rest, self.cli)


class ClaimedCommandByNameError(InvalidCommandError):
    """A command an Operation claims, sent by name: sent that way it would skip the Operation's checks."""

    def __init__(self, command: str, device_id: str, binding: RestBinding) -> None:
        self.rest, url = _route_and_url(binding, device_id)
        self.cli: str | None = None
        super().__init__(
            f"{command!r} on {device_id!r} has its own Operation, which checks it before it is sent. "
            f"Send it with {url}."
        )

    def extras(self) -> dict[str, JsonValue]:
        return send_with(self.rest, self.cli)


def unknown_device(device_id: str) -> DeviceUnknownError:
    return DeviceUnknownError(f"Device {device_id!r} not found")


def device_not_found(device_id: str) -> OperationError:
    """The one answer every route gives a device no topology declares and no orca-client has connected."""
    return operator_answer(unknown_device(device_id), device_id)


class GetDeviceIntrospectionOperation:
    """What a device can run, with each command's danger level. Answers in simulation and before the device connects."""

    Request: ClassVar[type[BaseModel]] = GET_DEVICE_INTROSPECTION_ROUTE.request
    Response: ClassVar[type[BaseModel]] = GET_DEVICE_INTROSPECTION_ROUTE.response
    binding: ClassVar[RestBinding] = GET_DEVICE_INTROSPECTION_ROUTE.binding

    def __init__(self, runtime: ISystemRuntime) -> None:
        self._runtime = runtime

    async def run(self, req: GetDeviceIntrospectionRequest) -> DeviceIntrospectionDTO:
        try:
            info = self._runtime.devices.get_device_introspection(req.device_id)
            commands = self._runtime.devices.get_supported_commands(req.device_id)
        except DeviceUnknownError as exc:
            raise device_not_found(req.device_id) from exc
        return DeviceIntrospectionDTO(
            type=info.type,
            name=info.name,
            interfaces=info.interfaces,
            capabilities=info.capabilities,
            provides_state=info.provides_state,
            methods={name: MethodInfo.model_validate(method) for name, method in info.methods.items()},
            danger_levels={
                self._runtime.devices.command_name(req.device_id, c.capability): c.danger_level.name
                for c in commands
            },
        )


DEVICE_COMMAND_READ_OPERATIONS = (GetDeviceIntrospectionOperation,)
