"""Owner rules: plain-English rules checked on every envelope an agent sends (MSG-23).

The owner hands work to many agents and can't read every message they write. Some things must never
go out, whoever writes them: a price the owner hasn't agreed, a customer's phone number, an API key.
Owner rules let the owner say so once, in a sentence, and the messenger refuses any agent envelope
that breaks one, before it is stored or delivered.

- **Writing a rule.** One sentence that starts with "Never", "Don't" or "Do not", a verb (send,
  share, mention, say, include, promise, ...), and what must not go out: one of the topics below, or
  words in quotes. Examples: ``Never send price commitments``, ``Don't share contact details``,
  ``For sales-bot, never mention "refund"``. A sentence the messenger can't read is refused with
  the list of topics, so a rule never silently matches nothing.
- **What is checked.** Every envelope an agent sends: its subject, text, payload and artifact links.
  Messages from the owner aren't checked, and neither are questions to the owner (``ask_human``):
  asking first is what the owner wants an agent to do.
- **What happens.** The envelope is refused with ``owner_rule`` (403) and the rule's words, so the
  agent can rephrase or ask the owner. Nothing is stored in the thread.
- **Versioned and logged.** Every change bumps the rule set's version and is kept in a change log;
  every refusal is logged with the version, the rule and a masked excerpt of what matched.

Detection is deterministic (regular expressions, no model calls): cheap, explainable and the same
every time, at the price of missing what a sentence implies without saying it.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Callable

from fastapi import Depends, FastAPI
from pydantic import BaseModel, Field

from .guards import GuardError
from .models import AgentRecord, EnvelopeIn, Intent, utcnow

if TYPE_CHECKING:
    from .bus import Bus
    from .store import Store

SETTING = "owner_rules"             # {"version": n, "next_id": k, "rules": [...]}
CHANGES = "owner_rules_changes"     # the last MAX_CHANGES changes to the rule set
BLOCKS = "owner_rules_blocks"       # the last MAX_BLOCKS refused envelopes
MAX_RULES = 50
MAX_CHANGES = 50
MAX_BLOCKS = 100
MAX_SCAN = 100_000                  # characters of one envelope that are checked
MAX_PHRASES = 10

# ------------------------------------------------------------------ detectors

_AMOUNT = re.compile(
    r"(?:[$\u20ac\u00a3\u00a5\u20b9]\s?\d+(?:,\d{3})*(?:\.\d+)?(?:\s?[kKmM]\b)?"
    r"|\b\d+(?:,\d{3})*(?:\.\d+)?\s?(?:usd|eur|gbp|inr|dollars?|euros?|pounds?|rupees?)\b)",
    re.IGNORECASE,
)
_COMMIT = re.compile(
    r"\b(?:guarantee[ds]?|promise[ds]?|commit(?:ted|ment)?|agreed?\s+to|lock(?:ed)?\s+(?:it|this|that)\s+in"
    r"|(?:we|i)\s*(?:can|will|'ll)\s+(?:do|offer|charge|give|match|sell)|(?:final|fixed|firm|best|special)\s+price"
    r"|quoted?|quotes|discount(?:ed)?|deal|price\s+(?:is|will\s+be)|costs?\s+(?:you\s+)?only)\b",
    re.IGNORECASE,
)
_EMAIL = re.compile(r"\b[\w.+-]{1,64}@[\w-]{1,63}(?:\.[\w-]{1,63})+\b")
_PHONE = re.compile(r"(?<![\w.])(?:\+\d{1,3}[\s.-]?)?(?:\(\d{2,4}\)[\s.-]?)?\d{2,4}[\s.-]\d{3,4}(?:[\s.-]\d{2,4})?(?![\w.])")
_CARD = re.compile(r"(?<!\d)\d(?:[ -]?\d){12,18}(?!\d)")
_IBAN = re.compile(r"\b[A-Z]{2}\d{2}(?:\s?[A-Z0-9]{4}){3,7}(?:\s?[A-Z0-9]{1,3})?\b")
_BANK = re.compile(
    r"\b(?:(?:routing|account|acct)\s*(?:number|no\.?|#)\s*[:#]?\s*\d[\d -]{4,}\d"
    r"|sort\s+code\s*[:#]?\s*\d{2}-?\d{2}-?\d{2}|(?:swift|bic)(?:\s+code)?\s*[:#]?\s*[A-Z]{6}[A-Z0-9]{2}(?:[A-Z0-9]{3})?)\b",
    re.IGNORECASE,
)
_SECRET = re.compile(
    r"(?:\bsk-[A-Za-z0-9_-]{16,}|\bAKIA[0-9A-Z]{16}\b|\bgh[pousr]_[A-Za-z0-9]{20,}|\bxox[abprs]-[A-Za-z0-9-]{10,}"
    r"|-----BEGIN [A-Z ]*PRIVATE KEY-----|\bam_[A-Za-z0-9_-]{20,}"
    r"|\b(?:password|passwd|api[_ -]?key|secret|access[_ -]?token)\b\s*[:=]\s*\S{6,})",
    re.IGNORECASE,
)
_LINK = re.compile(r"\bhttps?://[^\s\"'<>]+", re.IGNORECASE)


def _luhn(digits: str) -> bool:
    total = 0
    for i, ch in enumerate(reversed(digits)):
        d = int(ch)
        if i % 2:
            d = d * 2 - 9 if d > 4 else d * 2
        total += d
    return total % 10 == 0


def _price_commitment(text: str) -> str | None:
    amount = _AMOUNT.search(text)
    return amount.group(0) if amount and _COMMIT.search(text) else None


def _first(pattern: re.Pattern[str]) -> Callable[[str], str | None]:
    def find(text: str) -> str | None:
        m = pattern.search(text)
        return m.group(0) if m else None
    return find


def _contact(text: str) -> str | None:
    m = _EMAIL.search(text)
    if m:
        return m.group(0)
    for p in _PHONE.finditer(text):
        if sum(ch.isdigit() for ch in p.group(0)) >= 9:
            return p.group(0)
    return None


def _payment(text: str) -> str | None:
    for m in _CARD.finditer(text):
        digits = re.sub(r"\D", "", m.group(0))
        if _luhn(digits):
            return m.group(0)
    m = _IBAN.search(text) or _BANK.search(text)
    return m.group(0) if m else None


@dataclass(frozen=True)
class Topic:
    name: str
    description: str
    aliases: tuple[str, ...]
    find: Callable[[str], str | None]
    sensitive: bool = False  # mask what matched in logs and refusals


TOPICS: tuple[Topic, ...] = (
    Topic("price commitments", "a money amount together with a promise, quote, discount or deal",
          ("price commitments", "price commitment", "pricing commitments", "price promises", "price quotes", "quotes",
           "binding prices", "commitments on price"), _price_commitment),
    Topic("prices", "any money amount, such as $500 or 200 EUR",
          ("prices", "price", "money amounts", "amounts", "pricing", "costs", "numbers in dollars"), _first(_AMOUNT)),
    Topic("contact details", "an email address or a phone number",
          ("contact details", "contact info", "contact information", "personal data", "personal details", "email addresses",
           "phone numbers", "emails", "pii"), _contact, sensitive=True),
    Topic("payment details", "a card number, an IBAN, or a bank account or routing number",
          ("payment details", "payment info", "card numbers", "credit card numbers", "bank details", "bank account numbers",
           "account numbers"), _payment, sensitive=True),
    Topic("secrets", "an API key, access token, private key or password",
          ("secrets", "credentials", "api keys", "passwords", "tokens", "keys", "private keys"), _first(_SECRET), sensitive=True),
    Topic("links", "a web link (http or https)", ("links", "urls", "web links", "website links"), _first(_LINK)),
)
_BY_ALIAS = sorted(((alias, t) for t in TOPICS for alias in t.aliases), key=lambda p: -len(p[0]))

_RULE = re.compile(
    r"^\s*(?:for\s+(?:all\s+agents|every\s+agent|everyone|everybody)\s*[,:]?\s+|for\s+@?(?P<agent>[\w.-]+)\s*[,:]?\s+)?"
    r"(?:never|don'?t|don\u2019t|do\s+not|must\s+not|no\s+agent\s+may)\s+(?:ever\s+)?"
    r"(?P<verb>send|share|mention|say|write|include|give|make|promise|post|offer|reveal|quote|leak|paste|disclose|use)\s+"
    r"(?:out\s+)?(?P<what>.+?)\s*[.!]?\s*$",
    re.IGNORECASE | re.DOTALL,
)
_QUOTED = re.compile(r"\"([^\"]+)\"|\u201c([^\u201d]+)\u201d|(?<!\w)'([^']+)'(?!\w)")


def mask(text: str) -> str:
    """Show enough of a sensitive match to recognise it, not enough to use it."""
    return text[:4] + "\u2026" if len(text) > 4 else "\u2026"


class RuleError(GuardError):
    def __init__(self, message: str) -> None:
        super().__init__("bad_rule", message, 422)


def parse_rule(text: str) -> dict[str, Any]:
    """Read one plain-English rule into what it checks. Raises RuleError when it can't be read."""
    clean = " ".join(text.split())
    m = _RULE.match(clean)
    if not m:
        raise RuleError('Start the rule with "Never", "Don\'t" or "Do not", then a verb and what must not go out, '
                        'e.g. "Never send price commitments" or "Never mention \\"refund\\"".')
    what = m.group("what")
    phrases = [next(g for g in q.groups() if g).strip() for q in _QUOTED.finditer(what)]
    phrases = [p for p in phrases if p]
    if phrases:
        if len(phrases) > MAX_PHRASES:
            raise RuleError(f"a rule can name at most {MAX_PHRASES} quoted phrases")
        return {"agent": m.group("agent"), "kind": "phrase", "topic": None, "phrases": [p.lower() for p in phrases]}
    lowered = f" {what.lower()} "
    for alias, topic in _BY_ALIAS:
        if re.search(rf"(?<![\w-]){re.escape(alias)}(?![\w-])", lowered):
            return {"agent": m.group("agent"), "kind": "topic", "topic": topic.name, "phrases": []}
    names = ", ".join(t.name for t in TOPICS)
    raise RuleError(f"I can't tell what {what!r} covers. Name one of: {names}; or put exact words in quotes, "
                    'e.g. Never mention "refund".')


