"""The TypeScript SDK (sdk/typescript) signs envelopes the server accepts.

Node signs fixture envelopes with the SDK; Python reads what Node would send,
as the server does, and checks the canonical bytes and the signature. Python's
signatures are checked in Node too. Skipped where Node can't run TypeScript
(it needs Node 22.18 or later); the "TypeScript SDK" workflow always runs it.
"""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from agentsmessenger.models import EnvelopeIn
from agentsmessenger.signing import canonical_bytes, generate_keypair, sign, verify

SDK = Path(__file__).resolve().parent.parent / "sdk" / "typescript"
NODE = shutil.which("node")

CASES = [
    {"intent": "request", "to": {"agent": None, "capability": "code.task"}, "subject": "Add",
     "payload": {"task": "add(a, b)", "n": 3, "x": 1.5, "tiny": 1.5e-7, "big": 1e21, "nested": {"cost_usd": 2}}},
    {"intent": "result", "thread_id": "t_1", "in_reply_to": 7, "cost_usd": 0.02, "tokens_used": 1200,
     "payload": {"é": "ünïcode ✓", "aé": [1, None, True, "line\nbreak\t\u0001"], "😀": 1, "\uff5e": 2},
     "text": 'Done "quoted" \\ back'},
    {"intent": "request", "text": "hi", "subject": "hi", "budget_usd": 5, "prefer": "quality",
     "memory_refs": ["m_1"], "idempotency_key": "k", "bidding": "instant"},
    {"intent": "inform", "thread_id": "t_2", "payload": {"cost_usd": 0.1, "ratio": 1e-5, "huge": 1.25e17}, "cost_usd": 1e-5,
     "tokens_used": 0, "artifacts": ["file://a.txt"], "unknown_field": "ignored"},
]


def _node_runs_typescript() -> bool:
    if NODE is None:
        return False
    out = subprocess.run([NODE, "-p", "process.features.typescript"], capture_output=True, text=True, check=False, timeout=30)
    return out.returncode == 0 and out.stdout.strip() in ("strip", "transform")


NEEDS_NODE = pytest.mark.skipif(not _node_runs_typescript(), reason="needs Node 22.18+ to run the TypeScript SDK")


@NEEDS_NODE
def test_typescript_signatures_verify_in_python_and_back():
    private_key, public_key = generate_keypair()
    # A float with a whole value (1.25e17) reads back in JavaScript as a plain number, so Python-signed
    # envelopes holding one can't be checked there; the last case has one, so it's only signed in Node.
    py_signed = [{"body": c, "signature": sign(c, private_key), "publicKey": public_key} for c in CASES[:-1]]
    stdin = json.dumps({"privateKey": private_key, "cases": CASES, "verify": py_signed})
    out = subprocess.run([NODE, "--no-warnings", str(SDK / "test" / "cross-sign.ts")], input=stdin, capture_output=True,
                         text=True, encoding="utf-8", check=True, timeout=60)
    result = json.loads(out.stdout)

    assert result["publicKey"] == public_key
    assert result["verified"] == [True] * len(py_signed)
    for case, signed in zip(CASES, result["signed"]):
        received = EnvelopeIn.model_validate(json.loads(signed["wire"]))  # what the server parses
        assert signed["canonical"].encode() == canonical_bytes(received), case
        assert verify(received, signed["signature"], public_key), case


@NEEDS_NODE
def test_a_changed_envelope_no_longer_verifies():
    private_key, public_key = generate_keypair()
    stdin = json.dumps({"privateKey": private_key, "cases": CASES[:1], "verify": []})
    out = subprocess.run([NODE, "--no-warnings", str(SDK / "test" / "cross-sign.ts")], input=stdin, capture_output=True,
                         text=True, encoding="utf-8", check=True, timeout=60)
    signed = json.loads(out.stdout)["signed"][0]
    tampered = json.loads(signed["wire"])
    tampered["payload"]["n"] = 4
    assert not verify(EnvelopeIn.model_validate(tampered), signed["signature"], public_key)
