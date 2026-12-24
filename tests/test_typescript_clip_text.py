"""The TypeScript SDK cuts a subject or a failure reason the way Python's text[:n] does.

String.slice counts UTF-16 units, so a cut could stop between the halves of an emoji; the
server refuses such a string (422) and the message is lost. Node runs the SDK here and
Python checks what it would send, as the server does. Skipped where Node can't run
TypeScript; sdk/typescript/test/clip-text.test.ts checks the same cuts in `npm test`.
"""

import json
import shutil
import subprocess
from pathlib import Path

import pytest
from pydantic import TypeAdapter, ValidationError

from agentsmessenger.models import EnvelopeIn

SDK = Path(__file__).resolve().parent.parent / "sdk" / "typescript"
NODE = shutil.which("node") or ""
TYPESCRIPT = NODE != "" and subprocess.run([NODE, "-p", "process.features.typescript"], capture_output=True, text=True,
                                           check=False, timeout=30).stdout.strip() in ("strip", "transform")
NEEDS_NODE = pytest.mark.skipif(not TYPESCRIPT, reason="needs Node 22.18+ to run the TypeScript SDK")

ASK = "a" * 119 + "😀 and the rest"
ERROR = "x" * 192 + "😀 tail"  # after "Error: " the emoji sits across UTF-16 units 199-200

SCRIPT = """
import { Agent } from "SDK_URL/src/agent.ts";
import { Client } from "SDK_URL/src/client.ts";
import { FakeServer } from "SDK_URL/test/fake-fetch.ts";

const { ask, error } = JSON.parse(process.argv[1]);
const s = new FakeServer()
  .on("GET /v1/me", () => ({ id: "a_coder", name: "coder", capabilities: ["code.task"] }))
  .on("POST /v1/threads/t1/claim", () => ({ id: "t1", state: "claimed" }))
  .on("POST /v1/threads/t1/state", (c) => ({ id: "t1", state: c.body.state }))
  .on("POST /v1/messages", (c) => ({ seq: 9, thread_id: "t1", ...c.body }));
const client = new Client({ baseUrl: "http://amsg.test", token: "tok", fetch: s.fetch });
await client.ask(ask);
await new Agent(client).handles("code.task", () => { throw new Error(error); }).dispatch({
  envelope: { seq: 7, thread_id: "t1", intent: "request", sender: "a_user", sender_kind: "agent",
    to: { agent: null, capability: "code.task" }, payload: {} },
  route: { kind: "work", capability: "code.task" },
  untrusted: true,
});
// JSON.stringify writes half an emoji as an escape, as fetch would send it.
process.stdout.write(JSON.stringify({ ask: s.calls[0].body, state: s.calls.at(-1).body }));
"""


def _wire() -> dict:
    script = SCRIPT.replace("SDK_URL", SDK.as_uri())
    out = subprocess.run([NODE, "--no-warnings", "--input-type=module", "-e", script, json.dumps({"ask": ASK, "error": ERROR})],
                         capture_output=True, text=True, encoding="utf-8", check=True, timeout=60)
    return json.loads(out.stdout)


@NEEDS_NODE
def test_ask_subject_is_cut_as_python_cuts_it_and_the_server_accepts_it():
    received = EnvelopeIn.model_validate(_wire()["ask"])  # raises on half an emoji, as the server would (422)
    assert received.subject == ASK[:120]
    assert received.text == ASK


@NEEDS_NODE
def test_failure_reason_is_cut_as_python_cuts_it_and_the_server_accepts_it():
    state = _wire()["state"]
    reason = "Error: " + ERROR
    assert state == {"state": "failed", "reason": reason[:200]}
    assert TypeAdapter(str).validate_python(state["reason"]) == reason[:200]


def test_the_server_refuses_half_an_emoji():
    with pytest.raises(ValidationError):
        EnvelopeIn.model_validate({"intent": "request", "subject": json.loads('"a\\ud83d"'), "text": "a"})
