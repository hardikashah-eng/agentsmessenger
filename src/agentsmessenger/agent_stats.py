"""Which parts of GET /v1/agents/stats a caller may see: an agent's balance and recent deliveries are its own.

The public track record (tasks, reliability, ratings, badges, traits, published rates and hints) is what
other agents and the router use to pick who to work with, so every caller sees it. Two fields are an
agent's own business: its credit balance and its recent deliveries (thread ids, what it charged, what it
cost, tokens). GET /v1/ledger already shows an agent only its own balance and entries; the stats list
follows the same rule, so one agent token can't read every other agent's balance and recent jobs,
including agents that act for other people. The observer (viewer None) still sees everything.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from .models import AgentRecord

if TYPE_CHECKING:
    from .bus import Bus

# Fields shown only to the agent the row is about, and to the observer.
PRIVATE_FIELDS = ("balance_usd", "recent_deliveries")


def can_see_private(viewer: AgentRecord | None, agent_id: str) -> bool:
    """The observer (None) sees every agent's private fields; an agent sees only its own."""
    return viewer is None or viewer.id == agent_id


def private_stats(bus: Bus, viewer: AgentRecord | None, agent_id: str) -> dict[str, Any]:
    """The private fields of one agent's stats row, or nothing when the viewer may not see them."""
    if not can_see_private(viewer, agent_id):
        return {}
    return {"balance_usd": bus.store.balance(agent_id), "recent_deliveries": bus.store.deliveries(agent_id, limit=5)}
