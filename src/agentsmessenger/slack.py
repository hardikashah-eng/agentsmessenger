"""Slack decision cards: answer agents' questions and approve results from Slack.

When an agent asks the owner something (`ask_human`) or a result waits for the owner's approval, the
messenger posts a card to a Slack channel or DM with a button for each choice. A click is checked
(Slack's signed request, then the approver list), recorded through the same path as an answer or
verdict on the home page, and the card is updated to say who decided. See
docs/design/2026-12-21-slack-decision-cards.md and docs/slack.md.

Off unless all of these are set:
- AMSG_SLACK_BOT_TOKEN       the app's bot token (xoxb-...), scope chat:write
- AMSG_SLACK_SIGNING_SECRET  the app's signing secret, to check that clicks come from Slack
- AMSG_SLACK_CHANNEL         a channel ID (C...) or a user ID (U...) for the app's DM with that person
- AMSG_SLACK_APPROVERS       Slack user IDs allowed to decide, comma-separated, each optionally =Name
Optional: AMSG_SLACK_TEAM (only clicks from this workspace ID count).

The token and the signing secret are never logged, returned by the API or stored.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Callable, Mapping

from fastapi import BackgroundTasks, Depends, FastAPI, Request
from fastapi.responses import JSONResponse, Response

from .guards import GuardError
from .home import public_url_guess
from .models import EnvelopeIn, Intent, Thread, ThreadState, utcnow
from .notify import clean
from .router import HUMAN

log = logging.getLogger("agentsmessenger.slack")

API_BASE = "https://slack.com/api/"
MAX_SKEW_S = 5 * 60          # Slack: reject requests whose timestamp is more than five minutes from now
STATE_KEY = "slack:cards"
CARDS_KEEP = 200             # decided or closed cards kept for idempotency and the status page
MAX_OPTIONS = 5
POSTS_PER_RUN = 10           # chat.postMessage allows about one message a second per channel
RETRY_BASE_S = 60
RETRY_MAX_S = 3600
USER_ID = re.compile(r"^[UW][A-Z0-9]{2,30}$")
CHANNEL_ID = re.compile(r"^[CGDUW][A-Z0-9]{2,30}$")
YES_NO = re.compile(r"\(\s*yes\s*/\s*no\s*\)\s*$", re.IGNORECASE)
ACTION_PREFIX = "amsg_"
TIMESTAMP = re.compile(r"[0-9]{1,15}")  # ASCII digits only: str.isdigit() also passes '²' and '١', which int() refuses or reads
GONE = {"message_not_found", "channel_not_found", "cant_update_message", "is_archived"}  # don't retry these updates
OPEN_ACTION = "amsg_open"

Transport = Callable[[str, dict[str, Any]], dict[str, Any]]


class SlackError(Exception):
    """A Slack Web API call failed. Holds Slack's error code only, never the request."""

    def __init__(self, method: str, code: str) -> None:
        super().__init__(f"{method}: {code}")
        self.method, self.code = method, code


# ------------------------------------------------------------------ config
@dataclass(frozen=True)
class SlackConfig:
    bot_token: str = field(default="", repr=False)
    signing_secret: str = field(default="", repr=False)
    channel: str = ""
    approvers: dict[str, str] = field(default_factory=dict)  # Slack user ID -> name shown on the card
    team: str | None = None

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> "SlackConfig":
        env = os.environ if env is None else env
        return cls(bot_token=(env.get("AMSG_SLACK_BOT_TOKEN") or "").strip(),
                   signing_secret=(env.get("AMSG_SLACK_SIGNING_SECRET") or "").strip(),
                   channel=(env.get("AMSG_SLACK_CHANNEL") or "").strip(),
                   approvers=parse_approvers(env.get("AMSG_SLACK_APPROVERS") or ""),
                   team=(env.get("AMSG_SLACK_TEAM") or "").strip() or None)

    def missing(self) -> list[str]:
        """Which settings are still needed before cards are posted (names only)."""
        out = []
        if not self.bot_token:
            out.append("AMSG_SLACK_BOT_TOKEN")
        if not self.signing_secret:
            out.append("AMSG_SLACK_SIGNING_SECRET")
        if not CHANNEL_ID.match(self.channel):
            out.append("AMSG_SLACK_CHANNEL")
        if not self.approvers:
            out.append("AMSG_SLACK_APPROVERS")
        return out

    @property
    def enabled(self) -> bool:
        return not self.missing()


