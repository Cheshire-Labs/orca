"""A float variable given a whole number stores a float, so `ctx.param(name, float)` reads it."""

import asyncio

import pytest

from orca.variables.deployment_profile import DeploymentProfile
from orca.variables.variable_definition import GlobalVariable, VariableDefinition
from orca.variables.variable_store import VariableService, VariableStore
from orca.workflow_models.action_context import ActionContext
from orca.workflow_models.device_handle import ActionRequest

pytestmark = pytest.mark.asyncio

EXECUTION = "exec-1"
SUBMISSION = "sub-1"


def _service(heat_c: VariableDefinition) -> VariableService:
    service = VariableService(VariableStore())
    service.register_workflow_definitions("wf", {"heat_c": heat_c, "count": VariableDefinition(type="int")})
    service.create_execution(EXECUTION, "wf")
    return service


def _ctx(service: VariableService, submission_id: str | None = None) -> ActionContext:
    queue: asyncio.Queue[ActionRequest | None] = asyncio.Queue()
    return ActionContext(
        device_name="heater",
        action_queue=queue,
        assigned_labware={},
        variable_store=service,
        execution_id=EXECUTION,
        submission_id=submission_id,
    )


async def _reads_as_float(ctx: ActionContext) -> None:
    value = await ctx.param("heat_c", float)
    assert value == 40.0
    assert type(value) is float


async def test_a_whole_number_set_on_the_execution_reads_as_a_float() -> None:
    service = _service(VariableDefinition(type="float"))
    service.set("heat_c", 40, EXECUTION)
    await _reads_as_float(_ctx(service))


async def test_a_whole_number_set_on_a_submission_reads_as_a_float() -> None:
    service = _service(VariableDefinition(type="float"))
    service.set_submission("heat_c", 40, EXECUTION, SUBMISSION)
    await _reads_as_float(_ctx(service, SUBMISSION))


async def test_a_whole_number_in_a_profile_reads_as_a_float() -> None:
    service = _service(VariableDefinition(type="float"))
    service.load_profile(EXECUTION, DeploymentProfile(name="p", variables={"heat_c": 40}))
    await _reads_as_float(_ctx(service))


async def test_a_whole_number_default_reads_as_a_float() -> None:
    service = _service(VariableDefinition(type="float", default=40))
    await _reads_as_float(_ctx(service))


async def test_a_whole_number_global_value_reads_as_a_float() -> None:
    service = VariableService(VariableStore())
    service.register_global_definitions({"heat_c": GlobalVariable(type="float")})
    service.set_global("heat_c", 40)
    assert type(service.resolve_global("heat_c")) is float


async def test_a_declared_global_default_and_value_are_floats() -> None:
    entry = GlobalVariable(type="float", default=40, value=41)
    assert type(entry.default) is float
    assert type(entry.value) is float


async def test_an_int_variable_stays_an_int() -> None:
    service = _service(VariableDefinition(type="float"))
    service.set("count", 3, EXECUTION)
    assert type(await _ctx(service).param("count", int)) is int
