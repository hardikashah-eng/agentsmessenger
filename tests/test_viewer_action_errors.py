"""The advanced view (/console) tells the owner when a button's request fails.

Pause/Resume (agent and thread), Send, a memory's Open and Add agent used to `await api()` with no catch, so a
failed request (expired token, deleted thread, guard refusal) became an unhandled promise rejection that only the
browser console saw. These tests run the viewer's whole script in Node against a tiny fake DOM, press those
buttons while every request fails, and check that the owner gets the server's reason and nothing goes unhandled.
"""

import json
import re
import shutil
import subprocess
from importlib import resources

import pytest

NODE = shutil.which("node")
NEEDS_NODE = pytest.mark.skipif(NODE is None, reason="needs node to run the viewer's script")

# Just enough DOM for the viewer's script: elements, text nodes, listeners, getElementById.
FAKE_DOM = r"""
class Node {}
class Text extends Node { constructor(data) { super(); this.data = data; } get textContent() { return this.data; } }
class Elem extends Node {
  constructor(tag) { super(); this.tag = tag; this.kids = []; this.attrs = {}; this.on = {}; this.hidden = false; this.value = ""; this.style = {}; }
  setAttribute(k, v) { this.attrs[k] = String(v); if (k === "hidden") this.hidden = true; if (k === "id") this.id = v; }
  toggleAttribute(k) { if (k === "hidden") this.hidden = !this.hidden; }
  addEventListener(type, fn) { (this.on[type] = this.on[type] || []).push(fn); }
  append(...kids) { this.kids.push(...kids); }
  replaceChildren(...kids) { this.kids = [...kids]; }
  querySelectorAll() { return []; }
  requestSubmit() {}
  get textContent() { return this.kids.map((k) => k.textContent).join(""); }
  set textContent(v) { this.kids = v ? [new Text(String(v))] : []; }
}
const byId = {};
globalThis.Node = Node;
globalThis.document = {
  createElement: (tag) => new Elem(tag), createTextNode: (s) => new Text(s), activeElement: null,
  getElementById: (id) => (byId[id] = byId[id] || new Elem("div")),
};
globalThis.window = globalThis;
globalThis.localStorage = { getItem: () => "obs_test", setItem: () => {} };
globalThis.EventSource = class { addEventListener() {} close() {} };
globalThis.setInterval = () => 0;
const alerts = [], unhandled = [];
globalThis.alert = (m) => alerts.push(m);
process.on("unhandledRejection", (e) => unhandled.push(String(e && e.message)));
const posts = [];
let failing = false;
const READS = {
  "/v1/observe/threads": [], "/v1/agents/stats": [], "/v1/leaderboard": {},
  "/v1/threads/t1/context?recent=0": { summary: "", memory: [{ id: "m1", key: "k", visibility: "shared", owner: "a1", version: 1,
    tokens: 3, summary: "" }], thread: { subject: "Fix it", state: "working", blackboard: {}, owner: "a1" } },
  "/v1/threads/t1/messages": [],
};
globalThis.fetch = async (path, opts = {}) => {
  if (opts.method === "POST") posts.push([path, opts.body]);
  const why = { error: "not_found", message: "no such thing: " + path };
  if (failing && !(path in READS)) return { ok: false, statusText: "Not Found", json: async () => why };
  return { ok: true, json: async () => READS[path] || {} };
};
function find(node, test) {
  if (!(node instanceof Elem)) return null;
  if (test(node)) return node;
  for (const k of node.kids) { const hit = find(k, test); if (hit) return hit; }
  return null;
}
const button = (box, text) => find(box, (n) => n.tag === "button" && n.textContent === text);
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
    out[name] = { alerts: [...alerts], unhandled: [...unhandled], posts: posts.map((p) => p[0]) };
  };
  renderAgents([{ agent: "a1", name: "worker", paused: false, online: true, vendor: "", capabilities: [], approved: 0,
    rejected: 0, failed: 0, timeouts: 0, reviews: 0, balance_usd: 0, cost_hint_usd: null }]);
  await check("pause_agent", () => fire(button($("agents"), "Pause"), "click"));
  await renderThread("t1");
  const box = $("thread");
  await check("pause_thread", () => fire(button(box, "Pause thread"), "click"));
  await renderThread("t1");
  await check("open_memory", () => fire(button($("thread"), "Open"), "click"));
  await renderThread("t1");
  const ta = find($("thread"), (n) => n.tag === "textarea");
  ta.value = "please retry";
  await check("send", () => fire(find($("thread"), (n) => n.tag === "form"), "submit"));
  out.send.draft = ta.value;
  $("addagent").hidden = true;
  await check("add_agent", () => fire($("addbtn"), "click"));
  failing = false;
  await renderThread("t1");
  const ok = find($("thread"), (n) => n.tag === "textarea");
  ok.value = "done now";
  await check("send_ok", () => fire(find($("thread"), (n) => n.tag === "form"), "submit"));
  out.send_ok.draft = ok.value;
  console.log(JSON.stringify(out));
})().catch((e) => { console.error(e); process.exit(1); });
"""


def press_failing_buttons() -> dict:
    html = resources.files("agentsmessenger").joinpath("viewer.html").read_text(encoding="utf-8")
    scripts = re.findall(r"<script>(.*?)</script>", html, re.S)
    assert len(scripts) == 1
    out = subprocess.run([NODE, "-e", FAKE_DOM + scripts[0] + HARNESS], capture_output=True, text=True, check=True, timeout=60)
    return json.loads(out.stdout.strip().splitlines()[-1])


@NEEDS_NODE
def test_failed_console_actions_tell_the_owner_why():
    out = press_failing_buttons()
    expected = {
        "pause_agent": "/v1/observe/agents/a1/pause",
        "pause_thread": "/v1/observe/threads/t1/pause",
        "open_memory": "/v1/memory/m1",
        "send": "/v1/observe/threads/t1/messages",
        "add_agent": "/v1/onboard/options",
    }
    for action, path in expected.items():
        assert out[action]["unhandled"] == [], action
        assert out[action]["alerts"] == ["no such thing: " + path], action


@NEEDS_NODE
def test_failed_send_keeps_the_draft_and_a_good_send_clears_it():
    out = press_failing_buttons()
    assert out["send"]["posts"] == ["/v1/observe/threads/t1/messages"]
    assert out["send"]["draft"] == "please retry"
    assert out["send_ok"] == {"alerts": [], "unhandled": [], "posts": ["/v1/observe/threads/t1/messages"], "draft": ""}
