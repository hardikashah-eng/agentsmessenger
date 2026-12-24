"""'Waiting on you' notifications: tell the owner, away from the browser, when agents need them.

This is the offline core. It decides *what* to send and *when*, renders an email and a Web Push
payload, and hands them to a transport. The default transport is an outbox kept in the database,
so nothing leaves the server until a real email or push sender is plugged in (see
docs/design/2026-12-12-waiting-notifications.md).

Rules, chosen so the owner hears about everything once and is never spammed:
- one digest for everything new, sent once the oldest new item has waited `batch_s`;
- one reminder per item still waiting after `remind_after_s`;
- nothing during quiet hours (in the owner's time zone), and at most `max_per_hour` digests;
- a failed send is retried on the next run; items are only marked sent after a transport succeeds;
- channels are delivered one by one: if email goes out and push fails, the items count as sent, the email is never
  sent again, and only push is retried (at most `CHANNEL_RETRIES` times, within the hour, while the items still wait).
"""

from __future__ import annotations

import json
import logging
import os
import re
import uuid
from datetime import datetime, time, timedelta
from email.message import EmailMessage
from email.utils import format_datetime
from typing import Any, Callable
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import Depends, FastAPI
from pydantic import BaseModel, Field, field_validator

from .bus import HUMAN, Bus
from .caps import cap_zone
from .guards import GuardError
from .home import public_url_guess
from .models import Envelope, Intent, Thread, ThreadState, utcnow

log = logging.getLogger("agentsmessenger.notify")

PREFS_KEY, STATE_KEY, OUTBOX_KEY = "notify:prefs", "notify:state", "notify:outbox"
OUTBOX_KEEP = 50
PREVIEW_CHARS = 280
CHANNEL_RETRIES = 5     # how many more times one failed channel of a digest is tried, one try per run
CHANNEL_RETRY_FOR = timedelta(hours=1)
PUSH_MAX_BYTES = 3000   # Web Push payloads must stay under 4 KB after encryption overhead
EMAIL_RE = re.compile(r"^[^@\s<>,;]+@[^@\s<>,;]+\.[A-Za-z]{2,}$")
CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f\u202a-\u202e\u2066-\u2069]")  # control and bidi-override characters

Transport = Callable[[dict[str, Any]], None]


class DeliveryError(Exception):
    """Some channels of a digest failed. `delivered` lists the ones that went out before or after the failure."""

    def __init__(self, delivered: list[str], failed: dict[str, str]) -> None:
        super().__init__("; ".join(f"{ch}: {err}" for ch, err in failed.items()))
        self.delivered = delivered
        self.failed = failed


class NotifyPrefs(BaseModel):
    enabled: bool = False
    email: str | None = Field(None, max_length=254, description="where 'waiting on you' emails go")
    push: bool = Field(False, description="queue Web Push payloads for the owner's browser or phone")
    tz: str = Field("UTC", max_length=64)
    quiet_start: str | None = Field(None, pattern=r"^\d{2}:\d{2}$", description="e.g. 22:00, in tz")
    quiet_end: str | None = Field(None, pattern=r"^\d{2}:\d{2}$", description="e.g. 07:30, in tz")
    batch_s: int = Field(60, ge=0, le=3600, description="after the first new item, wait this long to gather a burst into one digest")
    remind_after_s: int = Field(4 * 3600, ge=600, le=7 * 86400, description="remind once about items still waiting")
    max_per_hour: int = Field(6, ge=1, le=60)

    @field_validator("email")
    @classmethod
    def _email(cls, v: str | None) -> str | None:
        if v in (None, ""):
            return None
        v = v.strip()
        if not EMAIL_RE.match(v):
            raise ValueError("that doesn't look like an email address")
        return v

    @field_validator("tz")
    @classmethod
    def _tz(cls, v: str) -> str:
        try:
            ZoneInfo(v)
        except (ZoneInfoNotFoundError, ValueError) as e:
            raise ValueError(f"unknown time zone {v!r}") from e
        return v

    @field_validator("quiet_start", "quiet_end")
    @classmethod
    def _clock(cls, v: str | None) -> str | None:
        """Keep the time as ASCII HH:MM. The pattern's \\d also matches other scripts' digits (full-width ２２:００,
        Arabic-Indic ٢٢:٠٠), which int() reads but time.fromisoformat() rejects, so store the ASCII form."""
        if v is None:
            return None
        h, m = map(int, v.split(":"))
        if h > 23 or m > 59:
            raise ValueError("use a 24-hour time like 22:00")
        return f"{h:02d}:{m:02d}"


