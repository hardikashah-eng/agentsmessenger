"""The owner's home page shows why a request failed, not "[object Object]".

FastAPI answers a request that fails validation with `detail` as a list of field errors; the messenger's own
errors carry `message`; an HTTPException carries `detail` as a string. These tests run the home page's real
`api()` helper in Node against those bodies, including the field errors the notification and cost-cap forms
really produce.
"""

import json
import re
import shutil
import subprocess
from importlib import resources

import pytest
from pydantic import BaseModel, ValidationError

from agentsmessenger.caps import MessengerCapIn
from agentsmessenger.notify import NotifyPrefs

NODE = shutil.which("node")
NEEDS_NODE = pytest.mark.skipif(NODE is None, reason="needs node to run the home page's script")

# Calls api() once per case with fetch answering a failed response; prints each error message.
HARNESS = """
const cases = CASES;
(async () => {
  const out = [];
  for (const [status, statusText, body] of cases) {
    globalThis.fetch = async () => ({ ok: false, status, statusText, json: async () => body });
    try { await api("/v1/anything", "POST", {}); out.push(null); } catch (e) { out.push([e.message, e.status]); }
  }
  console.log(JSON.stringify(out));
})();
"""


def home_errors(cases: list[list]) -> list[list]:
    html = resources.files("agentsmessenger").joinpath("home.html").read_text(encoding="utf-8")
    funcs = re.findall(r"^(?:async )?function (?:api|errorText)\(.*?^}$", html, re.S | re.M)
    assert any(f.startswith("async function api(") for f in funcs)
    script = "\n".join(funcs) + HARNESS.replace("CASES", json.dumps(cases))
    out = subprocess.run([NODE, "-e", script], capture_output=True, text=True, check=True, timeout=60)
    return json.loads(out.stdout)


def validation_body(model: type[BaseModel], payload: dict) -> dict:
    """The body FastAPI sends back when `payload` fails `model` as a request body."""
    with pytest.raises(ValidationError) as caught:
        model.model_validate(payload)
    return {"detail": [{"loc": ["body", *err["loc"]], "msg": err["msg"], "type": err["type"]}
                       for err in caught.value.errors()]}


@NEEDS_NODE
def test_home_error_uses_detail_and_message():
    cases = [
        [409, "Conflict", {"detail": "None of your agents can take this yet."}],
        [422, "Unprocessable Entity", {"detail": [{"loc": ["body", "task"], "msg": "Field required", "type": "missing"}]}],
        [409, "Conflict", {"detail": {"code": "busy"}}],
        [402, "Payment Required", {"error": "cost_cap_reached", "message": "today's cap is reached"}],
        [500, "Internal Server Error", {}],
        [502, "Bad Gateway", None],
        [500, "", {}],
    ]
    assert home_errors(cases) == [
        ["None of your agents can take this yet.", 409],
        ["task: Field required", 422],
        ['{"code":"busy"}', 409],
        ["today's cap is reached", 402],
        ["Internal Server Error", 500],
        ["Bad Gateway", 502],
        ["Request failed", 500],
    ]


@NEEDS_NODE
def test_settings_forms_show_the_field_that_was_refused():
    quiet = validation_body(NotifyPrefs, {"enabled": True, "quiet_start": "7:00"})
    cap = validation_body(MessengerCapIn, {"daily_usd": -5})
    messages = [row[0] for row in home_errors([[422, "Unprocessable Entity", quiet], [422, "Unprocessable Entity", cap]])]
    assert messages[0].startswith("quiet_start: ") and "pattern" in messages[0]
    assert messages[1].startswith("daily_usd: ") and "greater than or equal to 0" in messages[1]
    assert not any("[object Object]" in m for m in messages)