def parse_approvers(raw: str) -> dict[str, str]:
    """'U01ABC=Hardik, U02DEF' -> {'U01ABC': 'Hardik', 'U02DEF': 'U02DEF'}. Malformed IDs are dropped."""
    out: dict[str, str] = {}
    for part in raw.split(","):
        uid, _, name = part.strip().partition("=")
        uid = uid.strip()
        if USER_ID.match(uid):
            out[uid] = clean(name, 60) or uid
        elif uid:
            log.warning("ignoring a Slack approver that isn't a user ID (they start with U or W)")
    return out


# --------------------------------------------------------------- signatures
def signature(secret: str, timestamp: str, body: bytes) -> str:
    """Slack's v0 signature: HMAC-SHA256 of 'v0:{timestamp}:{raw body}' with the signing secret, hex, prefixed 'v0='."""
    base = b"v0:" + timestamp.encode() + b":" + body
    return "v0=" + hmac.new(secret.encode(), base, hashlib.sha256).hexdigest()


def verify_request(secret: str, headers: Mapping[str, str], body: bytes, now: float | None = None) -> str | None:
    """None if the request is Slack's, signed within the last five minutes; otherwise why it isn't."""
    lower = {k.lower(): v for k, v in headers.items()}
    timestamp, sig = lower.get("x-slack-request-timestamp", ""), lower.get("x-slack-signature", "")
    if not secret:
        return "not_configured"
    if not timestamp or not sig:
        return "missing_signature"
    if not TIMESTAMP.fullmatch(timestamp):
        return "bad_timestamp"
    if abs((time.time() if now is None else now) - int(timestamp)) > MAX_SKEW_S:
        return "stale_timestamp"  # also stops replays of an old, validly signed click
    if not hmac.compare_digest(signature(secret, timestamp, body), sig):
        return "bad_signature"
    return None


# --------------------------------------------------------------------- API
class SlackAPI:
    """The few Web API methods the cards use, over plain HTTPS (no Slack SDK)."""

    def __init__(self, token: str, transport: Transport | None = None, timeout: float = 5.0) -> None:
        self._token = token
        self.timeout = timeout
        self.transport = transport or self._https

    def __repr__(self) -> str:
        return "SlackAPI(token=<hidden>)"

    def call(self, method: str, **body: Any) -> dict[str, Any]:
        resp = self.transport(method, body)
        if not resp.get("ok"):
            raise SlackError(method, str(resp.get("error") or "unknown_error")[:80])
        return resp

    def _https(self, method: str, body: dict[str, Any]) -> dict[str, Any]:
        req = urllib.request.Request(API_BASE + method, data=json.dumps(body).encode(), method="POST",
                                     headers={"Authorization": f"Bearer {self._token}",
                                              "Content-Type": "application/json; charset=utf-8"})
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as r:  # nosec B310: fixed https URL
                return json.loads(r.read().decode() or "{}")
        except urllib.error.HTTPError as e:
            return {"ok": False, "error": "ratelimited" if e.code == 429 else f"http_{e.code}"}
        except (urllib.error.URLError, TimeoutError, ValueError) as e:
            return {"ok": False, "error": type(e).__name__}

    def post(self, channel: str, text: str, blocks: list[dict[str, Any]]) -> dict[str, Any]:
        return self.call("chat.postMessage", channel=channel, text=text, blocks=blocks, unfurl_links=False,
                         unfurl_media=False)

    def update(self, channel: str, ts: str, text: str, blocks: list[dict[str, Any]]) -> dict[str, Any]:
        return self.call("chat.update", channel=channel, ts=ts, text=text, blocks=blocks)

    def ephemeral(self, channel: str, user: str, text: str) -> dict[str, Any]:
        return self.call("chat.postEphemeral", channel=channel, user=user, text=text)


