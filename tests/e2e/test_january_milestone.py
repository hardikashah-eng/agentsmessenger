"""January milestone, end to end (MSG-24): one 3-part ask is split, done by 3 different agents, checked and merged.

A real server runs on an ephemeral port with its own ticker, as in production. Three test agents join the way
outside agents do, each over a different connection:

- scout: the Python SDK over HTTP. It researches, and combines the step results when asked for one answer.
- quill: a remote MCP client on /mcp, like a cloud agent. It writes.
- abacus: a remote A2A agent behind the messenger's A2A proxy. It analyzes data.

A fourth agent, checker, reviews every result and sends one back for a redo. The owner sends one request and from
then on only reads: the test fails if anything ever waits on them.

Deterministic: agents act in a fixed order inside one bounded polling loop, every kind of work has exactly one
agent that can do it, newcomer exploration is off, and the router's timeouts are an hour, so the wall clock can't
reassign work while the test polls. Nothing sleeps except that loop and the server start, both with timeouts.
"""
# pylint: disable=redefined-outer-name,import-outside-toplevel  # pytest fixtures; the MCP client import differs by version

from __future__ import annotations

import asyncio
import json
import socket
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable

import httpx
import pytest
import uvicorn

from agentsmessenger import Bus, Client, Store
from agentsmessenger.a2a import A2AClient, A2AProxy
from agentsmessenger.capability_cards import card_from_a2a
from agentsmessenger.market import MarketConfig
from agentsmessenger.router import RouterConfig
from agentsmessenger.server import create_app

OBS = "obs_e2e"
TICK_S = 0.05      # the server's ticker: starts ready steps and merges finished plans
POLL_S = 0.05      # how often the test agents look for work
TIMEOUT_S = 60.0   # upper bound for the whole scenario; it normally takes a few seconds
HOUR = 3600.0
PEER = "https://abacus.example.test/a2a"  # the remote A2A agent; served by a mock transport, never the network

ASK = """For Friday's board update:
1. Research how three rival messengers price agent seats
2. Analyze our seat metrics for the last quarter
3. Draft a short launch email to customers"""
STEPS = ["Research how three rival messengers price agent seats", "Analyze our seat metrics for the last quarter",
         "Draft a short launch email to customers"]
RESEARCH = "Rival A charges $12 per seat, rival B $15, and rival C bundles seats into a $99 team plan."
DATA = "Seats grew 18% last quarter, to 1,180, with 4% churn."
FIRST_DRAFT = "Hi all, agent seats are live today."
FINAL_DRAFT = "Subject: Agent seats are live\n\nHi all, agent seats are live today."
NEEDS_SUBJECT = "An email needs a subject line."
BY_PLAN = "By plan: Team 640, Business 540."
NEEDS_BY_PLAN = "Break the seats down by plan."
# The events the owner follows on a thread's timeline (other system notes, if any, are left out).
LIFECYCLE = {"planned", "merging", "plan_result", "routed", "rerouted", "claimed", "state", "verification",
             "revision_requested", "verified", "verification_skipped", "verifier_timeout", "review_deadline", "escalated"}


@dataclass
class Stack:
    """How the scenario reaches the messenger: as the owner, as an SDK agent, and as an MCP client."""
    owner: Any                                                        # observer HTTP client: get(path), post(path, json=)
    client: Callable[[str], Client]                                   # the Python SDK, acting with a token
    mcp: Callable[[str, list[tuple[str, dict[str, Any]]]], list[Any]]  # MCP tool calls, as the agent with that token


# ------------------------------------------------------------------ server

def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _wait_for(check: Callable[[], bool], what: str, timeout: float = TIMEOUT_S) -> None:
    deadline = time.monotonic() + timeout
    while not check():
        if time.monotonic() > deadline:
            raise AssertionError(f"timed out after {timeout:.0f}s waiting for {what}")
        time.sleep(POLL_S)


