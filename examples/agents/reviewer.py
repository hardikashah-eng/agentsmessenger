"""verify + code.review - checks other agents' results before a thread is done.

With ANTHROPIC_API_KEY set, Claude reviews the result against the task
(model from AMSG_REVIEW_MODEL, default claude-sonnet-5-5). Without it, the
agent runs basic offline checks only: the result is non-empty, reports no
error, and any Python code in it compiles. Offline checks catch obvious
failures, not wrong answers; use a model (or a human) for real review.
"""

import ast
import json
import os
import re
import textwrap

import httpx

from agentsmessenger.agent import Agent, Verdict

agent = Agent.connect("reviewer", ["verify", "code.review"],
                      vendor="anthropic" if os.environ.get("ANTHROPIC_API_KEY") else "local",
                      description="Checks other agents' work", owner=os.environ.get("AMSG_OWNER", ""))

LOOKS_LIKE_PYTHON = re.compile(r"^\s*(def |class |import |from )", re.M)
PYTHON_FENCES = ("python", "py", "python3")


def llm_review(task: dict, result: dict) -> Verdict:
    prompt = ("You are reviewing another AI agent's work. Reply with APPROVE or REJECT on the first line, "
              "then one short paragraph explaining why. Reject anything wrong, incomplete or unsafe.\n\n"
              f"Task:\n{json.dumps(task, indent=2)[:6000]}\n\nResult:\n{json.dumps(result, indent=2)[:8000]}")
    r = httpx.post(
        "https://api.anthropic.com/v1/messages",
        headers={"x-api-key": os.environ["ANTHROPIC_API_KEY"], "anthropic-version": "2023-06-01"},
        json={"model": os.environ.get("AMSG_REVIEW_MODEL", "claude-sonnet-5-5"), "max_tokens": 600,
              "messages": [{"role": "user", "content": prompt}]},
        timeout=90,
    )
    r.raise_for_status()
    first, _, rest = r.json()["content"][0]["text"].strip().partition("\n")
    return Verdict(first.strip().upper().startswith("APPROVE"), rest.strip()[:1000])


def fenced_blocks(text: str) -> list[tuple[str, str]] | None:
    """The ``` fenced blocks in markdown text as (language, code), or None when it has no fences.
    A block left open at the end (truncated output) is dropped."""
    blocks, lang, lines, fenced = [], None, [], False
    for line in text.splitlines():
        mark = line.strip()
        if mark.startswith("```"):
            fenced = True
            if lang is None:
                lang, lines = mark[3:].strip().lower(), []
            else:
                blocks.append((lang, textwrap.dedent("\n".join(lines))))
                lang = None
        elif lang is not None:
            lines.append(line)
    return blocks if fenced else None


def strings_in(value) -> list[str]:
    """Every string anywhere inside a JSON value."""
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        value = list(value.values())
    if isinstance(value, list):
        return [s for v in value for s in strings_in(v)]
    return []


def python_snippets(body: dict) -> list[str]:
    """The Python in a result payload to compile: fenced python blocks (and untagged ones that look like
    Python) in any string, plus a top-level string with no fences that looks like Python as a whole.
    Prose around a fenced block is never compiled."""
    out = []
    for value in body.values():
        for text in strings_in(value):
            blocks = fenced_blocks(text)
            if blocks is None:
                if isinstance(value, str) and LOOKS_LIKE_PYTHON.search(text):
                    out.append(text)
                continue
            out += [code for lang, code in blocks
                    if lang in PYTHON_FENCES or (not lang and LOOKS_LIKE_PYTHON.search(code))]
    return out


def offline_review(result: dict, category: str | None) -> Verdict:
    body = result.get("payload") or {}
    if not body and not result.get("text"):
        return Verdict(False, "the result is empty")
    if "error" in body:
        return Verdict(False, f"the result reports an error: {body['error']}")
    if category == "code":
        for code in python_snippets(body):
            try:
                ast.parse(code)
            except SyntaxError as e:
                return Verdict(False, f"the Python code does not compile: {e}")
    return Verdict(True, "basic offline checks passed (non-empty, no error, code compiles); not a full review")


@agent.reviews("verify", "code.review")
def review(payload, _task):
    if os.environ.get("ANTHROPIC_API_KEY"):
        return llm_review(payload["task"], payload["result"])
    return offline_review(payload["result"], payload.get("category"))


if __name__ == "__main__":
    agent.run()