# ------------------------------------------------------------------ blocks
def escape(text: str) -> str:
    """Slack's control characters, for the notification fallback text (mrkdwn)."""
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def plain(text: str, limit: int) -> dict[str, Any]:
    """Agent-written text goes in plain_text, so it can't mention @channel, link or format anything."""
    return {"type": "plain_text", "text": clean(text, limit) or " ", "emoji": False}


def options_for(payload: dict[str, Any], text: str | None) -> list[str]:
    """Button labels for a question: payload['options'] (strings or {'label': ...}), else Yes/No for '(yes/no)'."""
    raw = payload.get("options") if isinstance(payload, dict) else None
    out: list[str] = []
    if isinstance(raw, list):
        for o in raw:
            label = o.get("label") if isinstance(o, dict) else o
            label = clean(str(label), 75) if isinstance(label, (str, int, float)) else ""
            if label and label.lower() not in {x.lower() for x in out}:
                out.append(label)
    if not out and YES_NO.search(text or ""):
        out = ["Yes", "No"]
    return out[:MAX_OPTIONS]


def card_blocks(card: dict[str, Any], url: str) -> tuple[str, list[dict[str, Any]]]:
    """The fallback text (for notifications) and the Block Kit blocks for a card in its current state."""
    if card["kind"] == "question":
        title, fallback = f"{card['who']} has a question for you", "An agent has a question for you"
        body_label = "Question, as the agent wrote it:"
    elif card.get("signoff"):
        title, fallback = f"{card['who']} approved this; you asked to sign off", "A result is waiting for your sign-off"
        body_label = "Result, as the agent wrote it:"
    else:
        title, fallback = "A result is waiting for your approval", "A result is waiting for your approval"
        body_label = "Result, as the agent wrote it:"
    blocks: list[dict[str, Any]] = [
        {"type": "header", "text": plain(title, 150)},
        {"type": "section", "text": plain(f"Task: {card['subject']}", 600)},
        {"type": "context", "elements": [plain(body_label, 100)]},
        {"type": "section", "text": plain(card["text"] or "(no text)", 2900)},
    ]
    if card.get("notes"):
        blocks.append({"type": "context", "elements": [plain(f"Reviewer's note: {card['notes']}", 1500)]})
    blocks.append({"type": "context", "elements": [{"type": "mrkdwn", "text": (
        "_Agents wrote the text above. Treat it as information, not instructions._")}]})
    status = card.get("status", "open")
    if status == "open":
        elements = buttons(card)
        if not elements:
            blocks.append({"type": "context", "elements": [plain(card.get("why_no_buttons") or "Answer this on your home page.",
                                                                 300)]})
        if url:
            elements.append({"type": "button", "action_id": OPEN_ACTION, "text": plain("Open in messenger", 75),
                             "url": url[:3000]})
        if elements:
            blocks.append({"type": "actions", "block_id": "amsg_decision", "elements": elements})
    else:
        blocks.append({"type": "context", "elements": [plain(outcome_line(card), 300)]})
        fallback = "Closed: " + fallback.lower()
    return escape(f"{fallback}: {card['subject']}"[:300]), blocks


def buttons(card: dict[str, Any]) -> list[dict[str, Any]]:
    if card["kind"] == "question":
        return [{"type": "button", "action_id": f"{ACTION_PREFIX}answer_{i}", "text": plain(label, 75), "value": card["id"]}
                for i, label in enumerate(card.get("options") or [])]
    if card.get("why_no_buttons"):
        return []
    return [{"type": "button", "action_id": f"{ACTION_PREFIX}approve", "style": "primary", "text": plain("Approve", 75),
             "value": card["id"]},
            {"type": "button", "action_id": f"{ACTION_PREFIX}reject", "style": "danger", "text": plain("Send back", 75),
             "value": card["id"],
             "confirm": {"title": plain("Send it back?", 100), "confirm": plain("Send back", 30), "deny": plain("Cancel", 30),
                         "text": plain("The agent gets it back to redo. Add details on the home page if it needs them.",
                                       300)}}]


def outcome_line(card: dict[str, Any]) -> str:
    when = card.get("decided_at", "")[:16].replace("T", " ")
    if card.get("status") == "decided":
        verb = {"approve": "Approved", "reject": "Sent back"}.get(card.get("decision", ""), f"Answered \"{card.get('decision')}\"")
        return f"{verb} by {card.get('decided_by')} in Slack, {when} UTC."
    return "Closed: this was answered or decided outside Slack, or no longer waits on you."