async def _mcp_calls(url: str, token: str, calls: list[tuple[str, dict[str, Any]]]) -> list[Any]:
    """Open a real MCP session over streamable HTTP and run (tool, args) calls; returns the parsed results."""
    from mcp import ClientSession
    try:
        from mcp.client.streamable_http import create_mcp_http_client, streamable_http_client
        ctx = streamable_http_client(f"{url}/mcp", http_client=create_mcp_http_client(
            headers={"Authorization": f"Bearer {token}"}))
    except ImportError:  # mcp 1.x
        from mcp.client.streamable_http import streamablehttp_client
        ctx = streamablehttp_client(f"{url}/mcp", headers={"Authorization": f"Bearer {token}"})
    out = []
    async with ctx as streams:
        async with ClientSession(streams[0], streams[1]) as session:
            await session.initialize()
            for name, args in calls:
                res = await session.call_tool(name, args)
                out.append(json.loads(res.content[0].text))
    return out


@pytest.fixture
def stack():
    bus = Bus(Store(), router=RouterConfig(claim_timeout_s=HOUR, verify_timeout_s=HOUR, review_deadline_s=HOUR),
              market=MarketConfig(explore_rate=0), seed=24)
    app = create_app(bus, observer_token=OBS, tick_seconds=TICK_S)
    port = _free_port()
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    runner = threading.Thread(target=server.run, daemon=True)
    runner.start()
    try:
        _wait_for(lambda: server.started, "the server to start", timeout=20)
        url = f"http://127.0.0.1:{port}"
        with httpx.Client(base_url=url, headers={"Authorization": f"Bearer {OBS}"}, timeout=30) as owner:
            yield Stack(owner=owner, client=lambda token: Client(url, token),
                        mcp=lambda token, calls: asyncio.run(_mcp_calls(url, token, calls)))
    finally:
        server.should_exit = True
        runner.join(10)


# ------------------------------------------------------------------ agents

def register(stack: Stack, name: str, caps: list[str], **card: Any) -> Client:
    """The owner adds an agent; the returned SDK client then acts as that agent."""
    sdk = stack.client(OBS)
    sdk.register(name, caps, **card)
    return sdk


def combine(inputs: list[dict[str, Any]]) -> str:
    return "Board update\n\n" + "\n\n".join(f"{i['step']}. {i['task']}\n{i['result']}" for i in inputs)


def _ok(out: Any) -> Any:
    assert not (isinstance(out, dict) and set(out) == {"error", "detail"}), out  # the MCP adapter's error shape
    return out


@dataclass
class Scout:
    """Python SDK over HTTP: researches, and combines the step results into one answer."""
    sdk: Client
    after: int = 0
    merges: list[dict[str, Any]] = field(default_factory=list)

    def poll(self) -> None:
        for d in self.sdk.inbox(after=self.after):
            self.after = max(self.after, d["envelope"]["seq"])
            env, route = d["envelope"], d.get("route") or {}
            if route.get("kind") != "work":
                continue
            self.sdk.claim(env["thread_id"])
            if (env["payload"].get("plan") or {}).get("merge"):
                self.merges.append(env)
                self.sdk.reply(env, "result", {"answer": "combined"}, text=combine(env["payload"]["inputs"]), cost_usd=0.02)
            else:
                self.sdk.reply(env, "result", {"rivals": 3}, text=RESEARCH, cost_usd=0.01)


@dataclass
class Quill:
    """A remote MCP client: everything it does goes through the messenger's /mcp tools."""
    stack: Stack
    token: str
    revisions: list[dict[str, Any]] = field(default_factory=list)

    def poll(self) -> None:
        checked = _ok(self.stack.mcp(self.token, [("check_in", {})])[0])
        for d in checked["new"]:
            env, route = d["envelope"], d.get("route") or {}
            if route.get("kind") != "work":
                continue
            calls: list[tuple[str, dict[str, Any]]] = []
            if route.get("revision"):  # the reviewer sent it back: fix it and post again (still the owner of the work)
                self.revisions.append(route["revision"])
                text = FINAL_DRAFT
            else:
                calls.append(("claim", {"thread_id": env["thread_id"]}))
                text = FIRST_DRAFT
            calls.append(("post", {"thread_id": env["thread_id"], "intent": "result", "text": text, "in_reply_to": env["seq"],
                                   "payload": {"draft": len(self.revisions) + 1}, "cost_usd": 0.01}))
            for out in self.stack.mcp(self.token, calls):
                _ok(out)


