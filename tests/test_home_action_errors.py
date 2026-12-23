"""The owner's home page tells the owner when an agent or answer button's request fails.

"Send answer", an agent's Pause/Resume, "Check connection" and "New connect link" used to `await api()` with no
catch, so a failed request (thread already answered, agent removed, session expired) became an unhandled promise
rejection that only the browser console saw, and a failed answer was wiped by the next refresh. These tests run the
home page's whole script in Node against a tiny fake DOM, press those buttons while every action request fails, and
check that the owner sees the server's reason, nothing goes unhandled, and a typed answer survives until it is sent.
"""

import json
import re
import shutil
import subprocess
from importlib import resources

import pytest

NODE = shutil.which("node")
NEEDS_NODE = pytest.mark.skipif(NODE is None, reason="needs node to run the home page's script")

# Just enough DOM for the home page's script: elements, text nodes, listeners, getElementById, a dialog.
FAKE_DOM = r"""
class Node {}
class Text extends Node { constructor(data) { super(); this.data = data; } get textContent() { return this.data; } }
class Elem extends Node {
  constructor(tag) {
    super(); this.tag = tag; this.kids = []; this.attrs = {}; this.on = {};
    this.hidden = false; this.value = ""; this.style = {}; this.open = false;
  }
  setAttribute(k, v) { this.attrs[k] = String(v); if (k === "hidden") this.hidden = true; if (k === "id") this.id = v; }
  addEventListener(type, fn) { (this.on[type] = this.on[type] || []).push(fn); }
  append(...kids) { this.kids.push(...kids); }
  replaceChildren(...kids) { this.kids = [...kids]; }
  showModal() { this.open = true; }
  close() { this.open = false; }
  get textContent() { return this.kids.map((k) => k.textContent).join(""); }
  set textContent(v) { this.kids = v ? [new Text(String(v))] : []; }
}
const byId = {};
globalThis.Node = Node;
globalThis.document = {
  createElement: (tag) => new Elem(tag), createTextNode: (s) => new Text(s), activeElement: null,
  getElementById: (id) => (byId[id] = byId[id] || new Elem("div")),
};
globalThis.EventSource = class { addEventListener() {} close() {} };
globalThis.setInterval = () => 0;
const alerts = [], unhandled = [];
globalThis.alert = (m) => alerts.push(m);
process.on("unhandledRejection", (e) => unhandled.push(String(e && e.message)));
const posts = [];
let failing = false;
const AGENT = { id: "a1", name: "muse1", kind: "muse", connected: true, status: "ok", last_seen: "now", paused: false,
  headline: "Ready", good_at: null };
const READS = {
  "/v1/session": { signed_in: true }, "/v1/onboard/options": {}, "/v1/observe/schedules": [],
  "/v1/observe/workload": { agents: [], suggestions: [] },
  "/v1/observe/home": { health: [], in_progress: [], done: [], spend: null, agents: [AGENT],
    waiting_on_you: [{ id: "t1", type: "ask", subject: "Which repo?", status: "waiting", updated: "now", question: "Which repo?" }] },
};
globalThis.fetch = async (path, opts = {}) => {
  if (opts.method === "POST") posts.push(path);
  const why = { error: "not_found", message: "no such thing: " + path };
  if (failing && !(path in READS)) return { ok: false, status: 404, statusText: "Not Found", json: async () => why };
  return { ok: true, status: 200, json: async () => READS[path] || {} };
};
function find(node, test) {
  if (!(node instanceof Elem)) return null;
  if (test(node)) return node;
  for (const k of node.kids) { const hit = find(k, test); if (hit) return hit; }
  return null;
}
const $ = (id) => document.getElementById(id);
const button = (box, text) => find(box, (n) => n.tag === "button" && n.textContent === text);
const answerBox = () => find($("waiting"), (n) => n.tag === "textarea");
const fire = (node, type) => { for (const fn of node.on[type] || []) fn({ preventDefault() {} }); };  // the browser drops the promise
const settle = () => new Promise((done) => setTimeout(done, 20));
"""

HARNESS = r"""
(async () => {
  await settle();
  failing = true;
  const out = {};
  const check = async (name, press) => {
    alerts.length = 0; unhandled.length = 0; posts.length = 0;
    await press(); await settle();
    out[name] = { alerts: [...alerts], unhandled: [...unhandled], posts: [...posts] };
  };
  await check("pause", () => fire(button($("agents"), "Pause"), "click"));
  await check("new_link", () => fire(button($("agents"), "New connect link"), "click"));
  out.new_link.dialog = $("dlg").open;
  await check("check", () => fire(button($("agents"), "Check connection"), "click"));
  const checks = find($("agents"), (n) => n.className === "checks");
  out.check.shown = checks.hidden ? null : checks.textContent;
  const ta = answerBox();
  ta.value = "the agents repo";
  fire(ta, "input");
  await check("answer", () => fire(button($("waiting"), "Send answer"), "click"));
  const err = find($("waiting"), (n) => n.className === "err");
  out.answer.error = err && err.textContent;
  out.answer.disabled = button($("waiting"), "Send answer").disabled;
  out.answer.draft = answerBox().value;
  await refresh();
  out.answer.after_refresh = answerBox().value;
  failing = false;
  await check("answer_ok", () => fire(button($("waiting"), "Send answer"), "click"));
  out.answer_ok.after_refresh = answerBox().value;
  console.log(JSON.stringify(out));
})().catch((e) => { console.error(e); process.exit(1); });
"""


def press_failing_buttons() -> dict:
    html = resources.files("agentsmessenger").joinpath("home.html").read_text(encoding="utf-8")
    scripts = re.findall(r"<script>(.*?)</script>", html, re.DOTALL)
    assert len(scripts) == 1
    out = subprocess.run([NODE, "-e", FAKE_DOM + scripts[0] + HARNESS], capture_output=True, text=True, check=True, timeout=60)
    return json.loads(out.stdout.strip().splitlines()[-1])


@NEEDS_NODE
def test_failed_agent_buttons_tell_the_owner_why():
    out = press_failing_buttons()
    assert out["pause"] == {"alerts": ["no such thing: /v1/observe/agents/a1/pause"], "unhandled": [],
                            "posts": ["/v1/observe/agents/a1/pause"]}
    assert out["new_link"] == {"alerts": ["no such thing: /v1/observe/agents/a1/pair"], "unhandled": [],
                               "posts": ["/v1/observe/agents/a1/pair"], "dialog": False}
    assert out["check"] == {"alerts": [], "unhandled": [], "posts": [], "shown": "no such thing: /v1/observe/agents/a1/check"}


@NEEDS_NODE
def test_failed_answer_shows_why_and_keeps_what_the_owner_typed():
    out = press_failing_buttons()
    answer = out["answer"]
    assert answer["unhandled"] == []
    assert answer["alerts"] == []
    assert answer["posts"] == ["/v1/observe/threads/t1/messages"]
    assert answer["error"] == "no such thing: /v1/observe/threads/t1/messages"
    assert answer["disabled"] is False
    assert answer["draft"] == "the agents repo"
    assert answer["after_refresh"] == "the agents repo"


@NEEDS_NODE
def test_a_good_answer_is_sent_and_its_draft_cleared():
    out = press_failing_buttons()
    assert out["answer_ok"] == {"alerts": [], "unhandled": [], "posts": ["/v1/observe/threads/t1/messages"], "after_refresh": ""}