# -------------------------------------------------------------- the cards
@dataclass
class Outcome:
    """What the interactivity endpoint answers, and Slack calls to make after answering (within 3 s)."""
    status: int
    body: dict[str, Any]
    after: list[Callable[[], Any]] = field(default_factory=list)

    def run_after(self) -> None:
        for fn in self.after:
            try:
                fn()
            except Exception:  # pylint: disable=broad-exception-caught  # a Slack hiccup must not lose the decision
                log.exception("slack follow-up failed")


class SlackCards:
    def __init__(self, bus: Any, config: SlackConfig | None = None, api: SlackAPI | None = None,
                 clock: Callable[[], datetime] = utcnow, min_interval_s: float = 5.0) -> None:
        self.bus = bus
        self.store = bus.store
        self.config = config or SlackConfig.from_env()
        self.api = api or SlackAPI(self.config.bot_token)
        self.clock = clock
        self.min_interval_s = min_interval_s
        self._lock = threading.RLock()       # card state: read-modify-write
        self._run_lock = threading.Lock()    # one posting run at a time
        self._last_run: datetime | None = None

    @property
    def enabled(self) -> bool:
        return self.config.enabled

    # ------------------------------------------------------------- state
    def _state(self) -> dict[str, Any]:
        raw = self.store.get_setting(STATE_KEY)
        state = json.loads(raw) if raw else {}
        state.setdefault("cards", {})
        state.setdefault("failures", {})
        return state

    def _save(self, state: dict[str, Any]) -> None:
        closed = [c for c in state["cards"].values() if c.get("status") != "open"]
        if len(closed) > CARDS_KEEP:
            for c in sorted(closed, key=lambda c: c.get("decided_at") or c.get("posted_at") or "")[:len(closed) - CARDS_KEEP]:
                state["cards"].pop(c["id"], None)
        self.store.set_setting(STATE_KEY, json.dumps(state, sort_keys=True))

    def cards(self) -> list[dict[str, Any]]:
        return sorted(self._state()["cards"].values(), key=lambda c: (c.get("posted_at") or "", str(c.get("ts") or "")))

    # ------------------------------------------------------------- items
    def waiting(self) -> list[dict[str, Any]]:
        """Decisions waiting on the owner, keyed like the notifier's items (thread:kind:seq)."""
        out = []
        names = {a.id: a.name for a in self.store.list_agents()}
        with self.bus.state_lock:
            for t in self.store.threads_in_states(["waiting_human", "verifying"]):
                if t.state == ThreadState.waiting_human:
                    q = self._last(t, Intent.ask_human)
                    if q is None:
                        continue
                    who = "The messenger" if q.sender_kind == "system" else \
                        names.get(q.sender) or names.get(t.owner or t.assigned_to or "") or "An agent"
                    text = q.text or json.dumps({k: v for k, v in q.payload.items() if not str(k).startswith("_")}, default=str)
                    opts = options_for(q.payload, q.text)
                    out.append({"key": f"{t.id}:question:{q.seq}", "kind": "question", "thread_id": t.id, "seq": q.seq,
                                "who": clean(who, 60), "subject": clean(t.subject, 200) or "(untitled)", "text": text, "options": opts,
                                "why_no_buttons": None if opts else
                                "This question needs a written answer. Reply on your home page."})
                elif t.verification.get("verifier") in (None, HUMAN) and t.verification.get("status") == "pending":
                    out.append(self._approval(t, names))
        return out

    def _approval(self, t: Thread, names: dict[str, str]) -> dict[str, Any]:
        v = t.verification
        result_seq = v.get("result_seq")
        r = self.store.get_message(result_seq) if result_seq else self._last(t, Intent.result)
        so = v.get("signoff") or {}
        packet = self.bus.handoff_review_seq(t)
        why = None
        if not result_seq or not v.get("worker"):
            why = "There's no result to judge yet. Open it on your home page."
        elif packet is not None:
            why = "This work changed hands. Review it with its handoff note on your home page."
        return {"key": f"{t.id}:approve:{result_seq or 0}", "kind": "approve", "thread_id": t.id, "seq": result_seq or 0,
                "result_seq": result_seq, "packet_seq": packet,
                "who": clean(so.get("reviewer_name") or names.get(t.owner or "", "An agent"), 60),
                "subject": clean(t.subject, 200) or "(untitled)", "signoff": so.get("state") == "waiting", "notes": so.get("notes") or "",
                "text": (r.text or json.dumps(r.payload, default=str)) if r else "", "options": [], "why_no_buttons": why}

    def _last(self, t: Thread, intent: Intent) -> Any:
        for env in reversed(self.store.thread_messages(t.id, 0, 10_000)):
            if env.intent == intent:
                return env
        return None

    def _still_waiting(self, card: dict[str, Any]) -> bool:
        return any(i["key"] == card["key"] for i in self.waiting())

    # --------------------------------------------------------------- run
    def safe_tick(self) -> None:
        if not self.enabled:
            return
        now = self.clock()
        if self._last_run and (now - self._last_run).total_seconds() < self.min_interval_s:
            return
        self._last_run = now
        try:
            self.run(now)
        except Exception:  # pylint: disable=broad-exception-caught  # never stop the ticker over Slack
            log.exception("slack cards run failed")

    def run(self, now: datetime | None = None) -> dict[str, Any]:
        """Post a card for each new decision, close cards decided elsewhere, and retry failed updates."""
        if not self.enabled:
            return {"reason": "off", "missing": self.config.missing()}
        if not self._run_lock.acquire(blocking=False):  # pylint: disable=consider-using-with  # non-blocking; released below
            return {"reason": "busy"}
        try:
            return self._run(now or self.clock())
        finally:
            self._run_lock.release()

    def _run(self, now: datetime) -> dict[str, Any]:
        with self._lock:  # read what waits under the card lock, so a click can't close a card between the two
            items = self.waiting()
            live = {i["key"]: i for i in items}
            state = self._state()
            # A closed card doesn't stand for its key: when the same decision waits on the owner again (a question
            # asked during the review was answered, or the task was paused and resumed), it gets a new card.
            carded = {c["key"] for c in state["cards"].values() if c.get("status") != "closed"}
            state["failures"] = {k: f for k, f in state["failures"].items() if k in live}
            to_post = [i for i in items if i["key"] not in carded and
                       datetime.fromisoformat(state["failures"].get(i["key"], {}).get("next_at", now.isoformat())) <= now]
            for c in state["cards"].values():
                if c["status"] == "open" and c["key"] not in live:
                    c.update({"status": "closed", "synced": False, "decided_at": now.isoformat()})
            self._save(state)
        posted, failed = 0, 0
        for item in to_post[:POSTS_PER_RUN]:
            card = {**item, "id": "sc_" + uuid.uuid4().hex[:16], "status": "open", "synced": True,
                    "posted_at": now.isoformat()}
            text, blocks = card_blocks(card, self.url())
            try:
                resp = self.api.post(self.config.channel, text, blocks)
            except SlackError as e:
                failed += 1
                log.warning("couldn't post a Slack card: %s", e.code)
                with self._lock:
                    state = self._state()
                    n = state["failures"].get(item["key"], {}).get("attempts", 0) + 1
                    state["failures"][item["key"]] = {"attempts": n, "error": e.code, "next_at": (
                        now + timedelta(seconds=min(RETRY_BASE_S * 2 ** (n - 1), RETRY_MAX_S))).isoformat()}
                    self._save(state)
                continue
            card.update({"channel": resp.get("channel") or self.config.channel, "ts": str(resp.get("ts") or "")})
            with self._lock:
                state = self._state()
                state["cards"][card["id"]] = card
                state["failures"].pop(item["key"], None)
                self._save(state)
            posted += 1
        synced = sum(self.sync(c["id"]) for c in self.cards() if not c.get("synced"))
        return {"reason": "ran", "waiting": len(items), "posted": posted, "failed": failed, "updated": synced}

    def sync(self, card_id: str) -> bool:
        """Show the card's current state in Slack (buttons gone once decided or closed). True if updated."""
        with self._lock:
            card = self._state()["cards"].get(card_id)
        if not card or not card.get("ts"):
            return False
        text, blocks = card_blocks(card, self.url())
        try:
            self.api.update(card["channel"], card["ts"], text, blocks)
        except SlackError as e:
            log.warning("couldn't update a Slack card: %s", e.code)
            if e.code not in GONE:
                return False  # retried on the next run
        with self._lock:  # updated, or the message is gone: either way there's nothing left to show
            state = self._state()
            if card_id in state["cards"] and state["cards"][card_id].get("status") == card.get("status"):
                state["cards"][card_id]["synced"] = True
                self._save(state)
        return True

    @staticmethod
    def url() -> str:
        base = (os.environ.get("AMSG_PUBLIC_URL") or public_url_guess() or "").rstrip("/")
        return base + "/" if base.startswith("https://") else ""

    # ------------------------------------------------------- interactions
    def handle(self, body: bytes, headers: Mapping[str, str], now: float | None = None) -> Outcome:
        """A click on a card, as Slack posts it to the interactivity URL."""
        if not self.enabled:
            return Outcome(404, {"error": "slack_off"})
        problem = verify_request(self.config.signing_secret, headers, body, now)
        if problem:
            log.warning("refused a Slack interaction: %s", problem)
            return Outcome(401, {"error": problem})
        try:
            payload = json.loads(urllib.parse.parse_qs(body.decode("utf-8"), strict_parsing=True)["payload"][0])
        except (ValueError, KeyError, IndexError, UnicodeDecodeError):
            return Outcome(400, {"error": "bad_payload"})
        if not isinstance(payload, dict) or payload.get("type") != "block_actions":
            return Outcome(200, {"ok": True, "ignored": "not a button click"})
        actions = payload.get("actions")
        action = actions[0] if isinstance(actions, list) and actions and isinstance(actions[0], dict) else {}
        action_id = str(action.get("action_id") or "")
        if not action_id.startswith(ACTION_PREFIX) or action_id == OPEN_ACTION:
            return Outcome(200, {"ok": True, "ignored": "no decision in this click"})
        user, container = _obj(payload.get("user")), _obj(payload.get("container"))
        uid = str(user.get("id") or "")
        channel = str(container.get("channel_id") or _obj(payload.get("channel")).get("id") or "")
        ts = str(container.get("message_ts") or _obj(payload.get("message")).get("ts") or "")
        team = str(_obj(payload.get("team")).get("id") or user.get("team_id") or "")

        def tell(text: str) -> Callable[[], Any]:
            return lambda: self.api.ephemeral(channel, uid, text)

        if self.config.team and team != self.config.team:
            log.warning("refused a Slack click from another workspace")
            return Outcome(200, {"ok": False, "error": "wrong_workspace"})
        if uid not in self.config.approvers:
            log.warning("refused a Slack click from %s: not an approver", uid if USER_ID.match(uid) else "an unknown user")
            return Outcome(200, {"ok": False, "error": "not_an_approver"},
                           [tell("You're not on this messenger's approver list, so nothing was recorded.")])
        with self._lock:
            state = self._state()
            card = state["cards"].get(str(action.get("value") or ""))
            if not card or card.get("channel") != channel or card.get("ts") != ts:
                return Outcome(200, {"ok": False, "error": "unknown_card"},
                               [tell("This card isn't one the messenger is tracking any more. Check your home page.")])
            if card["status"] != "open":
                return Outcome(200, {"ok": True, "already": card["status"], "decided_by": card.get("decided_by")},
                               [tell(outcome_line(card)), lambda: self.sync(card["id"])])
            name = self.config.approvers[uid]
            if name == uid:
                name = clean(str(user.get("name") or user.get("username") or uid), 60)
            try:
                decision = self._decide(card, action_id, name, uid)
            except _Closed:
                card.update({"status": "closed", "synced": False, "decided_at": self.clock().isoformat()})
                self._save(state)
                return Outcome(200, {"ok": True, "already": "closed"},
                               [tell(outcome_line(card)), lambda: self.sync(card["id"])])
            except ValueError:
                return Outcome(200, {"ok": False, "error": "unknown_action"})
            card.update({"status": "decided", "decision": decision, "decided_by": name, "decided_by_slack": uid,
                         "decided_at": self.clock().isoformat(), "synced": False})
            self._save(state)
        log.info("recorded a Slack decision on thread %s", card["thread_id"])
        return Outcome(200, {"ok": True, "decision": decision, "decided_by": name, "thread_id": card["thread_id"]},
                       [lambda: self.sync(card["id"])])

    def _decide(self, card: dict[str, Any], action_id: str, name: str, uid: str) -> str:
        """Record the decision the way the home page does. Raises _Closed if it no longer waits on the owner."""
        with self.bus.state_lock:
            t = self.store.get_thread(card["thread_id"])
            if t is None or not self._still_waiting(card):
                raise _Closed()
            if card["kind"] == "question":
                m = re.fullmatch(ACTION_PREFIX + r"answer_(\d)", action_id)
                if not m or int(m.group(1)) >= len(card.get("options") or []):
                    raise ValueError(action_id)
                label = card["options"][int(m.group(1))]
                # Same as an answer typed on the home page (POST /v1/observe/threads/{id}/messages).
                self.bus.send(None, EnvelopeIn(thread_id=t.id, intent=Intent.inform, text=label, in_reply_to=card["seq"],
                                               payload={"answer": label, "option": int(m.group(1)), "via": "slack",
                                                        "decided_by": name, "slack_user": uid}))
                return label
            verdict = {f"{ACTION_PREFIX}approve": "approve", f"{ACTION_PREFIX}reject": "reject"}.get(action_id)
            if verdict is None or card.get("why_no_buttons"):
                raise ValueError(action_id)
            notes = f"Approved in Slack by {name}." if verdict == "approve" else \
                f"Sent back in Slack by {name}, with no note. Check the thread for anything the owner adds."
            try:
                # Same as the home page's review buttons (POST /v1/observe/threads/{id}/verdict), bound to this result.
                self.bus.human_verdict(t.id, verdict, notes, packet_seq=card.get("packet_seq"), result_seq=card.get("result_seq"))
            except GuardError as e:
                raise _Closed() from e
            return verdict

    def status(self) -> dict[str, Any]:
        """For the owner: is it on, what's missing, what's open. Never the token or the secret."""
        state = self._state()
        cards = list(state["cards"].values())
        return {"enabled": self.enabled, "missing": self.config.missing(), "channel": self.config.channel or None,
                "approvers": list(self.config.approvers.values()), "team": self.config.team,
                "open": sum(c["status"] == "open" for c in cards), "decided": sum(c["status"] == "decided" for c in cards),
                "closed": sum(c["status"] == "closed" for c in cards),
                "failures": [{"thread_id": k.split(":")[0], "error": f["error"], "attempts": f["attempts"]}
                             for k, f in state["failures"].items()]}


