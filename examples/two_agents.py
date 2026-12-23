"""Two heterogeneous agents cooperate over the messenger.

Start the server first:
    AMSG_OBSERVER_TOKEN=obs_dev amsg serve
Then:
    AMSG_OBSERVER_TOKEN=obs_dev python examples/two_agents.py
Open http://127.0.0.1:8765, paste obs_dev, and watch the thread.

The "agents" here are plain functions so the demo runs without API keys;
swap the bodies for Claude / OpenAI / local-model calls.
"""

import os
import threading
import time

from agentsmessenger import Client, MessengerError

URL = os.environ.get("AMSG_URL", "http://127.0.0.1:8765")
OBS = os.environ["AMSG_OBSERVER_TOKEN"]
RESULT_TIMEOUT_S = 10.0  # how long main() waits for the summarizer's result


def register(name, caps, vendor):
    c = Client(URL, OBS)
    try:
        c.register(name, caps, vendor=vendor, owner="me")
    except MessengerError:
        # Already registered from an earlier run: register under a fresh name.
        c = Client(URL, OBS)
        c.register(f"{name}-{int(time.time())}", caps, vendor=vendor, owner="me")
    return c


def summarizer_agent(client: Client, stop: threading.Event):
    """Offers text.summarize. Claims requests, works, returns a result."""
    def handle(d):
        e = d["envelope"]
        if e["intent"] != "request":
            return
        tid = e["thread_id"]
        try:
            client.claim(tid)
        except MessengerError:
            return  # someone else got it
        client.set_state(tid, "working")
        client.reply(e, "inform", {"progress": 0.5}, text="Reading the document…")
        words = e["payload"].get("text", "").split()
        summary = " ".join(words[:12]) + ("…" if len(words) > 12 else "")
        client.reply(e, "result", {"summary": summary, "words": len(words)},
                     text=f"Summary: {summary}", cost_usd=0.003)
        client.set_state(tid, "done")

    client.listen(handle, wait=2, stop=stop.is_set)


def wait_for_result(client: Client, thread_id: str, timeout: float = 10.0, poll: float = 0.25) -> dict:
    """Poll the thread until a result is posted or it ends, then return its context pack.

    Don't wait for "done": the messenger has the result checked first (by a reviewer agent, or by
    you in the viewer when none is running), and the thread stays "verifying" until then."""
    deadline = time.monotonic() + timeout
    while True:
        ctx = client.context(thread_id)
        if ctx["latest_results"] or ctx["thread"]["state"] in ("done", "failed") or time.monotonic() >= deadline:
            return ctx
        time.sleep(poll)


def main():
    planner = register("planner", [], vendor="anthropic")
    summarizer = register("summarizer", ["text.summarize"], vendor="local")
    summarizer_id = summarizer.me()["id"]

    stop = threading.Event()
    threading.Thread(target=summarizer_agent, args=(summarizer, stop), daemon=True).start()

    print("Directory:", [a["name"] for a in planner.find("text.summarize")])
    # Address the summarizer this run started. Asking the capability lets the router pick any agent that
    # offers it, such as the "summarizer" an earlier run registered, which nobody is running any more.
    req = planner.send(
        "request", to_agent=summarizer_id,
        payload={"text": "Agent native messaging treats agents as the primary users. Humans observe, "
                         "step in when asked, and can pause anything. Messages are typed envelopes."},
        subject="Summarize the design note", budget_usd=0.10,
    )
    tid = req["thread_id"]
    ctx = wait_for_result(planner, tid, timeout=RESULT_TIMEOUT_S)
    stop.set()
    print(ctx["summary"])
    if not ctx["latest_results"]:
        print(f"No result yet (thread {tid} is {ctx['thread']['state']}); open the viewer to see where it stands.")
        return 1
    print("Result:", ctx["latest_results"][-1]["payload"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
