"""An error that echoes NaN or infinity still answers its own envelope, with the number sent as its name."""

import math

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from pydantic import BaseModel

from orca.api import install_error_handlers
from orca.operations.protocol import OperationError
from orca.runtime.danger import ActionDescriptor, ConfirmationRequired, DangerLevel


class _Body(BaseModel):
    count: int


def _client() -> TestClient:
    app = FastAPI()
    install_error_handlers(app)

    @app.post("/count")
    async def count(body: _Body) -> dict[str, int]:
        return {"count": body.count}

    @app.post("/operation-error")
    async def operation_error() -> None:
        raise OperationError.validation_error("bad speed", speed=math.nan)

    @app.post("/http-exception")
    async def http_exception() -> None:
        raise HTTPException(status_code=409, detail={"code": "conflict", "message": "too fast", "speed": math.inf})

    @app.post("/confirmation-required")
    async def confirmation_required() -> None:
        descriptor = ActionDescriptor(name="arm.move", danger_level=DangerLevel.OPERATOR, message="move", requires_reason=False)
        raise ConfirmationRequired("arm.move", descriptor, {"speed": -math.inf})

    return TestClient(app, raise_server_exceptions=False)


@pytest.mark.parametrize("number", ["NaN", "Infinity", "-Infinity"])
def test_a_refused_request_that_holds_a_number_that_is_not_finite_answers_422(number: str) -> None:
    response = _client().post("/count", content=f'{{"count": {number}}}', headers={"Content-Type": "application/json"})

    assert response.status_code == 422
    detail = response.json()["detail"]
    assert detail["code"] == "validation_error"
    assert detail["extras"]["errors"][0]["input"] == number


@pytest.mark.parametrize(("route", "status", "code", "path", "sent"), [
    ("/operation-error", 422, "validation_error", ("speed",), "NaN"),
    ("/http-exception", 409, "conflict", ("speed",), "Infinity"),
    ("/confirmation-required", 400, "confirmation_required", ("call_args", "speed"), "-Infinity"),
])
def test_an_error_whose_extras_hold_a_number_that_is_not_finite_answers_its_own_envelope(
    route: str, status: int, code: str, path: tuple[str, ...], sent: str,
) -> None:
    response = _client().post(route)

    assert response.status_code == status, response.text
    detail = response.json()["detail"]
    assert detail["code"] == code
    value = detail["extras"]
    for key in path:
        value = value[key]
    assert value == sent
