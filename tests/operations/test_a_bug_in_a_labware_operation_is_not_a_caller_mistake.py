"""A labware Operation answers a caller mistake only for a named refusal. A bug of ours escapes as the internal error.

Each named refusal keeps the code and fields the route used to build by hand.
"""

from collections.abc import Awaitable, Callable
from unittest.mock import AsyncMock, MagicMock

import pytest
from cheshire_drivers.move_parameters import MoveParameterPatch
from pydantic import BaseModel, JsonValue

from orca.operations.error_mapping import answer_for
from orca.operations.protocol import OperationError
from orca.operations.labware import (
    ClearLabwareCarryOverrideOperation,
    ClearSubmissionLabwareOperation,
    ConfirmTipStateOperation,
    ConfirmWellVolumesOperation,
    DischargeLabwareOperation,
    EditLabwareBarcodeOperation,
    EditLabwareLocationOperation,
    GetLabwareByBarcodeOperation,
    GetLabwareByIdOperation,
    GetLabwareJourneyOperation,
    MarkTipsUsedOperation,
    RegisterLabwareOperation,
    ReleaseMoverHoldOperation,
    ResetLabwareLocationOperation,
    ResolveContentsOperation,
    SetLabwareCarryOverrideOperation,
    SetTipStateOperation,
    SetWellVolumesOperation,
)
from orca.operations.labware_models import (
    ClearLabwareCarryOverrideRequest,
    ClearSubmissionLabwareRequest,
    ConfirmTipStateRequest,
    ConfirmWellVolumesRequest,
    DischargeLabwareRequest,
    EditLabwareBarcodeRequest,
    EditLabwareLocationRequest,
    GetLabwareByBarcodeRequest,
    GetLabwareByIdRequest,
    GetLabwareJourneyRequest,
    MarkTipsUsedRequest,
    RegisterLabwareRequest,
    ReleaseMoverHoldRequest,
    ResetLabwareLocationRequest,
    ResolveContentsRequest,
    SetLabwareCarryOverrideRequest,
    SetTipStateRequest,
    SetWellVolumesRequest,
)
from orca.operator_error import OperatorError
from orca.resource_models.adhoc_labware import LabwareHasNoModel, UnplaceableLabwareCategory
from orca.resource_models.labware_placement import NoSidesError, OrientationStatedForTheOtherKindOfPlaceError
from orca.resource_models.move_parameters import MoveParameterEditRefused
from orca.runtime.errors import (
    ActiveExecutionRefusedError,
    BarcodeInUseError,
    LabwareInUseByThreadError,
    LabwareNotFoundError,
    LabwareTemplateNotFoundError,
    LocationReservedError,
    MoverHoldsNothingError,
)
from orca.runtime.routed_move import PositionHeldError

BUGS = [ValueError("our bug"), KeyError("our bug"), RuntimeError("our bug")]

Call = Callable[[MagicMock], Awaitable[BaseModel]]

CALLS: dict[str, tuple[str, Call]] = {
    "get_by_id": ("get_by_id", lambda r: GetLabwareByIdOperation(r).run(GetLabwareByIdRequest(labware_id="lw"))),
    "get_by_barcode": ("get_by_barcode", lambda r: GetLabwareByBarcodeOperation(r).run(
        GetLabwareByBarcodeRequest(barcode="bc"))),
    "edit_location": ("edit_location", lambda r: EditLabwareLocationOperation(r).run(
        EditLabwareLocationRequest(labware_id="lw", location="pad", reason="r"))),
    "reset_location": ("reset_location", lambda r: ResetLabwareLocationOperation(r).run(
        ResetLabwareLocationRequest(labware_id="lw", location="pad", reason="r"))),
    "edit_barcode": ("edit_barcode", lambda r: EditLabwareBarcodeOperation(r).run(
        EditLabwareBarcodeRequest(labware_id="lw", new_barcode="bc"))),
    "set_carry_override": ("set_carry_override", lambda r: SetLabwareCarryOverrideOperation(r).run(
        SetLabwareCarryOverrideRequest(labware_id="lw", set=MoveParameterPatch(speed=10.0), reason="r"))),
    "clear_carry_override": ("clear_carry_override", lambda r: ClearLabwareCarryOverrideOperation(r).run(
        ClearLabwareCarryOverrideRequest(labware_id="lw"))),
    "register": ("register", lambda r: RegisterLabwareOperation(r).run(RegisterLabwareRequest(template_name="plate"))),
    "set_well_volumes": ("set_well_volumes", lambda r: SetWellVolumesOperation(r).run(
        SetWellVolumesRequest(labware_id="lw", well_volumes={"A1": 1.0}, reason="r"))),
    "resolve_contents": ("resolve_contents", lambda r: ResolveContentsOperation(r).run(
        ResolveContentsRequest(labware_id="lw"))),
    "mark_tips_used": ("mark_tips_used", lambda r: MarkTipsUsedOperation(r).run(
        MarkTipsUsedRequest(labware_id="lw", positions=["A1"], reason="r"))),
    "set_tip_state": ("set_tip_state", lambda r: SetTipStateOperation(r).run(
        SetTipStateRequest(labware_id="lw", tip_positions_present=["A1"], reason="r"))),
    "confirm_well_volumes": ("confirm_well_volumes", lambda r: ConfirmWellVolumesOperation(r).run(
        ConfirmWellVolumesRequest(labware_id="lw"))),
    "confirm_tip_state": ("confirm_tip_state", lambda r: ConfirmTipStateOperation(r).run(
        ConfirmTipStateRequest(labware_id="lw"))),
    "journey": ("get_by_id", lambda r: GetLabwareJourneyOperation(r).run(
        GetLabwareJourneyRequest(labware_id="lw"))),
    "clear_submission_labware": ("clear_submission_labware", lambda r: ClearSubmissionLabwareOperation(r).run(
        ClearSubmissionLabwareRequest(submission_id="s-1"))),
    "release_mover_hold": ("release_mover_hold", lambda r: ReleaseMoverHoldOperation(r).run(
        ReleaseMoverHoldRequest(device_id="arm", reason="r"))),
    "discharge": ("discharge_labware", lambda r: DischargeLabwareOperation(r).run(
        DischargeLabwareRequest(labware_id="lw"))),
}


