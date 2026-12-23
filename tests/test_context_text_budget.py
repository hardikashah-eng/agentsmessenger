"""Context packs fit max_tokens when the bulk of a message is prose, not payload.

Results and requests are often written as text with a small payload (the MCP post and request
tools make payload optional). fit_to_budget used to clip only large payloads, so the latest
results and open requests it always keeps stayed at full length and the pack ran far past
max_tokens."""

from agentsmessenger import Bus, Store
from agentsmessenger.bus import fit_to_budget
from agentsmessenger.models import AgentCard, EnvelopeIn

KEPT_CHARS = 200  # prose kept from a clipped message, before "..."


def _pair():
    bus = Bus(Store())
    alpha, _ = bus.register(AgentCard(name="alpha"))
    beta, _ = bus.register(AgentCard(name="beta"))
    return bus, alpha, beta


def test_long_text_results_are_clipped_to_fit():
    bus, alpha, beta = _pair()
    req = bus.send(alpha, EnvelopeIn(intent="request", to={"agent": "beta"}, text="please write it up", payload={"q": "x"}))
    for i in range(3):
        bus.send(beta, EnvelopeIn(intent="result", thread_id=req.thread_id, in_reply_to=req.seq,
                                  text="finding " * 2000, payload={"i": i}))

    pack = bus.context_pack(alpha, req.thread_id, recent=10, max_tokens=2000)

    assert pack.tokens_estimate <= 2000 and pack.truncated
    assert [e.payload for e in pack.latest_results] == [{"i": 0}, {"i": 1}, {"i": 2}]  # small payloads stay whole
    assert all(len(e.text or "") <= KEPT_CHARS + 3 and e.text.endswith("...") for e in pack.latest_results)
    assert pack.omitted.get("clipped_payloads", 0) >= 3


def test_long_text_open_request_is_kept_but_clipped():
    bus, alpha, _ = _pair()
    req = bus.send(alpha, EnvelopeIn(intent="request", to={"agent": "beta"}, text="background " * 1500))

    pack = bus.context_pack(alpha, req.thread_id, recent=5, max_tokens=1500)

    assert pack.tokens_estimate <= 1500
    assert [e.seq for e in pack.open_requests] == [req.seq]
    assert pack.open_requests[0].text.startswith("background background")
    assert len(pack.open_requests[0].text) == KEPT_CHARS + 3


def test_clipping_never_lengthens_short_text():
    bus, alpha, _ = _pair()
    text = "y" * (KEPT_CHARS + 2)  # cutting it to 200 chars plus "..." would make it longer
    req = bus.send(alpha, EnvelopeIn(intent="request", to={"agent": "beta"}, text=text))
    pack = bus.context_pack(alpha, req.thread_id, recent=5)

    fitted = fit_to_budget(pack, 1)  # nothing fits; every step runs

    assert fitted.open_requests[0].text == text
    assert fitted.open_requests[0].payload == {}
