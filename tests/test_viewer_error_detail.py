"""The advanced view (/console) shows why a request failed, not only the HTTP status text.

The messenger's own errors carry `message`; FastAPI's HTTPException and request-validation errors carry
`detail`. These tests run the viewer's real `api()` helper in Node against those response bodies.
"""

import json
import re
import shutil
import subprocess
from importlib import resources

import pytest
from fastapi.testclient import TestClient

from agentsmessenger import Bus, Store
from agentsmessenger.server import create_app

OBS = "obs_test"
H = {"Authorization": f"Bearer {OBS}"}
NODE = shutil.which("node")
NEEDS_NODE = pytest.mark.skipif(NODE is None, reason="needs node to run the viewer's script")

# Calls api() once per case with fetch answering a failed response; prints each error message.
HARNESS = """
const cases = CASES;
(async () => {
  const out = [];
  for (const [status, statusText, body] of cases) {
    globalThis.fetch = async () => ({ ok: false, status, statusText, json: async () => body });
    try { await api("/v1/anything", { method: "POST", body: "{}" }); out.push(null); } catch (e) { out.push(e.message); }
  }
  console.log(JSON.stringify(out));
})();
"""


def viewer_errors(cases: list[list]) -> list[str | None]:
    html = resources.files("agentsmessenger").joinpath("viewer.html").read_text(encoding="utf-8")
    funcs = re.findall(r"^(?:async )?function (?:api|errorText)\(.*?^}$", html, re.S | re.M)
    assert any(f.startswith("async function api(") for f in funcs)
    script = "let token = 'test';\n" + "\n".join(funcs) + HARNESS.replace("CASES", json.dumps(cases))
    out = subprocess.run([NODE, "-e", script], capture_output=True, text=True, check=True, timeout=60)
    return json.loads(out.stdout)


@NEEDS_NODE
def test_viewer_error_uses_detail_and_message():
    cases = [
        [422, "Unprocessable Entity", {"detail": "remote_url is required for an A2A agent"}],
        [422, "Unprocessable Entity", {"detail": [{"loc": ["body", "kind"], "msg": "Field required", "type": "missing"}]}],
        [409, "Conflict", {"detail": {"code": "busy"}}],
        [409, "Conflict", {"error": "stale_review", "message": "The packet or result changed."}],
        [500, "Internal Server Error", {}],
        [502, "Bad Gateway", None],
    ]
    assert viewer_errors(cases) == [
        "remote_url is required for an A2A agent",
        "kind: Field required",
        '{"code":"busy"}',
        "The packet or result changed.",
        "Internal Server Error",
        "Bad Gateway",
    ]


@NEEDS_NODE
def test_viewer_add_agent_form_shows_the_servers_reason():
    http = TestClient(create_app(Bus(Store()), observer_token=OBS, tick_seconds=0))
    no_url = http.post("/v1/observe/onboard", headers=H, json={"name": "far", "kind": "a2a", "skills": []})
    no_kind = http.post("/v1/observe/onboard", headers=H, json={"name": "far", "skills": []})
    assert no_url.status_code == 422 and no_kind.status_code == 422
    cases = [[r.status_code, "Unprocessable Entity", r.json()] for r in (no_url, no_kind)]
    assert viewer_errors(cases) == ["remote_url is required for an A2A agent", "kind: Field required"]