@pytest.mark.parametrize("bug", BUGS, ids=lambda b: type(b).__name__)
@pytest.mark.parametrize("route", sorted(CALLS))
async def test_a_bug_in_a_labware_route_is_not_a_caller_mistake(route: str, bug: Exception) -> None:
    facade_method, call = CALLS[route]
    runtime = MagicMock()
    setattr(runtime.labware, facade_method, AsyncMock(side_effect=bug))

    with pytest.raises(type(bug)):
        await call(runtime)


def _wire(exc: Exception) -> tuple[str, dict[str, JsonValue] | None]:
    answer = answer_for(exc)
    assert answer is not None, f"{type(exc).__name__} is answered as our bug"
    return answer.surface_code(), answer.extras


def test_each_labware_refusal_names_its_own_code_and_fields() -> None:
    reserved = LocationReservedError("pad", "res-1", "t-1", "thread_1", "plate_2", "hotel", False, False)
    assert _wire(reserved) == ("location_reserved", {
        "position_id": "pad", "reservation_id": "res-1", "holder_thread_id": "t-1",
        "holder_thread_name": "thread_1", "inbound_labware": "plate_2", "inbound_from": "hotel",
        "awaiting_operator": False, "operator_move": False,
    })
    assert _wire(BarcodeInUseError("bc", "lw-2")) == (
        "barcode_in_use", {"barcode": "bc", "existing_labware_id": "lw-2"})
    assert _wire(LabwareInUseByThreadError("busy")) == ("conflict", None)
    assert _wire(MoverHoldsNothingError("arm")) == ("mover_holds_nothing", {"mover_name": "arm"})
    assert _wire(LabwareNotFoundError("lw")) == ("labware_not_found", {"labware_id": "lw"})
    assert _wire(PositionHeldError("pad")) == ("location_reserved", {"position_id": "pad"})
    assert _wire(MoveParameterEditRefused("no", ["speed"])) == ("validation_error", {"fields": ["speed"]})


def test_an_active_run_refusal_names_what_it_was_refused_for() -> None:
    assert _wire(ActiveExecutionRefusedError("submission", submission_id="s-1")) == (
        "active_executions_exist", {"scope": "submission", "submission_id": "s-1"})
    assert _wire(ActiveExecutionRefusedError("labware", labware_id="lw")) == (
        "active_executions_exist", {"scope": "labware", "labware_id": "lw"})
    assert _wire(ActiveExecutionRefusedError("all")) == ("active_executions_exist", {"scope": "all"})


@pytest.mark.parametrize("refusal", [
    NoSidesError("tube_1"),
    OrientationStatedForTheOtherKindOfPlaceError("turned names a site"),
    LabwareHasNoModel("no model"),
    UnplaceableLabwareCategory("a carrier"),
], ids=lambda e: type(e).__name__)
def test_a_labware_that_cannot_take_the_request_is_a_validation_error(refusal: Exception) -> None:
    assert isinstance(refusal, OperatorError)
    assert _wire(refusal)[0] == "validation_error"


async def test_an_unknown_template_answers_template_not_found() -> None:
    runtime = MagicMock()
    runtime.labware.register = AsyncMock(side_effect=LabwareTemplateNotFoundError("template 'no_such_plate' not found"))

    with pytest.raises(OperationError) as refused:
        await RegisterLabwareOperation(runtime).run(RegisterLabwareRequest(template_name="no_such_plate"))

    assert refused.value.surface_code() == "labware_template_not_found"
    assert refused.value.extras == {"template_name": "no_such_plate", "labware_type": None}