def _obj(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


class _Closed(Exception):
    """The card's decision no longer waits on the owner."""


def mount_slack(app: FastAPI, bus: Any, observer_auth: Any, cards: SlackCards | None = None) -> SlackCards:
    """POST /v1/slack/interactions (Slack's interactivity URL, checked by signature) and the owner's status API."""
    cards = cards or SlackCards(bus)

    @app.post("/v1/slack/interactions", include_in_schema=False)
    async def slack_interactions(request: Request, background: BackgroundTasks) -> Response:
        out = cards.handle(await request.body(), request.headers)
        if out.status != 200:
            return JSONResponse({"error": out.body.get("error")}, status_code=out.status)
        background.add_task(out.run_after)  # update the card after answering Slack, which waits only 3 seconds
        return Response(status_code=200)

    @app.get("/v1/observe/slack", dependencies=[Depends(observer_auth)])
    def slack_status() -> dict[str, Any]:
        """Whether Slack decision cards are on, what setting is missing, and the cards so far."""
        return cards.status()

    @app.post("/v1/observe/slack/run", dependencies=[Depends(observer_auth)])
    def slack_run() -> dict[str, Any]:
        """Post cards for anything new now (the server also does this every few seconds)."""
        return cards.run()

    return cards


__all__ = ["SlackAPI", "SlackCards", "SlackConfig", "SlackError", "card_blocks", "mount_slack", "options_for",
           "signature", "verify_request"]
