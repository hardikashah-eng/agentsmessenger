"""A split request shown as a tree on the home page and the thread view (MSG-25). Read-only."""
# pylint: disable=redefined-outer-name  # pytest fixtures are injected by parameter name

import json
import re
import shutil
import subprocess
from importlib import resources

import pytest
from fastapi.testclient import TestClient

from agentsmessenger import Bus, Client, Store
from agentsmessenger.bus import NotFound
from agentsmessenger.models import AgentCard, EnvelopeIn, Intent, ThreadState
from agentsmessenger.plan_tree import STATUSES, STEP_STATES, plan_tree, plan_trees
from agentsmessenger.planner import DONE, FAILED, NO_AGENT, SENT, SKIPPED, WAITING, PlanIn, Planner
from agentsmessenger.router import RouterConfig
from agentsmessenger.server import create_app

OBS = "obs_test"
H = {"Authorization": f"Bearer {OBS}"}
ALL = ["research", "text.write", "summarize", "data", "general"]
NODE = shutil.which("node")


@pytest.fixture
def reviewed():
    """A bus where every result waits for the owner's check, so a step can be sent back."""
    bus = Bus(Store(), router=RouterConfig(verify=True))
    agent, _ = bus.register(AgentCard(name="helper", capabilities=ALL))
    return bus, agent, Planner(bus)


def submit(bus, agent, tid, text, cost=0.0):
    if bus.get_thread(tid).owner != agent.id:
        bus.claim(agent, tid)
    bus.send(agent, EnvelopeIn(thread_id=tid, intent=Intent.result, text=text, cost_usd=cost))
    return bus.set_state(agent, tid, ThreadState.done)


def three_steps(planner):
    """Three steps: the second needs the first; the first and third run at once."""
    return planner.start(PlanIn(text="Plan the launch", steps=["Research the market", {"text": "Write the brief", "depends_on": [1]},
                                                                 "Draft three tweets"]))["thread_id"]


def sent_back_plan(bus, agent, planner):
    """Step 1 sent back by the owner, step 2 waiting on it, step 3 done."""
    pid = three_steps(planner)
    s1, _, s3 = (s["thread_id"] for s in planner.view(pid)["steps"])
    submit(bus, agent, s1, "Ten pages of research.", cost=0.02)
    submit(bus, agent, s3, "Tweet 1, 2, 3.", cost=0.01)
    bus.human_verdict(s1, "reject", "Too long; cut it to one page")
    bus.human_verdict(s3, "approve")
    return pid


# ------------------------------------------------------------------- tree

def test_tree_shows_a_sent_back_step_a_dependency_and_costs(reviewed):
    bus, agent, planner = reviewed
    pid = sent_back_plan(bus, agent, planner)
    tree = plan_tree(bus, pid)
    assert tree["request"] == "Plan the launch" and tree["status"] == "running"
    one, two, three = tree["steps"]
    assert one["status"] == "sent_back" and one["status_label"] == "Sent back" and one["agent"] == "helper"
    assert one["label"] == "Sent back to helper to revise: Too long; cut it to one page"
    assert one["cost_usd"] == pytest.approx(0.02) and one["cost"] == "$0.02" and one["updated_at"]
    assert two["status"] == "queued" and two["label"] == "Waits for step 1"
    assert two["depends_on"] == [1] and two["waiting_for"] == [1] and two["agent"] is None and two["thread_id"] is None
    assert three["status"] == "done" and three["note"] == "Tweet 1, 2, 3." and three["label"] == "Done by helper"
    assert tree["counts"] == {"sent_back": 1, "queued": 1, "done": 1}
    assert tree["cost_usd"] == pytest.approx(0.03) and tree["cost"] == "$0.03"
    assert tree["answer"]["status"] == "queued" and tree["answer"]["label"] == "Comes together when every step is finished"


def test_tree_follows_the_plan_to_the_combined_answer(reviewed):
    bus, agent, planner = reviewed
    pid = sent_back_plan(bus, agent, planner)
    s1 = planner.view(pid)["steps"][0]["thread_id"]
    submit(bus, agent, s1, "One page of research.")
    one = plan_tree(bus, pid)["steps"][0]
    assert one["status"] == "waiting_on_owner" and one["label"] == "Waiting for you to check the result"

    bus.human_verdict(s1, "approve")
    planner.tick()
    two = plan_tree(bus, pid)["steps"][1]
    assert two["status"] == "queued" and two["label"] == "Waiting for helper to pick it up" and two["waiting_for"] == []
    bus.claim(agent, two["thread_id"])
    assert plan_tree(bus, pid)["steps"][1]["status"] == "working"
    submit(bus, agent, two["thread_id"], "The brief.")
    bus.human_verdict(two["thread_id"], "approve")
    planner.tick()

    answer = plan_tree(bus, pid)["answer"]
    assert answer["thread_id"] and answer["status"] == "queued" and answer["agent"] == "helper"
    submit(bus, agent, answer["thread_id"], "One launch plan.", cost=0.01)
    bus.human_verdict(answer["thread_id"], "approve")
    planner.tick()
    tree = plan_tree(bus, pid)
    assert tree["status"] == "done" and [s["status"] for s in tree["steps"]] == ["done"] * 3
    assert tree["answer"]["status"] == "done" and tree["answer"]["text"] == "One launch plan."
    assert tree["answer"]["label"] == "Combined by helper" and tree["answer"]["agent"] == "helper"


