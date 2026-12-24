"""The console's "Message as human" box keeps what the owner typed when the open thread is rebuilt.

The console (viewer.html) rebuilds the open thread on every live update, on its 15-second poll and after any
button, and skips a refresh only while that box has focus. A draft the owner typed, then left to read the thread
or press another button, was wiped by the next rebuild. These tests run the page's script in Node against a tiny
fake DOM (skipped without `node`).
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
    this.style = {}; this.dataset = {}; this.id = "";
  }
  setAttribute(k, v) { this.attrs[k] = String(v); if (k === "id") this.id = String(v); }
  toggleAttribute() {}
  addEventListener(type, fn) { (this.on[type] = this.on[type] || []).push(fn); }
  append(...kids) { this.kids.push(...kids); }
  replaceChildren(...kids) { this.kids = [...kids]; }
  focus() { document.activeElement = this; }
  requestSubmit() {}
  get textContent() { return this.kids.map((k) => k.textContent).join(""); }
  set textContent(v) { this.kids = v ? [new Text(String(v))] : []; }
}
const roots = {};
function find(node, test) {
  if (!(node instanceof Elem)) return null;
  if (test(node)) return node;
  for (const k of node.kids) { const hit = find(k, test); if (hit) return hit; }
  return null;
}
globalThis.Node = Node;
globalThis.document = {
  createElement: (tag) => new Elem(tag), createTextNode: (s) => new Text(s), activeElement: null,
  getElementById: (id) => {
    for (const root of Object.values(roots)) { const hit = find(root, (n) => n !== root && n.id === id); if (hit) return hit; }
    if (id === "say") return null;  // built by the page, not part of its static HTML
    if (!roots[id]) { roots[id] = new Elem("div"); roots[id].id = id; }
    return roots[id];
  },
};
globalThis.EventSource = class { addEventListener() {} close() {} };
globalThis.localStorage = { getItem: () => "", setItem() {} };
let tick = null;
globalThis.setInterval = (fn) => { tick = fn; return 1; };
globalThis.clearInterval = () => {};
globalThis.alert = () => {};
globalThis.window = globalThis;
const settle = () => new Promise((done) => setTimeout(done, 200));
const posts = [];
const reply = (body) => ({ ok: true, status: 200, statusText: "OK", json: async () => body });
const THREAD = (id) => ({ id, subject: "Fix " + id, state: "open", blackboard: {}, market: {}, routing: {}, verification: {},
  kind: "code", spent_usd: 0, message_count: 1 });
globalThis.fetch = async (path, opts = {}) => {
  if (opts.method === "POST") posts.push([path, JSON.parse(opts.body || "null")]);
  await null;
  if (path === "/v1/observe/threads") return reply([THREAD("t1"), THREAD("t2")]);
  if (path === "/v1/agents/stats") return reply([]);
  if (path === "/v1/leaderboard") return reply({ boards: {}, badges: {} });
  const ctx = /^\/v1\/threads\/(t\d)\/context/.exec(path);
  if (ctx) return reply({ thread: THREAD(ctx[1]), summary: "", memory: [] });
  if (/^\/v1\/threads\/t\d\/messages$/.test(path)) return reply([]);
  return reply({});
};
"""

RUN = r"""
(async () => {
  await settle();
  $("tok").value = "obs_x";
  for (const fn of $("auth").on.submit) fn({ preventDefault() {} });
  selected = "t1";
  await settle();
  const say = () => $("say");
  const out = {};
  say().value = "please also cover the 404 case";
  say().focus();
  tick();  // a live update while the owner types: no refresh
  await settle();
  out.while_typing = say().value;
  document.activeElement = null;  // the owner clicks elsewhere to read the thread
  tick();  // the next live update or the 15-second poll
  await settle();
  out.after_refresh = say().value;
  selected = "t2"; await refresh();
  out.other_thread = say().value;
  selected = "t1"; await refresh();
  out.back = say().value;
  const form = find(roots.thread, (n) => n.tag === "form");
  for (const fn of form.on.submit) await fn({ preventDefault() {} });
  await settle();
  out.sent = posts.filter(([p]) => p === "/v1/observe/threads/t1/messages").map(([, body]) => body.text);
  out.after_send = say().value;
  console.log(JSON.stringify(out));
})().catch((e) => { console.error(e); process.exit(1); });
"""


def run_console() -> dict:
    html = resources.files("agentsmessenger").joinpath("viewer.html").read_text(encoding="utf-8")
    scripts = re.findall(r"<script>(.*?)</script>", html, re.DOTALL)
    assert len(scripts) == 1
    out = subprocess.run([NODE, "-e", FAKE_DOM + scripts[0] + RUN], capture_output=True, text=True, check=False, timeout=60)
    assert out.returncode == 0, out.stderr[-2000:]
    return json.loads(out.stdout.strip().splitlines()[-1])


@NEEDS_NODE
def test_message_draft_survives_a_refresh_and_a_switch_of_thread():
    out = run_console()
    assert out["while_typing"] == "please also cover the 404 case"
    assert out["after_refresh"] == "please also cover the 404 case"
    assert out["other_thread"] == ""  # a draft belongs to its own thread
    assert out["back"] == "please also cover the 404 case"


@NEEDS_NODE
def test_sent_message_leaves_the_box_empty():
    out = run_console()
    assert out["sent"] == ["please also cover the 404 case"]
    assert out["after_send"] == ""
