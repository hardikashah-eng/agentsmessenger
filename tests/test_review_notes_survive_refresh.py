"""A review note the owner is typing survives the page's own refreshes.

Both owner pages rebuild their review controls on every refresh: the home page's "Waiting on you" list on its
20-second poll, on live updates and after any other button; the console's open thread on every live update and
its 15-second poll. The note box ("what to fix, or why it's good" / "Notes for the worker") was created empty
each time, so a note being typed was wiped, the focus left the box, and "Send back" then sent the worker no
note at all. These tests run each page's script in Node against a tiny fake DOM.
"""

import json
import re
import shutil
import subprocess
from importlib import resources

import pytest

NODE = shutil.which("node")
NEEDS_NODE = pytest.mark.skipif(NODE is None, reason="needs node to run the page's script")

FAKE_DOM = r"""
class Node {}
class Text extends Node { constructor(d) { super(); this.data = d; } get textContent() { return this.data; } }
class Elem extends Node {
  constructor(tag) {
    super(); this.tag = tag; this.kids = []; this.attrs = {}; this.on = {}; this.hidden = false; this.value = "";
    this.style = {}; this.dataset = {};
  }
  setAttribute(k, v) {
    this.attrs[k] = String(v);
    if (k.startsWith("data-")) this.dataset[k.slice(5)] = String(v);
    if (k === "id") this.id = String(v);
    if (k === "value") this.value = String(v);  // a new input shows its value attribute
  }
  addEventListener(type, fn) { (this.on[type] = this.on[type] || []).push(fn); }
  append(...kids) { this.kids.push(...kids); }
  replaceChildren(...kids) { this.kids = [...kids]; }
  focus() { document.activeElement = this; }
  showModal() {} close() {} requestSubmit() {}
  get textContent() { return this.kids.map((k) => k.textContent).join(""); }
  set textContent(v) { this.kids = v ? [new Text(String(v))] : []; }
}
const byId = {};
function find(node, test) {
  if (!(node instanceof Elem)) return null;
  if (test(node)) return node;
  for (const k of node.kids) { const hit = find(k, test); if (hit) return hit; }
  return null;
}
globalThis.Node = Node;
globalThis.CSS = { escape: (s) => s };
globalThis.document = {
  createElement: (tag) => new Elem(tag), createTextNode: (s) => new Text(s), activeElement: null,
  getElementById: (id) => (byId[id] = byId[id] || new Elem("div")),
  querySelector: (sel) => {
    const key = /data-key="(.*)"/.exec(sel)[1];
    for (const root of Object.values(byId)) { const hit = find(root, (n) => n.dataset.key === key); if (hit) return hit; }
    return null;
  },
};
globalThis.EventSource = class { addEventListener() {} close() {} };
globalThis.localStorage = { getItem: () => "", setItem() {} };
let tick = null;
globalThis.setInterval = (fn) => { tick = fn; return 1; };
globalThis.clearInterval = () => {};
globalThis.alert = () => {};
const settle = () => new Promise((done) => setTimeout(done, 200));
const type = (box, text) => { box.value = text; for (const fn of box.on.input || []) fn({}); };
const press = async (button) => { for (const fn of button.on.click || []) await fn({ preventDefault() {} }); await settle(); };
const posts = [], reads = [];
const reply = (body) => ({ ok: true, status: 200, statusText: "OK", json: async () => body });
let serve = () => reply({});  // each page's harness sets its own answers
globalThis.fetch = async (path, opts = {}) => {
  if (opts.method === "POST") posts.push([path, JSON.parse(opts.body || "null")]); else reads.push(path);
  await null;  // the page's first requests start before the harness below sets `serve`
  return serve(path);
};
globalThis.window = globalThis;
"""