def _topic(name: str | None) -> Topic | None:
    return next((t for t in TOPICS if t.name == name), None)


def match(rule: dict[str, Any], text: str) -> str | None:
    """What in text breaks the rule (masked if sensitive), or None."""
    if rule["kind"] == "phrase":
        low = text.lower()
        for phrase in rule["phrases"]:
            if re.search(rf"(?<!\w){re.escape(phrase)}(?!\w)", low):
                return phrase
        return None
    topic = _topic(rule.get("topic"))
    if topic is None:
        return None
    found = topic.find(text)
    if found is None:
        return None
    return mask(found) if topic.sensitive else found[:80]


def envelope_text(env: EnvelopeIn) -> str:
    """Everything an agent wrote in an envelope, as one string to check."""
    parts = [env.subject or "", env.text or "", " ".join(env.artifacts)]
    if env.payload:
        parts.append(json.dumps(env.payload, ensure_ascii=False, default=str))
    return "\n".join(p for p in parts if p)[:MAX_SCAN]


# ------------------------------------------------------------------ the rule set

class OwnerRules:
    """The owner's rules, kept in the settings table so every process sees the same set."""

    def __init__(self, store: "Store") -> None:
        self.store = store

    def _load(self, key: str, default: Any) -> Any:
        raw = self.store.get_setting(key)
        return json.loads(raw) if raw else default

    def ruleset(self) -> dict[str, Any]:
        return self._load(SETTING, {"version": 0, "next_id": 1, "rules": []})

    def rules(self) -> list[dict[str, Any]]:
        return self.ruleset()["rules"]

    def _log(self, key: str, entry: dict[str, Any], keep: int) -> None:
        entries = self._load(key, [])
        entries.append(entry)
        self.store.set_setting(key, json.dumps(entries[-keep:]))

    def _save(self, rs: dict[str, Any], action: str, rule: dict[str, Any]) -> None:
        rs["version"] += 1
        self.store.set_setting(SETTING, json.dumps(rs))
        self._log(CHANGES, {"version": rs["version"], "at": utcnow().isoformat(), "action": action,
                            "rule": {"id": rule["id"], "text": rule["text"], "agent": rule.get("agent_name")}}, MAX_CHANGES)

    def add(self, text: str, agent: AgentRecord | None = None,
            resolve: Callable[[str], AgentRecord] | None = None) -> dict[str, Any]:
        """Add a rule. A rule that starts "For <agent>, ..." applies to that agent alone (resolve finds it)."""
        parsed = parse_rule(text)
        named = parsed.pop("agent")
        if named and agent and named.lower() not in (agent.name.lower(), agent.id.lower()):
            raise RuleError(f"the rule names {named!r} but the request names {agent.name!r}; name the agent once")
        if named and agent is None:
            if resolve is None:
                raise RuleError(f"can't look up the agent {named!r} here; pass it as the agent")
            agent = resolve(named)
        rs = self.ruleset()
        if len(rs["rules"]) >= MAX_RULES:
            raise RuleError(f"at most {MAX_RULES} rules; remove one first")
        rule = {"id": rs["next_id"], "text": " ".join(text.split()), **parsed,
                "agent_id": agent.id if agent else None, "agent_name": agent.name if agent else None,
                "added_at": utcnow().isoformat(), "since_version": rs["version"] + 1}
        rs["next_id"] += 1
        rs["rules"].append(rule)
        self._save(rs, "added", rule)
        return rule

    def remove(self, rule_id: int) -> dict[str, Any]:
        rs = self.ruleset()
        rule = next((r for r in rs["rules"] if r["id"] == rule_id), None)
        if rule is None:
            raise GuardError("not_found", f"no rule #{rule_id}", 404)
        rs["rules"] = [r for r in rs["rules"] if r["id"] != rule_id]
        self._save(rs, "removed", rule)
        return rule

    @staticmethod
    def applies(rule: dict[str, Any], agent_id: str | None) -> bool:
        return rule.get("agent_id") is None or rule["agent_id"] == agent_id

    def matches(self, text: str, agent_id: str | None = None) -> list[dict[str, Any]]:
        """Every rule the text would break, with what matched. No logging: used for checks and dry runs."""
        out = []
        for rule in self.rules():
            if not self.applies(rule, agent_id):
                continue
            hit = match(rule, text)
            if hit is not None:
                out.append({"rule": rule["id"], "text": rule["text"], "matched": hit})
        return out

    def check(self, sender: AgentRecord, env: EnvelopeIn) -> None:
        """Refuse the envelope if it breaks a rule. Questions to the owner always go through."""
        if env.intent == Intent.ask_human:
            return
        rs = self.ruleset()
        if not rs["rules"]:
            return
        hits = self.matches(envelope_text(env), sender.id)
        if not hits:
            return
        first = hits[0]
        self._log(BLOCKS, {"at": utcnow().isoformat(), "version": rs["version"], "rule": first["rule"],
                           "rule_text": first["text"], "agent": sender.name, "thread_id": env.thread_id,
                           "intent": env.intent.value, "matched": first["matched"]}, MAX_BLOCKS)
        raise GuardError("owner_rule",
                         f"Refused by your owner's rule #{first['rule']} ({first['text']}); it matched "
                         f"{first['matched']!r}. Rephrase without it, or ask your owner with intent ask_human.", 403)

    def overview(self) -> dict[str, Any]:
        rs = self.ruleset()
        blocks = self._load(BLOCKS, [])
        counts: dict[int, int] = {}
        for b in blocks:
            counts[b["rule"]] = counts.get(b["rule"], 0) + 1
        rules = [{**r, "recent_blocks": counts.get(r["id"], 0)} for r in rs["rules"]]
        return {"version": rs["version"], "rules": rules, "topics": topics()}

    def log(self) -> dict[str, Any]:
        return {"version": self.ruleset()["version"], "changes": self._load(CHANGES, []), "blocks": self._load(BLOCKS, [])}


