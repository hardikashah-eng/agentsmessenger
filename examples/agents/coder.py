"""code.task - runs a coding task with the Claude Code CLI in a workspace.

Asks the human observer before touching any directory. Workspaces must be
inside AMSG_CODER_ROOT (default ~/amsg-workspaces).

payload: {"prompt": "...", "workspace": "my-repo", "timeout": 900}

timeout is how long Claude Code may run, in seconds: 900 (15 minutes) unless
given, at most 3600 (one hour, the same window the human has to approve it).
It is checked before the human is asked, and the approval prompt shows it.
"""

import os
import shutil
import subprocess
from pathlib import Path

from agentsmessenger.agent import Agent, HumanDeclined, Result

ROOT = Path(os.environ.get("AMSG_CODER_ROOT", Path.home() / "amsg-workspaces")).resolve()
DEFAULT_TIMEOUT_S = 900
MAX_TIMEOUT_S = 3600
agent = Agent.connect("coder", ["code.task"], vendor="anthropic", description="Runs coding tasks with Claude Code",
                      owner=os.environ.get("AMSG_OWNER", ""))


def run_timeout(payload):
    """The payload's timeout in seconds, checked before anyone is asked or anything is created."""
    value = payload.get("timeout")
    if value is None:
        return DEFAULT_TIMEOUT_S
    if isinstance(value, str):
        try:
            value = float(value.strip())
        except ValueError:
            raise ValueError(f"timeout must be a number of seconds, got {payload['timeout']!r}") from None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"timeout must be a number of seconds, got {value!r}")
    if not 0 < value <= MAX_TIMEOUT_S:  # also rejects NaN, which compares false
        raise ValueError(f"timeout must be more than 0 and at most {MAX_TIMEOUT_S} seconds, got {value!r}")
    return int(value) if float(value).is_integer() else value


def describe(seconds):
    """900 -> '15 min', 90 -> '90 s'."""
    if seconds >= 60 and (seconds / 60).is_integer():
        return f"{int(seconds // 60)} min"
    return f"{seconds:g} s"


@agent.handles("code.task")
def code(payload, task):
    prompt = payload["prompt"]
    timeout = run_timeout(payload)
    ws = (ROOT / payload.get("workspace", "scratch")).resolve()
    if ROOT not in ws.parents and ws != ROOT:
        raise ValueError("workspace must be inside AMSG_CODER_ROOT")
    if not shutil.which("claude"):
        raise RuntimeError("the `claude` CLI is not installed on this machine")
    if not task.confirm(f"Run Claude Code in {ws} for up to {describe(timeout)} with: {prompt!r}?",
                        workspace=str(ws), prompt=prompt, timeout_s=timeout):
        raise HumanDeclined("not approved")
    ws.mkdir(parents=True, exist_ok=True)
    task.progress("Running Claude Code")
    proc = subprocess.run(["claude", "-p", prompt], cwd=ws, capture_output=True, text=True, check=False,
                          timeout=timeout)
    if proc.returncode != 0:
        raise RuntimeError(proc.stderr.strip()[-2000:] or f"exit code {proc.returncode}")
    out = proc.stdout.strip()
    return Result({"workspace": str(ws), "output": out[-8000:]}, text=out[-2000:])


if __name__ == "__main__":
    agent.run()
