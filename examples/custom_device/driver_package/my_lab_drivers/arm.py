"""The arm's real driver. An arm is a kind Orca ships, so Orca's own simulator is used for sim.

Orca sends a pick or a place with the taught position already resolved. This arm's controller knows its
positions by name, so the driver sends the position's name. Commands this arm does not have are rejected.
"""

from cheshire_drivers.driver_errors import DriverRejectedError
from cheshire_drivers.homing_models import HomeRequest
from cheshire_drivers.interfaces import ITransporterDriver
from cheshire_drivers.teachpoints import CartesianCoordinates, JointCoordinates
from cheshire_drivers.transporter_models import (
    CloseGripperRequest,
    EnsureSeededRequest,
    GetCartesianPositionRequest,
    GetJointPositionRequest,
    GetSpeedRequest,
    HaltRequest,
    InitializeRequest,
    MoveSingleAxisRelativeRequest,
    MoveSingleAxisRequest,
    MoveToCoordsRequest,
    MoveToSafeRequest,
    OpenGripperRequest,
    PickAtCoordsRequest,
    PlaceAtCoordsRequest,
    ResetWorldRequest,
    SeedPositionRequest,
    SetFreeModeRequest,
    SetSpeedRequest,
    UnseedPositionRequest,
)

from my_lab_drivers.link import LineLink


class ArmDriver(ITransporterDriver):
    """Its constructor takes the `connection` values of devices/arm.json, and the device name as `name`."""

    def __init__(self, name: str, host: str, port: int | None = None) -> None:
        self._name = name
        self._link = LineLink(host, port)

    @property
    def name(self) -> str:
        return self._name

    @property
    def is_initialized(self) -> bool:
        return self._link.is_open

    async def initialize(self, request: InitializeRequest) -> None:
        await self._link.open()

    async def home(self, request: HomeRequest) -> None:
        await self._link.ask("HOME")

    async def halt(self, request: HaltRequest) -> None:
        await self._link.ask("HALT")

    async def pick_at_coords(self, request: PickAtCoordsRequest) -> None:
        await self._link.ask(f"PICK {request.teachpoint.position_id}")

    async def place_at_coords(self, request: PlaceAtCoordsRequest) -> None:
        await self._link.ask(f"PLACE {request.teachpoint.position_id}")

    async def move_to_safe(self, request: MoveToSafeRequest) -> None:
        await self._link.ask("SAFE")

    async def open_gripper(self, request: OpenGripperRequest) -> None:
        await self._link.ask("OPEN")

    async def close_gripper(self, request: CloseGripperRequest) -> None:
        await self._link.ask("CLOSE")

    async def get_speed(self, request: GetSpeedRequest) -> float:
        return float(await self._link.ask("SPEED?"))

    async def set_speed(self, request: SetSpeedRequest) -> None:
        await self._link.ask(f"SPEED {request.speed}")

    # Orca keeps the record of where plates are. These four keep a simulated arm's copy in step,
    # so a real arm does nothing.
    async def ensure_seeded(self, request: EnsureSeededRequest) -> None:
        return None

    async def seed_position(self, request: SeedPositionRequest) -> None:
        return None

    async def unseed_position(self, request: UnseedPositionRequest) -> None:
        return None

    async def reset_world(self, request: ResetWorldRequest) -> None:
        return None

    async def move_to_coords(self, request: MoveToCoordsRequest) -> None:
        raise DriverRejectedError("this arm moves to named positions only")

    async def move_single_axis(self, request: MoveSingleAxisRequest) -> None:
        raise DriverRejectedError("this arm has no single-axis move")

    async def move_single_axis_relative(self, request: MoveSingleAxisRelativeRequest) -> None:
        raise DriverRejectedError("this arm has no single-axis move")

    async def get_cartesian_position(self, request: GetCartesianPositionRequest) -> CartesianCoordinates:
        raise DriverRejectedError("this arm does not report its position")

    async def get_joint_position(self, request: GetJointPositionRequest) -> JointCoordinates:
        raise DriverRejectedError("this arm does not report its position")

    async def set_free_mode(self, request: SetFreeModeRequest) -> None:
        raise DriverRejectedError("this arm has no free mode")