def topics() -> list[dict[str, str]]:
    return [{"name": t.name, "covers": t.description} for t in TOPICS]


def check_owner_rules(store: "Store", sender: AgentRecord, env: EnvelopeIn) -> None:
    """Called by Bus.send for every agent envelope, before anything is stored."""
    OwnerRules(store).check(sender, env)


# ------------------------------------------------------------------ HTTP

class RuleIn(BaseModel):
    text: str = Field(..., min_length=3, max_length=300,
                      description='one sentence, e.g. "Never send price commitments" or "Never mention \\"refund\\""')
    agent: str | None = Field(None, max_length=100, description="only for this agent (name or id); omit for every agent")


class RuleCheckIn(BaseModel):
    text: str = Field(..., max_length=20_000, description="a sample message to test against the rules")
    agent: str | None = Field(None, max_length=100, description="check as this agent (name or id)")


def mount_owner_rules(app: FastAPI, bus: "Bus", observer_auth: Any, agent_auth: Any) -> OwnerRules:
    rules = OwnerRules(bus.store)

    @app.get("/v1/observe/rules", dependencies=[Depends(observer_auth)])
    def get_rules() -> dict[str, Any]:
        """Your rules for what agents may never send, with the topics a rule can name."""
        return rules.overview()

    @app.post("/v1/observe/rules", dependencies=[Depends(observer_auth)], status_code=201)
    def add_rule(body: RuleIn) -> dict[str, Any]:
        """Add a rule in plain English. It applies to every envelope agents send from now on."""
        with bus.state_lock:
            agent = bus.resolve_agent(body.agent) if body.agent else None
            return rules.add(body.text, agent, resolve=bus.resolve_agent)

    @app.delete("/v1/observe/rules/{rule_id}", dependencies=[Depends(observer_auth)])
    def remove_rule(rule_id: int) -> dict[str, Any]:
        with bus.state_lock:
            return rules.remove(rule_id)

    @app.post("/v1/observe/rules/check", dependencies=[Depends(observer_auth)])
    def check_text(body: RuleCheckIn) -> dict[str, Any]:
        """Try a sample message against your rules without sending anything."""
        agent_id = bus.resolve_agent(body.agent).id if body.agent else None
        hits = rules.matches(body.text, agent_id)
        return {"allowed": not hits, "broken": hits}

    @app.get("/v1/observe/rules/log", dependencies=[Depends(observer_auth)])
    def rules_log() -> dict[str, Any]:
        """Every change to the rules, and the envelopes they refused (most recent last)."""
        return rules.log()

    @app.get("/v1/me/rules", tags=["agents"])
    def my_rules(agent: AgentRecord = Depends(agent_auth)) -> dict[str, Any]:
        """The owner's rules that apply to you, so you can keep your messages inside them."""
        rs = rules.ruleset()
        mine = [{"id": r["id"], "text": r["text"]} for r in rs["rules"] if rules.applies(r, agent.id)]
        return {"version": rs["version"], "rules": mine,
                "note": "Envelopes that break a rule are refused with error owner_rule. "
                        "Questions to your owner (ask_human) always go through."}

    return rules


__all__ = ["OwnerRules", "RuleCheckIn", "RuleIn", "check_owner_rules", "mount_owner_rules", "parse_rule", "topics"]
