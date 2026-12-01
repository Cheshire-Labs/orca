"""`name=` names an action, a method or a thread, so code that builds them in a loop needs no renamed functions."""

from collections.abc import AsyncGenerator

import orca.orca as orca

from orca.sdk.devices import Shaker
from orca.sdk.workflow import ActionContext, ActionTemplate, MethodContext, MethodTemplate, ThreadContext
from tests.test_helpers import create_test_plate_template


def test_actions_built_in_a_loop_each_carry_their_given_name() -> None:
    plate = create_test_plate_template("plate")
    shaker = Shaker("shaker")

    def build(step: str) -> ActionTemplate:
        @orca.action(device=shaker, inputs=[plate], name=f"{step}_action")
        async def body(ctx: ActionContext) -> None:
            del ctx

        return body

    actions = [build(step) for step in ("weigh", "heat")]

    assert [action.name for action in actions] == ["weigh_action", "heat_action"]
    assert [action.get_location_action().command for action in actions] == ["weigh_action", "heat_action"]


def test_a_method_carries_its_given_name() -> None:
    @orca.method(name="weigh")
    async def body(ctx: MethodContext) -> AsyncGenerator[ActionTemplate, None]:
        del ctx
        return
        yield

    assert body.name == "weigh"


def test_a_thread_is_addressed_by_its_given_name() -> None:
    plate = create_test_plate_template("plate")

    @orca.thread(labware=plate, start="pad1", end="pad1", name="vial_3_journey")
    async def body(ctx: ThreadContext) -> AsyncGenerator[MethodTemplate, None]:
        del ctx
        return
        yield

    assert body.func_name == "vial_3_journey"


def test_without_a_name_each_keeps_its_functions_name() -> None:
    plate = create_test_plate_template("plate")

    @orca.action(device=Shaker("shaker"), inputs=[plate])
    async def shake_action(ctx: ActionContext) -> None:
        del ctx

    @orca.method
    async def shake(ctx: MethodContext) -> AsyncGenerator[ActionTemplate, None]:
        yield shake_action

    @orca.thread(labware=plate, start="pad1", end="pad1")
    async def plate_journey(ctx: ThreadContext) -> AsyncGenerator[MethodTemplate, None]:
        yield shake

    assert (shake_action.name, shake.name, plate_journey.func_name) == ("shake_action", "shake", "plate_journey")
