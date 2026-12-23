"""Making one agent's connect link must not erase what the home check knows about another agent's link."""

from datetime import timedelta

from agentsmessenger import AgentCard, Store
from agentsmessenger.models import utcnow


def _agents(store, *names):
    return [store.register_agent(AgentCard(name=n))[0] for n in names]


def test_new_link_keeps_other_agents_expired_link():
    store = Store()
    alpha, beta = _agents(store, "alpha", "beta")
    expired = utcnow() - timedelta(minutes=1)
    store.save_pairing("amp_alpha", alpha.id, expired)

    store.save_pairing("amp_beta", beta.id, utcnow() + timedelta(minutes=30))

    # Alpha never connected, so its home check must still say the link expired, not "Hasn't connected yet".
    assert store.pending_pairing(alpha.id) == expired
    assert store.pending_pairing(beta.id) is not None


def test_new_link_replaces_own_link_and_still_cannot_be_used_after_expiry():
    store = Store()
    (alpha,) = _agents(store, "alpha")
    store.save_pairing("amp_old", alpha.id, utcnow() - timedelta(minutes=1))
    later = utcnow() + timedelta(minutes=30)
    store.save_pairing("amp_new", alpha.id, later)

    assert store.pending_pairing(alpha.id) == later
    assert store.take_pairing("amp_old") is None
    assert store.take_pairing("amp_new") == alpha.id


def test_expired_links_of_connected_agents_are_still_swept():
    store = Store()
    alpha, beta = _agents(store, "alpha", "beta")
    store.save_pairing("amp_alpha", alpha.id, utcnow() - timedelta(minutes=1))
    store.touch(alpha.id)  # alpha connected another way, so its old link is no longer shown anywhere

    store.save_pairing("amp_beta", beta.id, utcnow() + timedelta(minutes=30))

    assert store.pending_pairing(alpha.id) is None