def test_review_question_pause_and_failure_statuses(reviewed):
    bus, agent, planner = reviewed
    pid = three_steps(planner)
    checker, _ = bus.register(AgentCard(name="checker", capabilities=["review"]))  # after the plan, so the steps go to helper
    s1, _, s3 = (s["thread_id"] for s in planner.view(pid)["steps"])
    submit(bus, agent, s1, "Draft.")
    t = bus.get_thread(s1)
    t.verification["verifier"] = checker.id  # an agent reviewer instead of the owner
    bus.store.save_thread(t)
    assert plan_tree(bus, pid)["steps"][0]["label"] == "helper finished; checker is checking it"
    assert plan_tree(bus, pid)["steps"][0]["status"] == "in_review"
    bus.claim(agent, s3)
    bus.set_state(agent, s3, ThreadState.waiting_human)
    assert plan_tree(bus, pid)["steps"][2]["status"] == "waiting_on_owner"
    bus.human_pause_thread(s3, True)
    assert plan_tree(bus, pid)["steps"][2]["status"] == "paused"
    bus.human_pause_thread(s3, False)
    bus.set_state(agent, s3, ThreadState.working)
    bus.set_state(agent, s3, ThreadState.failed, "site was down")
    planner.tick()
    three = plan_tree(bus, pid)["steps"][2]
    assert three["status"] == "failed" and "site was down" in three["note"]


def test_failed_step_skips_its_dependent_and_the_answer_says_how_far_it_got():
    bus = Bus(Store(), router=RouterConfig(verify=False))
    agent, _ = bus.register(AgentCard(name="helper", capabilities=ALL))
    planner = Planner(bus)
    pid = three_steps(planner)
    s1, _, s3 = (s["thread_id"] for s in planner.view(pid)["steps"])
    bus.claim(agent, s1)
    bus.set_state(agent, s1, ThreadState.failed, "site was down")
    submit(bus, agent, s3, "Tweets.")
    planner.tick()
    tree = plan_tree(bus, pid)
    assert [s["status"] for s in tree["steps"]] == ["failed", "skipped", "done"]
    assert tree["steps"][1]["label"].startswith("Skipped because an earlier step")
    assert tree["answer"]["status"] == "failed" and tree["answer"]["label"] == "Finished 1 of 3 steps"
    assert "Tweets." in tree["answer"]["text"]


def test_every_planner_step_state_has_a_place_in_the_tree():
    assert set(STEP_STATES) == {WAITING, SENT, DONE, FAILED, SKIPPED, NO_AGENT}
    assert set(STATUSES) == {"queued", "working", "in_review", "sent_back", "waiting_on_owner", "paused", "done", "failed", "skipped"}


def test_only_plans_are_trees_and_reading_changes_nothing(reviewed):
    bus, agent, planner = reviewed
    pid = sent_back_plan(bus, agent, planner)
    before = bus.get_thread(pid).model_dump_json()
    seq = bus.store.last_seq
    trees = plan_trees(bus)
    assert [t["thread_id"] for t in trees] == [pid]
    assert bus.get_thread(pid).model_dump_json() == before and bus.store.last_seq == seq
    step = bus.get_thread(trees[0]["steps"][0]["thread_id"])
    with pytest.raises(NotFound):
        plan_tree(bus, step.id)


# -------------------------------------------------------------------- API

def test_tree_api():
    bus = Bus(Store(), router=RouterConfig(verify=False))
    app = create_app(bus, observer_token=OBS, tick_seconds=0)
    http = TestClient(app)
    Client(http=http, token=OBS).register("helper", ALL)
    pid = three_steps(app.state.planner)
    assert http.get(f"/v1/observe/plans/{pid}/tree").status_code == 401
    assert http.get("/v1/observe/plans/trees").status_code == 401
    tree = http.get(f"/v1/observe/plans/{pid}/tree", headers=H).json()
    assert [s["status"] for s in tree["steps"]] == ["queued", "queued", "queued"]
    assert tree["steps"][1]["waiting_for"] == [1] and tree["answer"]["status"] == "queued"
    listed = http.get("/v1/observe/plans/trees?limit=5", headers=H).json()["plans"]
    assert [p["thread_id"] for p in listed] == [pid]
    step = tree["steps"][0]["thread_id"]
    assert http.get(f"/v1/observe/plans/{step}/tree", headers=H).status_code == 404
    assert http.get(f"/v1/observe/plans/{pid}", headers=H).json()["steps"][0]["state"] == "sent"  # the plan view is unchanged


# ------------------------------------------------------------------- pages

def page(name: str) -> str:
    return resources.files("agentsmessenger").joinpath(name).read_text(encoding="utf-8")


def scripts(html: str) -> str:
    return "\n".join(re.findall(r"<script>(.*?)</script>", html, re.S))