HOME_RUN = r"""
let waiting = [{ id: "t1", type: "approve", subject: "Fix login", status: "Waiting for you to check the result",
  updated: "now", result: "Fixed the login form." }];
serve = (path) => {
  if (path === "/v1/session") return reply({ signed_in: true });
  if (path === "/v1/observe/schedules") return reply([]);
  if (path === "/v1/observe/home") {
    return reply({ health: [], in_progress: [], done: [], spend: null, agents: [], waiting_on_you: waiting });
  }
  return reply({});
};
(async () => {
  await settle();
  const note = () => find(document.getElementById("waiting"), (n) => n.tag === "input");
  const sendBack = () => find(document.getElementById("waiting"), (n) => n.tag === "button" && n.textContent === "Send back");
  const out = {};
  type(note(), "the reset link still 404s");
  note().focus();
  await refresh();  // the 20-second poll
  out.after_poll = { note: note().value, focused: document.activeElement === note() };
  await press(sendBack());
  out.sent = posts.filter(([p]) => p.endsWith("/verdict")).map(([, body]) => body);
  waiting = [];
  await refresh();  // the worker took it back
  waiting = [{ id: "t1", type: "approve", subject: "Fix login", status: "", updated: "now", result: "Second try." }];
  await refresh();  // and sent a new result
  out.next_result = note().value;
  console.log(JSON.stringify(out));
})().catch((e) => { console.error(e); process.exit(1); });
"""

VIEWER_RUN = r"""
let thread = { id: "t1", state: "verifying", routing: {}, market: {}, owner: "a1", kind: "code",
  verification: { status: "pending", verifier: "human", worker: "a1", result_seq: 7, history: [] } };
serve = (path) => {
  if (path === "/v1/observe/threads") return reply([]);
  if (path === "/v1/agents/stats") return reply([]);
  if (path === "/v1/leaderboard") return reply({ boards: {}, badges: {} });
  return reply({});
};
(async () => {
  await settle();
  const render = () => { const box = new Elem("div"); renderCoordination(thread, "t1", box); return box; };
  const note = (box) => find(box, (n) => n.tag === "input" && n.attrs["aria-label"] === "Review notes");
  const out = {};
  const first = render();
  type(note(first), "missing the error case");
  out.rebuilt = note(render()).value;  // a live update rebuilds the open thread
  thread = { ...thread, verification: { ...thread.verification, result_seq: 9 } };
  out.next_result = note(render()).value;

  $("tok").value = "obs_x";
  for (const fn of $("auth").on.submit) fn({ preventDefault() {} });
  await settle();
  const box = render();
  note(box).focus();
  reads.length = 0;
  tick();  // the 15-second poll, or a live update
  await settle();
  out.refreshed_while_typing = reads.includes("/v1/observe/threads");
  document.activeElement = null;
  tick();
  await settle();
  out.refreshed_after = reads.includes("/v1/observe/threads");
  console.log(JSON.stringify(out));
})().catch((e) => { console.error(e); process.exit(1); });
"""


def run_page(name: str, harness: str) -> dict:
    html = resources.files("agentsmessenger").joinpath(name).read_text(encoding="utf-8")
    scripts = re.findall(r"<script>(.*?)</script>", html, re.DOTALL)
    assert len(scripts) == 1
    out = subprocess.run([NODE, "-e", FAKE_DOM + scripts[0] + harness], capture_output=True, text=True, check=False,
                         timeout=60)
    assert out.returncode == 0, out.stderr[-2000:]
    return json.loads(out.stdout.strip().splitlines()[-1])


@NEEDS_NODE
def test_home_page_note_survives_a_refresh_and_reaches_the_worker():
    out = run_page("home.html", HOME_RUN)
    assert out["after_poll"] == {"note": "the reset link still 404s", "focused": True}
    assert out["sent"] == [{"verdict": "reject", "notes": "the reset link still 404s"}]
    assert out["next_result"] == ""  # sent with the decision; the next result starts with an empty box


@NEEDS_NODE
def test_console_note_survives_a_rebuild_and_pauses_refresh_while_typing():
    out = run_page("viewer.html", VIEWER_RUN)
    assert out["rebuilt"] == "missing the error case"
    assert out["next_result"] == ""
    assert out["refreshed_while_typing"] is False
    assert out["refreshed_after"] is True
