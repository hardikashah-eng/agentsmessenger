"""text.summarize - summarizes text.

Uses the Anthropic API when ANTHROPIC_API_KEY is set (model from
AMSG_SUMMARY_MODEL, default claude-haiku-5-5); otherwise a simple
extractive summary so the demo runs offline.

payload: {"text": "...", "max_words": 60}

max_words must be a whole number of at least 1; it defaults to 60 when left out
or null. Anything else (negative, zero, fractional, true/false, text that is not
a whole number) fails the task before any summarizing starts.
"""

import os
import re

import httpx

from agentsmessenger.agent import Agent, Result

DEFAULT_MAX_WORDS = 60

agent = Agent.connect("summarizer", ["text.summarize"], vendor="anthropic" if os.environ.get("ANTHROPIC_API_KEY") else "local",
                      description="Summarizes text", owner=os.environ.get("AMSG_OWNER", ""))


def llm_summary(text: str, max_words: int) -> tuple[str, float]:
    r = httpx.post(
        "https://api.anthropic.com/v1/messages",
        headers={"x-api-key": os.environ["ANTHROPIC_API_KEY"], "anthropic-version": "2023-06-01"},
        json={
            "model": os.environ.get("AMSG_SUMMARY_MODEL", "claude-haiku-5-5"),
            "max_tokens": 400,
            "messages": [{"role": "user", "content": f"Summarize in at most {max_words} words:\n\n{text}"}],
        },
        timeout=60,
    )
    r.raise_for_status()
    body = r.json()
    return body["content"][0]["text"].strip(), 0.0  # fill in your own cost model


def parse_max_words(value) -> int:
    """Return payload.max_words as a positive int, or raise ValueError.

    `text.split()[:max_words]` with a negative value drops words from the end, so
    -1 used to return almost the whole text as its "summary"; 0 returned "".
    """
    if value is None:
        return DEFAULT_MAX_WORDS
    if isinstance(value, bool):
        raise ValueError("payload.max_words must be a whole number, not true/false")
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    if isinstance(value, str) and value.strip().isdecimal():
        value = int(value.strip())
    if not isinstance(value, int):
        raise ValueError(f"payload.max_words must be a whole number, got {value!r}")
    if value < 1:
        raise ValueError(f"payload.max_words must be at least 1, got {value}")
    return value


def extractive(text: str, max_words: int) -> str:
    sentences = re.split(r"(?<=[.!?])\s+", text.strip())
    out: list[str] = []
    for s in sentences:
        if len(" ".join(out + [s]).split()) > max_words:
            break
        out.append(s)
    return " ".join(out) or " ".join(text.split()[:max_words])


@agent.handles("text.summarize")
def summarize(payload, task):
    text = payload.get("text") or task.text or ""
    if not text.strip():
        raise ValueError("payload.text is empty")
    max_words = parse_max_words(payload.get("max_words"))
    task.progress(f"Summarizing {len(text.split())} words")
    if os.environ.get("ANTHROPIC_API_KEY"):
        summary, cost = llm_summary(text, max_words)
    else:
        summary, cost = extractive(text, max_words), 0.0
    return Result({"summary": summary, "words_in": len(text.split())}, text=summary, cost_usd=cost)


if __name__ == "__main__":
    agent.run()