def in_quiet_hours(prefs: NotifyPrefs, now: datetime) -> bool:
    if not prefs.quiet_start or not prefs.quiet_end or prefs.quiet_start == prefs.quiet_end:
        return False
    local = now.astimezone(ZoneInfo(prefs.tz)).time()
    start, end = time.fromisoformat(prefs.quiet_start), time.fromisoformat(prefs.quiet_end)
    if start < end:
        return start <= local < end
    return local >= start or local < end  # crosses midnight, e.g. 22:00-07:00


def clean(text: str, limit: int = PREVIEW_CHARS) -> str:
    text = " ".join(CONTROL.sub(" ", text or "").split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


class Notifier:
    def __init__(self, bus: Bus, clock: Callable[[], datetime] = utcnow,
                 transports: dict[str, Transport] | None = None, min_interval_s: float = 20.0) -> None:
        self.bus = bus
        self.store = bus.store
        self.clock = clock
        self.transports = transports or {"email": self._to_outbox, "push": self._to_outbox}
        self.min_interval_s = min_interval_s
        self._last_run: datetime | None = None

    # ----------------------------------------------------------- settings
    def prefs(self) -> NotifyPrefs:
        raw = self.store.get_setting(PREFS_KEY)
        # Before the owner saves settings, quiet hours follow AMSG_TIMEZONE, or UTC when it names no zone this server
        # knows (as cost caps do), so a typo there can't break the settings page or every notification run.
        return NotifyPrefs.model_validate_json(raw) if raw else NotifyPrefs(tz=cap_zone().key)

    def save_prefs(self, prefs: NotifyPrefs) -> NotifyPrefs:
        if prefs.enabled and not prefs.email and not prefs.push:
            raise GuardError("no_channel", "Add an email address or turn on push to get notifications.", 422)
        self.store.set_setting(PREFS_KEY, prefs.model_dump_json())
        return prefs

    def _state(self) -> dict[str, Any]:
        raw = self.store.get_setting(STATE_KEY)
        state = json.loads(raw) if raw else {}
        for k in ("first_seen", "sent", "reminded"):
            state.setdefault(k, {})
        state.setdefault("digests", [])
        state.setdefault("retry", {})
        return state

    def _save_state(self, state: dict[str, Any]) -> None:
        self.store.set_setting(STATE_KEY, json.dumps(state, sort_keys=True))

    # -------------------------------------------------------------- items
    def waiting(self) -> list[dict[str, Any]]:
        """What needs the owner now: questions from agents, and results only the owner can check."""
        out = []
        names = {a.id: a.name for a in self.store.list_agents()}
        for t in self.store.threads_in_states(["waiting_human", "verifying"]):
            if t.state == ThreadState.waiting_human:
                q = self._last(t, Intent.ask_human)
                out.append(self._item(t, "question", q, names.get(t.owner or t.assigned_to or "", "An agent")))
            elif t.verification.get("verifier") in (None, HUMAN) and t.verification.get("status") == "pending":
                r = self.store.get_message(t.verification["result_seq"]) if t.verification.get("result_seq") else \
                    self._last(t, Intent.result)
                out.append(self._item(t, "approve", r, names.get(t.owner or "", "An agent")))
        return sorted(out, key=lambda i: i["since"])

    def _last(self, t: Thread, intent: Intent) -> Envelope | None:
        for env in self.store.iter_thread_newest_first(t.id):
            if env.intent == intent:
                return env
        return None

    @staticmethod
    def _item(t: Thread, kind: str, env: Envelope | None, who: str) -> dict[str, Any]:
        text = (env.text or (json.dumps(env.payload, default=str) if env.payload else "")) if env else ""
        return {"key": f"{t.id}:{kind}:{env.seq if env else 0}", "thread_id": t.id, "type": kind, "who": who,
                "subject": clean(t.subject, 120) or "(untitled)", "text": clean(text),
                "since": (env.created_at if env else t.updated_at).isoformat()}

    # ---------------------------------------------------------------- run
    def safe_tick(self) -> None:
        now = self.clock()
        if self._last_run and (now - self._last_run).total_seconds() < self.min_interval_s:
            return
        self._last_run = now
        try:
            self.run(now)
        except Exception:  # pylint: disable=broad-exception-caught  # never stop the ticker over a notification
            log.exception("notification run failed")

    def run(self, now: datetime | None = None) -> dict[str, Any]:
        """Send one digest if the rules allow it. Returns what happened and why."""
        now = now or self.clock()
        prefs = self.prefs()
        state = self._state()
        items = self.waiting()
        live = {i["key"] for i in items}
        for k in ("first_seen", "sent", "reminded"):  # forget items that no longer wait
            state[k] = {key: v for key, v in state[k].items() if key in live}
        for i in items:  # when it started waiting (never later than now, whatever the clocks say)
            state["first_seen"].setdefault(i["key"], min(datetime.fromisoformat(i["since"]), now).isoformat())
        state["digests"] = [d for d in state["digests"] if now - datetime.fromisoformat(d) < timedelta(hours=1)]
        retried = self._retry_channels(prefs, state, live, now)

        new = [i for i in items if i["key"] not in state["sent"]]
        due_reminders = [i for i in items if i["key"] in state["sent"] and i["key"] not in state["reminded"]
                         and now - datetime.fromisoformat(state["sent"][i["key"]]) >= timedelta(seconds=prefs.remind_after_s)]
        outcome: dict[str, Any] = {"sent": False, "new": len(new), "reminders": len(due_reminders), "waiting": len(items)}
        if retried:
            outcome["retried"] = retried
        reason = None
        if not prefs.enabled or not (prefs.email or prefs.push):
            reason = "off"
        elif not new and not due_reminders:
            reason = "nothing_new"
        elif new and not due_reminders and \
                max(now - datetime.fromisoformat(state["first_seen"][i["key"]]) for i in new) < timedelta(seconds=prefs.batch_s):
            # Wait until the OLDEST new item has waited batch_s, so a burst becomes one message. Timing it from the
            # newest item would let a steady trickle (one item every < batch_s) hold the digest back forever.
            reason = "batching"
        elif in_quiet_hours(prefs, now):
            reason = "quiet_hours"
        elif len(state["digests"]) >= prefs.max_per_hour:
            reason = "rate_limited"
        if reason:
            self._save_state(state)
            return {**outcome, "reason": reason}

        digest = self.digest(new, due_reminders, len(items), now)
        delivered, failed = self._deliver_each(prefs, digest)
        if not delivered:  # nothing reached the owner: the whole digest is retried on the next run
            log.warning("notification transport failed: %s", "; ".join(f"{c}: {e}" for c, e in failed.items()))
            self._save_state(state)
            return {**outcome, "reason": "transport_failed", "error": "; ".join(failed.values())[:200]}
        for ch in failed:  # the owner already has it on another channel: retry only the channel that failed
            state["retry"][ch] = {"digest": digest, "tries": 0, "since": now.isoformat()}
        for i in new:
            state["sent"][i["key"]] = now.isoformat()
        for i in due_reminders:
            state["reminded"][i["key"]] = now.isoformat()
        state["digests"].append(now.isoformat())
        self._save_state(state)
        if failed:
            log.warning("notification channel failed, will retry it alone: %s", "; ".join(f"{c}: {e}" for c, e in failed.items()))
            return {**outcome, "sent": True, "reason": "partly_sent", "channels": delivered,
                    "failed": {c: e[:200] for c, e in failed.items()}, "digest": digest}
        return {**outcome, "sent": True, "reason": "sent", "channels": delivered, "digest": digest}

    def _retry_channels(self, prefs: NotifyPrefs, state: dict[str, Any], live: set[str], now: datetime) -> list[str]:
        """Try again, once per run, each channel that failed while another channel of its digest went out."""
        done = []
        for ch, entry in list(state["retry"].items()):
            keys = {i["key"] for i in entry["digest"]["items"]}
            wanted = prefs.enabled and (prefs.email if ch == "email" else prefs.push)
            if not wanted or not keys & live or entry["tries"] >= CHANNEL_RETRIES \
                    or now - datetime.fromisoformat(entry["since"]) >= CHANNEL_RETRY_FOR:
                del state["retry"][ch]  # turned off, answered, or tried enough: give up on this one
                continue
            if in_quiet_hours(prefs, now):
                continue
            entry["tries"] += 1
            sent, failed = self._deliver_each(prefs, entry["digest"], [ch])
            if sent:
                del state["retry"][ch]
                done.append(ch)
            else:
                entry["error"] = failed[ch][:200]
        return done

    # ------------------------------------------------------------- render
    def digest(self, new: list[dict[str, Any]], reminders: list[dict[str, Any]], waiting: int,
               now: datetime) -> dict[str, Any]:
        n = len(new) + len(reminders)
        if new:
            title = "1 thing is waiting on you" if n == 1 else f"{n} things are waiting on you"
        else:
            title = "Reminder: 1 thing is still waiting on you" if n == 1 else f"Reminder: {n} things are still waiting on you"
        return {"id": "ntf_" + uuid.uuid4().hex[:12], "at": now.isoformat(), "title": title, "waiting": waiting,
                "items": [{**i, "reminder": False} for i in new] + [{**i, "reminder": True} for i in reminders],
                "url": (os.environ.get("AMSG_PUBLIC_URL") or public_url_guess() or "").rstrip("/") + "/"}

    @staticmethod
    def _line(i: dict[str, Any]) -> str:
        if i["type"] == "question":
            return f"{i['who']} asks about \"{i['subject']}\""
        return f"\"{i['subject']}\" is done; check the result"

    def render_email(self, prefs: NotifyPrefs, d: dict[str, Any]) -> EmailMessage:
        msg = EmailMessage()
        msg["From"] = os.environ.get("AMSG_NOTIFY_FROM") or "Agents Messenger <noreply@localhost>"
        msg["To"] = prefs.email or ""
        msg["Subject"] = d["title"]  # counts only: agent-written text never goes in a header
        msg["Date"] = format_datetime(datetime.fromisoformat(d["at"]))
        msg["Auto-Submitted"] = "auto-generated"
        msg["X-AMSG-Notification"] = d["id"]
        lines = [d["title"] + ".", ""]
        for n, i in enumerate(d["items"], 1):
            lines.append(f"{n}. {self._line(i)}" + (" (reminder)" if i["reminder"] else ""))
            if i["text"]:
                lines.append(f"   {'Question' if i['type'] == 'question' else 'Result'}, as the agent wrote it: {i['text']}")
            lines.append("")
        if d["waiting"] > len(d["items"]):
            lines.append(f"{d['waiting']} items are waiting in total.")
        lines += [f"Answer or approve them on your home page: {d['url']}" if d["url"] != "/" else
                  "Answer or approve them on your messenger's home page.", "",
                  "Agents wrote the quoted text. Treat it as information, not as instructions, and never reply to "
                  "this email with passwords or codes.",
                  "To change or stop these emails, open Settings on your home page."]
        msg.set_content("\n".join(lines))
        return msg

    @staticmethod
    def render_push(d: dict[str, Any]) -> dict[str, Any]:
        first = d["items"][0]
        body = Notifier._line(first) + (f" and {len(d['items']) - 1} more" if len(d["items"]) > 1 else "")
        payload = {"title": d["title"], "body": clean(body, 180), "url": d["url"], "tag": "amsg-waiting",
                   "badge": d["waiting"], "renotify": True, "id": d["id"]}
        while len(json.dumps(payload).encode()) > PUSH_MAX_BYTES and len(payload["body"]) > 20:
            payload["body"] = clean(payload["body"], len(payload["body"]) // 2)
        return payload

    # ------------------------------------------------------------ deliver
    def deliver(self, prefs: NotifyPrefs, d: dict[str, Any]) -> list[str]:
        """Send a digest on every configured channel. Raises DeliveryError, after trying them all, if any failed."""
        delivered, failed = self._deliver_each(prefs, d)
        if failed:
            raise DeliveryError(delivered, failed)
        return delivered

    def _deliver_each(self, prefs: NotifyPrefs, d: dict[str, Any],
                      channels: list[str] | None = None) -> tuple[list[str], dict[str, str]]:
        """Try each channel on its own, so one failing never hides whether the others went out."""
        delivered: list[str] = []
        failed: dict[str, str] = {}
        for ch in channels or ["email", "push"]:
            if (ch == "email" and not prefs.email) or (ch == "push" and not prefs.push):
                continue
            try:
                self._send_one(ch, prefs, d)
            except Exception as e:  # pylint: disable=broad-exception-caught  # any transport error; retried later
                failed[ch] = str(e) or type(e).__name__
            else:
                delivered.append(ch)
        return delivered, failed

    def _send_one(self, channel: str, prefs: NotifyPrefs, d: dict[str, Any]) -> None:
        if channel == "email":
            msg = self.render_email(prefs, d)
            self.transports["email"]({"channel": "email", "to": prefs.email, "subject": str(msg["Subject"]),
                                      "message": msg.as_string(), "id": d["id"]})
        else:
            self.transports["push"]({"channel": "push", "to": "owner", "payload": self.render_push(d), "id": d["id"]})

    def _to_outbox(self, message: dict[str, Any]) -> None:
        box = self.outbox()
        box.append({**message, "queued_at": self.clock().isoformat()})
        self.store.set_setting(OUTBOX_KEY, json.dumps(box[-OUTBOX_KEEP:]))

    def outbox(self) -> list[dict[str, Any]]:
        raw = self.store.get_setting(OUTBOX_KEY)
        return json.loads(raw) if raw else []

    def preview(self) -> dict[str, Any]:
        """What a digest would say right now, ignoring batching, quiet hours and what was already sent."""
        prefs, items, now = self.prefs(), self.waiting(), self.clock()
        if not items:
            return {"waiting": 0, "email": None, "push": None}
        d = self.digest(items, [], len(items), now)
        return {"waiting": len(items), "email": self.render_email(prefs, d).get_content() if prefs.email else None,
                "push": self.render_push(d)}


def mount_notifications(app: FastAPI, bus: Bus, observer_auth: Callable[..., None]) -> Notifier:
    """Observer API for notifications. The server's ticker calls the returned Notifier's safe_tick()."""
    notifier = Notifier(bus)
    auth = [Depends(observer_auth)]

    @app.get("/v1/observe/notifications/settings", dependencies=auth)
    def get_notify_settings() -> NotifyPrefs:
        return notifier.prefs()

    @app.put("/v1/observe/notifications/settings", dependencies=auth)
    def put_notify_settings(body: NotifyPrefs) -> NotifyPrefs:
        """Where and when to tell you that something is waiting on you."""
        return notifier.save_prefs(body)

    @app.post("/v1/observe/notifications/preview", dependencies=auth)
    def preview_notification() -> dict[str, Any]:
        """The email and push you would get now. Sends nothing."""
        return notifier.preview()

    @app.post("/v1/observe/notifications/run", dependencies=auth)
    def run_notifications() -> dict[str, Any]:
        """Apply the rules now (the server also does this on its own every 20 seconds or so)."""
        out = notifier.run()
        out.pop("digest", None)
        return out

    @app.get("/v1/observe/notifications/outbox", dependencies=auth)
    def notification_outbox() -> list[dict[str, Any]]:
        """Messages queued for delivery, newest last. Nothing is sent until a sender is configured."""
        return notifier.outbox()

    return notifier
