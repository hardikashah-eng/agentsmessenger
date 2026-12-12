"""Cost shown per task: labels, per-agent breakdowns, budgets, the weekly summary and the API."""
# pylint: disable=redefined-outer-name  # pytest fixtures are injected by parameter name

from datetime import timedelta

import pytest
from fastapi.testclient import TestClient

from agentsmessenger import Bus, Client, Store
from agentsmessenger.costs import cost_label, cost_summary, money, task_cost
from agentsmessenger.models import utcnow
from agentsmessenger.router import RouterConfig
from agentsmessenger.server import create_app

OBS = "obs_test"
H = {"Authorization": f"Bearer {OBS}"}


@pytest.fixture
def env():
    bus = Bus(Store(), router=RouterConfig(verify=False))
    http = TestClient(create_app(bus, observer_token=OBS, tick_seconds=0))
    user = Client(http=http, token=OBS)
    user.register("user", [])
    writer = Client(http=http, token=OBS)
    writer.register("writer", ["text.write"], rates={"writing": 0.02})
    return bus, http, user, writer


def finish(writer, tid, cost, tokens=None, text="done"):
    writer.claim(tid)
    writer.send("inform", thread_id=tid, text="working on it", cost_usd=cost / 2, tokens_used=(tokens or 0) // 2 or None)
    writer.send("result", thread_id=tid, text=text, cost_usd=cost / 2, tokens_used=(tokens or 0) // 2 or None)
    writer.set_state(tid, "done")


@pytest.mark.parametrize("usd,out", [(None, "-"), (0, "$0"), (0.0042, "$0.0042"), (0.024, "$0.024"), (0.02, "$0.02"),
                                     (0.2, "$0.20"), (1.5, "$1.50"), (1234.5, "$1,234.50")])
def test_money(usd, out):
    assert money(usd) == out


def test_task_cost_by_agent_tokens_and_budget(env):
    bus, _, user, writer = env
    tid = user.ask("Write a short blog intro about agents", budget_usd=0.10)["thread_id"]
    finish(writer, tid, 0.024, tokens=1200)
    t = bus.get_thread(tid)
    c = task_cost(bus.store, t)
    assert c["spent_usd"] == pytest.approx(0.024) and c["tokens"] == 1200 and c["budget_used"] == pytest.approx(0.24)
    assert c["by_agent"] == [{"agent": "writer", "cost_usd": pytest.approx(0.024), "tokens": 1200, "messages": 2}]
    assert c["agreed_price_usd"] == 0.02 and c["label"] == "$0.024 · 24% of the $0.10 budget"


def test_labels_near_and_over_budget(env):
    bus, _, user, writer = env
    near = user.ask("Write a tagline", budget_usd=0.05)["thread_id"]
    finish(writer, near, 0.042)
    assert cost_label(bus.get_thread(near)).endswith("84% of the $0.05 budget (near the limit)")
    t = bus.get_thread(near)
    t.spent_usd = 0.06
    assert cost_label(t).endswith("(over)")
    t.budget_usd = None
    assert cost_label(t) == "$0.06"
    fresh = bus.get_thread(user.ask("Write a haiku")["thread_id"])
    assert cost_label(fresh) == "Agreed price $0.02"  # nothing spent yet; the rate card price is known
    fresh.routing = {}
    assert cost_label(fresh) == ""


def test_summary_by_agent_kind_and_window(env):
    bus, http, user, writer = env
    coder = Client(http=http, token=OBS)
    coder.register("coder", ["code.task"])
    finish(writer, user.ask("Write release notes")["thread_id"], 0.01, tokens=400)
    finish(coder, user.ask("Fix the bug in parse_date() and add unit tests")["thread_id"], 0.30, tokens=9000)
    user.ask("Write a haiku")  # in progress, nothing spent
    s = cost_summary(bus.store, 7)
    assert s["tasks"] == 3 and s["total_usd"] == pytest.approx(0.31) and s["tokens"] == 9400
    assert [r["agent"] for r in s["by_agent"]] == ["coder", "writer"]
    assert s["by_kind"][0] == {"kind": "code", "tasks": 1, "cost_usd": pytest.approx(0.30)}
    assert [c["cost_usd"] for c in s["costliest"]] == [pytest.approx(0.30), pytest.approx(0.01)]
    assert s["average_per_finished_task_usd"] == pytest.approx(0.155)
    assert s["headline"] == "$0.31 on 3 tasks in the last 7 days" and s["today_usd"] == pytest.approx(0.31)
    later = cost_summary(bus.store, 1, now=utcnow() + timedelta(days=2))
    assert later["tasks"] == 0 and later["average_per_finished_task_usd"] is None and later["headline"].endswith("1 day")


def test_near_budget_list(env):
    bus, _, user, writer = env
    finish(writer, user.ask("Write a long report", budget_usd=0.025)["thread_id"], 0.021)
    assert len(cost_summary(bus.store)["near_or_over_budget"]) == 1


def test_home_rows_and_api(env):
    _, http, user, writer = env
    assert http.get("/v1/observe/costs").status_code == 401
    done = user.ask("Write a product blurb", budget_usd=0.20)["thread_id"]
    finish(writer, done, 0.024)
    running = user.ask("Write a haiku about costs")["thread_id"]
    home = http.get("/v1/observe/home", headers=H).json()
    row = next(r for r in home["done"] if r["id"] == done)
    assert row["cost"] == "$0.024 · 12% of the $0.20 budget" and row["cost_usd"] == pytest.approx(0.024)
    assert next(r for r in home["in_progress"] if r["id"] == running)["cost"] == "Agreed price $0.02"
    assert home["spend"]["headline"] == "$0.024 on 2 tasks in the last 7 days"
    c = http.get(f"/v1/observe/threads/{done}/cost", headers=H).json()
    assert c["by_agent"][0]["agent"] == "writer" and "simulated credits" in c["note"]
    assert http.get("/v1/observe/threads/nope/cost", headers=H).status_code == 404
    assert http.get("/v1/observe/costs?days=30", headers=H).json()["days"] == 30
    assert http.get("/v1/observe/costs?days=0", headers=H).status_code == 422