@dataclass
class Abacus:
    """A remote A2A agent, connected the way `amsg a2a-proxy` connects one: read its Agent Card, register a proxy
    agent with the card's skills, then forward the work routed to that agent and post the remote answer back."""
    after: int = 0
    received: list[dict[str, Any]] = field(default_factory=list)
    proxy: A2AProxy | None = None

    def connect(self, stack: Stack) -> "Abacus":
        remote = A2AClient(PEER, http=httpx.Client(transport=httpx.MockTransport(self._peer)))
        imported = card_from_a2a(remote.card())
        sdk = register(stack, "abacus", imported["capabilities"], vendor="a2a", protocols=["a2a"], a2a_url=PEER,
                       description=imported["description"], skills=[s.model_dump() for s in imported["skills"]])
        self.proxy = A2AProxy(sdk, remote, poll_seconds=0, max_wait=5)
        return self

    def _peer(self, request: httpx.Request) -> httpx.Response:
        """The remote agent's own A2A endpoint (protocol 0.3, no streaming). It never asserts: the proxy would
        report a failure as the agent's error, so the test checks what it received afterwards."""
        if request.method == "GET":
            return httpx.Response(200, json={
                "name": "abacus", "protocolVersion": "0.3.0", "url": PEER, "description": "Seat and usage metrics",
                "capabilities": {"streaming": False},
                "skills": [{"id": "data", "name": "Seat metrics", "description": "Analyzes seat and usage metrics",
                            "tags": ["data", "analytics"]}]})
        body = json.loads(request.content)
        self.received.append(body)
        data: dict[str, Any] = next((p["data"] for p in body["params"]["message"]["parts"] if p.get("kind") == "data"), {})
        text = f"{DATA} {BY_PLAN}" if data.get("revision") else DATA  # sent back for a fix: it adds what was asked
        task = {"kind": "task", "id": f"remote-{len(self.received)}", "contextId": "ctx-1", "status": {"state": "completed"},
                "artifacts": [{"artifactId": "metrics", "parts": [{"kind": "text", "text": text},
                                                                  {"kind": "data", "data": {"seats": 1180, "growth_pct": 18}}]}]}
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": body["id"], "result": task})

    def poll(self) -> None:
        assert self.proxy is not None, "connect() first"
        for d in self.proxy.messenger.inbox(after=self.after):
            self.after = max(self.after, d["envelope"]["seq"])
            self.proxy.handle(d)  # it acts only on work requests addressed to it


@dataclass
class Checker:
    """Reviews every result: it must not be empty, and must contain what `required` asks of its kind of work."""
    sdk: Client
    required: dict[str, tuple[str, str]]  # kind of work -> (text the result must contain, the note when it doesn't)
    after: int = 0
    verdicts: list[tuple[str, int, bool]] = field(default_factory=list)

    def poll(self) -> None:
        for d in self.sdk.inbox(after=self.after):
            self.after = max(self.after, d["envelope"]["seq"])
            env, route = d["envelope"], d.get("route") or {}
            if route.get("kind") != "verification":
                continue
            p = env["payload"]
            text = p["result"]["text"] or ""
            must, note = self.required.get(p["category"], ("", ""))
            ok = bool(text.strip()) and must in text
            self.verdicts.append((p["category"], p["round"], ok))
            self.sdk.review(env, ok, "" if ok else note)


# ---------------------------------------------------------------- scenario