def test_pages_ask_for_the_tree_and_mark_up_toggles():
    home, viewer = page("home.html"), page("viewer.html")
    assert "/v1/observe/plans/trees" in home and "/v1/observe/plans/${id}/tree" in viewer
    for html in (home, viewer):
        assert '"aria-expanded"' in html and '"aria-controls"' in html and '"ol"' in html
    assert "<script src" not in home and "<script src" not in viewer  # no new script dependencies
    assert ".pt-toggle,.pt-more{min-height:44px}" in home[home.index("@media (max-width:600px){"):]  # thumb-sized on a phone


@pytest.mark.skipif(NODE is None, reason="node is not installed")
@pytest.mark.parametrize("name", ["home.html", "viewer.html"])
def test_page_scripts_parse(tmp_path, name):
    js = tmp_path / "page.js"
    js.write_text(scripts(page(name)), encoding="utf-8")
    subprocess.run([NODE, "--check", str(js)], check=True, capture_output=True, timeout=60)


# A tiny DOM, enough for the home page's el() and plan-tree functions, so the tree renders under node.
FAKE_DOM = r"""
class Node { constructor() { this.childNodes = []; }
  append(...kids) { for (const k of kids) this.childNodes.push(typeof k === "string" ? new Text(k) : k); }
  get textContent() { return this.childNodes.map(c => c.textContent).join(""); }
  set textContent(v) { this.childNodes = [new Text(String(v))]; } }
class Text extends Node { constructor(t) { super(); this.data = t; } get textContent() { return this.data; } }
class Element extends Node {
  constructor(tag) { super(); this.tagName = tag; this.attrs = {}; this.listeners = {}; this.className = ""; this.id = ""; this.hidden = false; }
  setAttribute(k, v) { this.attrs[k] = String(v); } getAttribute(k) { return k in this.attrs ? this.attrs[k] : null; }
  addEventListener(t, f) { (this.listeners[t] = this.listeners[t] || []).push(f); } click() { for (const f of this.listeners.click || []) f({}); }
  get textContent() { return super.textContent; } set textContent(v) { super.textContent = v; } }
const document = { createElement: t => new Element(t), createTextNode: t => new Text(t) };
function html(n) {
  if (n instanceof Text) return n.data;
  const a = Object.entries(n.attrs).map(([k, v]) => ` ${k}="${v}"`).join("") + (n.className ? ` class="${n.className}"` : "") +
    (n.id ? ` id="${n.id}"` : "") + (n.hidden ? " hidden" : "");
  return `<${n.tagName}${a}>${n.childNodes.map(html).join("")}</${n.tagName}>`;
}
function find(n, test) { if (test(n)) return n; for (const c of n.childNodes || []) { const f = find(c, test); if (f) return f; } return null; }
let data;
"""

RUN = r"""
const p = JSON.parse(require("fs").readFileSync(0, "utf8"));
const tree = planTree(p, true);
const before = html(tree);
const toggle = find(tree, n => n.attrs && n.attrs["data-key"] === "tree:" + p.thread_id);
toggle.click();
const after = html(tree);
const region = find(tree, n => n.id === toggle.attrs["aria-controls"]);
data = { in_progress: [{ id: p.thread_id }, { id: p.steps[0].thread_id }, { id: "thr_other" }], done: [] };
plans = { [p.thread_id]: p };
const rows = withoutPlanParts(data.in_progress).map(r => r.id);
console.log(JSON.stringify({ before, after, hidden: region.hidden, expanded: toggle.attrs["aria-expanded"], rows }));
"""


def home_tree_code() -> str:
    js = scripts(page("home.html"))
    first = js.index("function el(")
    el = js[first: js.index("\n}\n", first) + 3]
    start = js.index("/* ------------------------------------------------------------- plan trees */")
    end = js.index("\n}\n", js.index("function planTree(")) + 3
    return FAKE_DOM + el + js[start:end] + RUN


@pytest.mark.skipif(NODE is None, reason="node is not installed")
def test_home_page_renders_a_three_step_plan_as_a_tree(tmp_path, reviewed):
    bus, agent, planner = reviewed
    tree = plan_tree(bus, sent_back_plan(bus, agent, planner))
    js = tmp_path / "tree.js"
    js.write_text(home_tree_code(), encoding="utf-8")
    run = subprocess.run([NODE, str(js)], input=json.dumps(tree), capture_output=True, text=True, check=True, timeout=60)
    out = json.loads(run.stdout)
    before = out["before"]
    assert before.count('<li class="pt-step">') == 3 and '<ol role="list" aria-label="Steps" class="pt-steps"' in before
    assert '<span class="pill st-sent_back">Sent back</span>' in before and "Too long; cut it to one page" in before
    assert "Waits for step 1" in before and "Needs step 1" in before and "Agent: helper" in before
    assert "<time datetime=" in before and "Combined answer" in before and "Plan the launch" in before
    assert 'aria-expanded="true"' in before and "Hide 3 steps" in before
    assert out["expanded"] == "false" and out["hidden"] is True and "Show 3 steps" in out["after"]
    assert out["rows"] == [tree["thread_id"], "thr_other"]  # the step's own row folds into its plan
