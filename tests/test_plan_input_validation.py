"""Plan requests: a blank ask or a blank, too-short or too-long step is refused up front (422), never a 500."""

import pytest
from pydantic import ValidationError

from agentsmessenger import Bus, Store
from agentsmessenger.planner import PlanIn, Planner, StepIn, plan_steps
from agentsmessenger.router import RouterConfig


@pytest.mark.parametrize("step", ["ok", "", "     ", "  a  ", pytest.param("x" * 4001, id="too-long")])
def test_a_bad_step_written_as_a_string_is_refused_when_the_request_is_read(step):
    with pytest.raises(ValidationError):
        PlanIn(text="launch the product", steps=[step, "write the brief"])


@pytest.mark.parametrize("step", ["     ", "\t\n  ", " ab "])
def test_a_blank_step_written_as_an_object_is_refused(step):
    with pytest.raises(ValidationError):
        PlanIn(text="launch the product", steps=[{"text": step}, "write the brief"])
    with pytest.raises(ValidationError):
        StepIn(text=step)


@pytest.mark.parametrize("text", ["     ", "\n\n\n", " a  "])
def test_a_blank_ask_is_refused_even_with_explicit_steps(text):
    with pytest.raises(ValidationError):
        PlanIn(text=text, steps=["research the market", "write the brief"])


def test_good_steps_are_read_with_their_spaces_trimmed():
    _, steps = plan_steps(PlanIn(text="launch", steps=["  research the market  ", {"text": " write the brief ", "depends_on": [1]}]))
    assert [(s["text"], s["depends_on"]) for s in steps] == [("research the market", []), ("write the brief", [1])]


def test_a_plan_with_explicit_steps_starts_under_a_subject_from_the_ask():
    bus = Bus(Store(), router=RouterConfig(verify=False))
    out = Planner(bus).start(PlanIn(text="\n\n  Launch plan\nmore detail", steps=["research the market", "write the brief"]))
    assert bus.get_thread(out["thread_id"]).subject == "Launch plan"
    assert [s["text"] for s in out["steps"]] == ["research the market", "write the brief"]