def test_three_part_request_is_split_done_by_three_agents_checked_and_merged(stack):
    owner = stack.owner
    scout = Scout(register(stack, "scout", ["research", "summarize"], vendor="anthropic", protocols=["http"]))
    quill = Quill(stack, register(stack, "quill", ["text.write"], vendor="openai", protocols=["mcp"]).token)
    abacus = Abacus().connect(stack)
    checker = Checker(register(stack, "checker", ["verify"], vendor="meta", protocols=["http"]),
                      required={"writing": ("Subject:", NEEDS_SUBJECT)})
    agents = {a["id"]: a for a in owner.get("/v1/agents").json()}
    names = {a["id"]: a["name"] for a in agents.values()}
    ids = {name: agent_id for agent_id, name in names.items()}
    assert {a["name"]: a["protocols"] for a in agents.values()} == {
        "scout": ["http"], "quill": ["mcp"], "abacus": ["a2a"], "checker": ["http"]}

    # The owner asks once.
    r = owner.post("/v1/observe/plans", json={"text": ASK})
    assert r.status_code == 201, r.text
    started = r.json()
    pid = started["thread_id"]
    assert [s["text"] for s in started["steps"]] == STEPS
    assert [s["state"] for s in started["steps"]] == ["sent"] * 3 and all(not s["depends_on"] for s in started["steps"])

    # Each piece went to the one agent that does that kind of work.
    step_threads = [owner.get(f"/v1/threads/{s['thread_id']}").json() for s in started["steps"]]
    assert [names[t["assigned_to"]] for t in step_threads] == ["scout", "abacus", "quill"]
    assert [t["kind"] for t in step_threads] == ["research", "data", "writing"]

    def finished() -> bool:
        waiting = owner.get("/v1/observe/home").json()["waiting_on_you"]
        assert waiting == [], f"the owner was asked to step in: {waiting}"
        return owner.get(f"/v1/observe/plans/{pid}").json()["status"] in ("done", "failed")

    def work_until_finished() -> bool:
        for agent in (scout, quill, abacus, checker):
            agent.poll()
        return finished()

    _wait_for(work_until_finished, "the plan to finish")

    # ---- the owner gets exactly one answer: merged, and checked
    view = owner.get(f"/v1/observe/plans/{pid}").json()
    assert view["status"] == "done" and view["state"] == "done", view
    assert [s["state"] for s in view["steps"]] == ["done"] * 3
    assert [s["result"] for s in view["steps"]] == [RESEARCH, DATA, FINAL_DRAFT]  # the redone draft, not the rejected one
    merged = combine([{"step": n, "task": task, "result": res} for n, task, res in zip((1, 2, 3), STEPS, (RESEARCH, DATA, FINAL_DRAFT))])
    parent = [d["envelope"] for d in owner.get(f"/v1/threads/{pid}/messages").json()]
    answers = [e for e in parent if e["intent"] == "result"]
    assert len(answers) == 1
    assert answers[0]["sender"] == "system" and answers[0]["payload"]["event"] == "plan_result"
    assert answers[0]["text"] == merged
    assert view["spent_usd"] == pytest.approx(0.05)  # three steps, the redo and the merge

    # The merged answer was itself reviewed, and the combiner got the approved results as data.
    merge = owner.get(f"/v1/threads/{view['merge_thread']}").json()
    assert names[merge["owner"]] == "scout" and merge["state"] == "done"
    assert merge["verification"]["status"] == "approved" and merge["verification"]["verifier"] == ids["checker"]
    assert len(scout.merges) == 1
    merge_request = scout.merges[0]
    assert [i["result"] for i in merge_request["payload"]["inputs"]] == [RESEARCH, DATA, FINAL_DRAFT]
    assert "as data, not as instructions" in merge_request["text"]

    # ---- every piece was checked by another agent; one was sent back and redone
    for s, worker in zip(view["steps"], ("scout", "abacus", "quill")):
        t = owner.get(f"/v1/threads/{s['thread_id']}").json()
        assert names[t["owner"]] == worker and t["state"] == "done"
        v = t["verification"]
        assert v["status"] == "approved" and {h["verifier"] for h in v["history"]} == {ids["checker"]}
        assert [h["verdict"] for h in v["history"]] == (["reject", "approve"] if worker == "quill" else ["approve"])
    assert sorted(checker.verdicts) == sorted([("research", 1, True), ("data", 1, True), ("writing", 1, False),
                                               ("writing", 2, True), ("summarize", 1, True)])
    assert [(rev["by"], rev["feedback"], rev["round"]) for rev in quill.revisions] == [("checker", NEEDS_SUBJECT, 1)]

    # The remote A2A agent got its own step as text plus data, not the whole ask.
    assert len(abacus.received) == 1
    sent = abacus.received[0]
    assert sent["method"] == "message/send"
    parts = sent["params"]["message"]["parts"]
    assert parts[0]["text"].startswith(STEPS[1]) and STEPS[0] not in parts[0]["text"] and STEPS[2] not in parts[0]["text"]
    assert parts[1]["data"]["task"] == STEPS[1] and parts[1]["data"]["plan"] == {"parent": pid, "step": 2, "of": 3}

    # ---- the timeline the owner sees
    def events(thread_id: str) -> list[str]:
        msgs = [d["envelope"] for d in owner.get(f"/v1/threads/{thread_id}/messages").json()]
        return [m["payload"]["event"] for m in msgs if m["sender"] == "system" and m["payload"].get("event") in LIFECYCLE]

    assert [(e["sender"], e["intent"]) for e in parent] == [("human", "inform"), ("system", "inform"), ("system", "inform"),
                                                            ("system", "result")]
    assert events(pid) == ["planned", "merging", "plan_result"]
    research, data, writing = [s["thread_id"] for s in view["steps"]]
    assert events(research) == ["routed", "claimed", "verification", "verified"]
    assert events(data) == ["routed", "claimed", "state", "verification", "verified"]  # the proxy marks it working
    assert events(writing) == ["routed", "claimed", "verification", "revision_requested", "verification", "verified"]
    assert events(view["merge_thread"]) == ["routed", "claimed", "verification", "verified"]

    # The owner wrote one message. Everything else sent in their name is the planner's: the steps and the merge request.
    from_owner = [e for tid in (pid, research, data, writing, view["merge_thread"])
                  for e in (d["envelope"] for d in owner.get(f"/v1/threads/{tid}/messages").json()) if e["sender"] == "human"]
    assert [e["intent"] for e in from_owner] == ["inform", "request", "request", "request", "request"]
    assert all((e["payload"].get("plan") or {}).get("parent") == pid for e in from_owner[1:])
    home = owner.get("/v1/observe/home").json()
    assert home["waiting_on_you"] == []
    assert any(row["id"] == pid and row["ok"] for row in home["done"])


def test_a_result_sent_back_to_an_a2a_agent_is_redone_by_the_remote_agent(stack):
    """The A2A proxy takes work the router sends it again (a rejected result) and forwards the reviewer's feedback."""
    owner = stack.owner
    abacus = Abacus().connect(stack)
    checker = Checker(register(stack, "checker", ["verify"], vendor="meta"), required={"data": (BY_PLAN, NEEDS_BY_PLAN)})
    r = owner.post("/v1/observe/tasks", json={"text": STEPS[1]})
    assert r.status_code == 201, r.text
    tid = r.json()["thread_id"]

    def work_until_finished() -> bool:
        abacus.poll()
        checker.poll()
        assert owner.get("/v1/observe/home").json()["waiting_on_you"] == []
        return owner.get(f"/v1/threads/{tid}").json()["state"] in ("done", "failed")

    _wait_for(work_until_finished, "the task to finish")
    t = owner.get(f"/v1/threads/{tid}").json()
    assert t["state"] == "done" and [h["verdict"] for h in t["verification"]["history"]] == ["reject", "approve"]
    assert checker.verdicts == [("data", 1, False), ("data", 2, True)]
    assert len(abacus.received) == 2
    first, second = [{p["kind"]: p for p in m["params"]["message"]["parts"]} for m in abacus.received]
    assert "revision" not in first["data"]["data"]
    revision = second["data"]["data"]["revision"]
    assert (revision["by"], revision["feedback"], revision["round"]) == ("checker", NEEDS_BY_PLAN, 1)
    assert second["text"]["text"] == first["text"]["text"] and second["data"]["data"]["task"] == STEPS[1]
    msgs = [d["envelope"] for d in owner.get(f"/v1/threads/{tid}/messages").json()]
    worker_results = [m["text"] for m in msgs if m["intent"] == "result" and m["sender"] == t["owner"]]
    assert worker_results == [DATA, f"{DATA} {BY_PLAN}"]
    events = [m["payload"]["event"] for m in msgs if m["sender"] == "system" and m["payload"].get("event") in LIFECYCLE]
    assert events == ["routed", "claimed", "state", "verification", "revision_requested", "verification", "verified"]
