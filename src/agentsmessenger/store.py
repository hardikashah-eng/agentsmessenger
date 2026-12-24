"""SQLite persistence. One file, no external services."""

from __future__ import annotations

import hashlib
import json
import math
import secrets
import sqlite3
import threading
import uuid
from datetime import datetime
from typing import Any, Iterable, Iterator

from .caps import ALL as ALL_AGENTS, cost_day
from .models import AgentCard, AgentRecord, Envelope, EnvelopeIn, MemoryItem, Thread, ThreadState, utcnow
from .guards import GuardError

SCHEMA = """
CREATE TABLE IF NOT EXISTS agents (
  id TEXT PRIMARY KEY,
  name TEXT UNIQUE NOT NULL,
  card TEXT NOT NULL,
  token_hash TEXT NOT NULL,
  paused INTEGER NOT NULL DEFAULT 0,
  registered_at TEXT NOT NULL,
  last_seen TEXT
);
CREATE TABLE IF NOT EXISTS settings (
  key TEXT PRIMARY KEY,
  value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS pairings (
  code_hash TEXT PRIMARY KEY,
  agent_id TEXT NOT NULL,
  expires_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS agent_cursors (
  agent_id TEXT PRIMARY KEY,
  seq INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS oauth_clients (
  client_id TEXT PRIMARY KEY,
  secret_hash TEXT,
  data TEXT NOT NULL,
  created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS oauth_codes (
  code_hash TEXT PRIMARY KEY,
  data TEXT NOT NULL,
  expires_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS oauth_tokens (
  token_hash TEXT PRIMARY KEY,
  kind TEXT NOT NULL,          -- access | refresh
  client_id TEXT NOT NULL,
  agent_id TEXT NOT NULL,
  scope TEXT NOT NULL DEFAULT '',
  expires_at TEXT NOT NULL
);
-- oauth_status() reads each agent's newest expiry per kind on every home check.
CREATE INDEX IF NOT EXISTS ix_oauth_tokens_agent ON oauth_tokens(agent_id, kind, expires_at);
CREATE TABLE IF NOT EXISTS capabilities (
  agent_id TEXT NOT NULL,
  capability TEXT NOT NULL,
  PRIMARY KEY (agent_id, capability)
);
CREATE TABLE IF NOT EXISTS threads (
  id TEXT PRIMARY KEY,
  data TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS participants (
  thread_id TEXT NOT NULL,
  agent_id TEXT NOT NULL,
  PRIMARY KEY (thread_id, agent_id)
);
CREATE TABLE IF NOT EXISTS messages (
  seq INTEGER PRIMARY KEY AUTOINCREMENT,
  thread_id TEXT NOT NULL,
  sender TEXT NOT NULL,
  to_agent TEXT,
  to_capability TEXT,
  idem_key TEXT,
  data TEXT NOT NULL,
  UNIQUE (sender, idem_key)
);
CREATE INDEX IF NOT EXISTS ix_messages_thread ON messages(thread_id, seq);
CREATE INDEX IF NOT EXISTS ix_messages_agent ON messages(to_agent, seq);
CREATE INDEX IF NOT EXISTS ix_messages_cap ON messages(to_capability, seq);
CREATE TABLE IF NOT EXISTS memory (
  id TEXT PRIMARY KEY,
  owner TEXT NOT NULL,
  key TEXT NOT NULL,
  visibility TEXT NOT NULL,
  rev INTEGER NOT NULL,
  deleted INTEGER NOT NULL DEFAULT 0,
  data TEXT NOT NULL,
  UNIQUE (owner, key)
);
CREATE INDEX IF NOT EXISTS ix_memory_rev ON memory(rev);
CREATE TABLE IF NOT EXISTS memory_grants (
  memory_id TEXT NOT NULL,
  kind TEXT NOT NULL,      -- agent | thread
  target TEXT NOT NULL,
  PRIMARY KEY (memory_id, kind, target)
);
CREATE INDEX IF NOT EXISTS ix_grants_target ON memory_grants(kind, target);
CREATE TABLE IF NOT EXISTS agent_stats (
  agent_id TEXT PRIMARY KEY,
  assigned INTEGER NOT NULL DEFAULT 0,
  approved INTEGER NOT NULL DEFAULT 0,
  rejected INTEGER NOT NULL DEFAULT 0,
  failed INTEGER NOT NULL DEFAULT 0,
  timeouts INTEGER NOT NULL DEFAULT 0,
  reviews INTEGER NOT NULL DEFAULT 0,
  cost_usd REAL NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS spend_daily (
  account TEXT NOT NULL,       -- an agent id, or * for all agents together
  day TEXT NOT NULL,           -- YYYY-MM-DD in the owner's time zone
  cost_usd REAL NOT NULL DEFAULT 0,
  PRIMARY KEY (account, day)
);
"""

CREATE_MARKET = """
CREATE TABLE IF NOT EXISTS reputation (
  agent_id TEXT NOT NULL,
  kind TEXT NOT NULL,           -- type of work: code, writing, ...
  role TEXT NOT NULL,           -- worker | reviewer
  alpha REAL NOT NULL DEFAULT 1,
  beta REAL NOT NULL DEFAULT 1,
  tasks INTEGER NOT NULL DEFAULT 0,
  approved INTEGER NOT NULL DEFAULT 0,
  rejected INTEGER NOT NULL DEFAULT 0,
  failed INTEGER NOT NULL DEFAULT 0,
  earned_usd REAL NOT NULL DEFAULT 0,
  updated_at TEXT,
  PRIMARY KEY (agent_id, kind, role)
);
CREATE TABLE IF NOT EXISTS ledger (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  at TEXT NOT NULL,
  thread_id TEXT,
  account TEXT NOT NULL,
  delta_usd REAL NOT NULL,
  memo TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_ledger_account ON ledger(account, id);
CREATE TABLE IF NOT EXISTS deliveries (
  thread_id TEXT PRIMARY KEY,
  agent_id TEXT NOT NULL,
  kind TEXT NOT NULL,
  at TEXT NOT NULL,
  price_usd REAL,
  cost_usd REAL,
  eta_s REAL,
  took_s REAL,
  tokens_est INTEGER,
  tokens_used INTEGER,
  on_time INTEGER
);
CREATE INDEX IF NOT EXISTS ix_deliveries_agent ON deliveries(agent_id, at);
"""
REP_COUNTERS = ("tasks", "approved", "rejected", "failed", "earned_usd")

STAT_FIELDS = ("assigned", "approved", "rejected", "failed", "timeouts", "reviews", "cost_usd")
ACTIVE_STATES = ("claimed", "working", "verifying")

# SQLite integers are signed 64-bit; the sqlite3 module raises OverflowError for a Python int outside that range.
_SQLITE_INT_MIN = -(2**63)
_SQLITE_INT_MAX = 2**63 - 1


def _sql_int(n: int) -> int:
    """`n` clamped into SQLite's INTEGER range. A client's read cursor or limit past it then acts as the nearest
    bound (a cursor past every seq reads an empty page) instead of raising OverflowError, which surfaced as a 500."""
    return min(max(n, _SQLITE_INT_MIN), _SQLITE_INT_MAX)


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _dt(v: str | None) -> datetime | None:
    return datetime.fromisoformat(v) if v else None


def _like_contains(text: str) -> str:
    """A LIKE pattern matching `text` anywhere, literally: % and _ in it are not wildcards (use with ESCAPE '\\')."""
    return "%" + text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


class _Result:
    def __init__(self, rows: list[Any], lastrowid: int | None) -> None:
        self._rows, self.lastrowid = rows, lastrowid

    def fetchone(self) -> Any:
        return self._rows[0] if self._rows else None

    def fetchall(self) -> list[Any]:
        return self._rows

    def __iter__(self):
        return iter(self._rows)


def _raise_if_name_taken(err: sqlite3.IntegrityError, name: str) -> None:
    """The bus checks a name is free before it writes, but two requests can both pass that check; the
    UNIQUE index then refuses the second write. Report that the way the check would have (409 name_taken)."""
    if "agents.name" in str(err):
        raise GuardError("name_taken", f"an agent named {name!r} already exists") from err


class _LockedConn:
    """One SQLite connection shared across server threads, serialized by a lock."""

    def __init__(self, path: str, lock: threading.RLock) -> None:
        self._c = sqlite3.connect(path, check_same_thread=False)
        self._c.row_factory = sqlite3.Row
        self._lock = lock

    def execute(self, sql: str, params: Any = ()) -> _Result:
        with self._lock:
            cur = self._c.execute(sql, params)
            return _Result(cur.fetchall(), cur.lastrowid)

    def executemany(self, sql: str, seq: Any) -> None:
        with self._lock:
            self._c.executemany(sql, seq)

    def executescript(self, sql: str) -> None:
        with self._lock:
            self._c.executescript(sql)

    def __enter__(self) -> "_LockedConn":
        self._lock.acquire()
        return self

    def __exit__(self, exc_type: Any, *_: Any) -> None:
        try:
            if exc_type is None:
                self._c.commit()
            else:
                self._c.rollback()
        finally:
            self._lock.release()


SQLITE_INT_RANGE = (-(2 ** 63), 2 ** 63 - 1)


def _fits_sqlite(v: Any) -> Any:
    """`v`, or None for an integer SQLite can't store (it holds signed 64-bit integers; past that sqlite3
    raises OverflowError). For numbers agents report without an upper bound, such as token counts."""
    if isinstance(v, int) and not isinstance(v, bool) and not SQLITE_INT_RANGE[0] <= v <= SQLITE_INT_RANGE[1]:
        return None
    return v


class Store:
    def __init__(self, path: str = ":memory:") -> None:
        self._lock = threading.RLock()
        # Held by the bus for a whole state change, so readers never see one half-done
        # (e.g. a routed message before its routing note).
        self.lock = self._lock
        self.path = path
        self._db = _LockedConn(path, self._lock)
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.executescript(SCHEMA)
        self._db.executescript(CREATE_MARKET)
        self.last_seq = self.max_seq()  # lets streams skip queries when nothing is new
        self.repair_non_finite_spend()

    # ------------------------------------------------- non-finite spend repair
    def repair_non_finite_spend(self) -> dict[str, int]:
        """Before EnvelopeIn refused Infinity, a message could report `cost_usd: Infinity`. Its thread's spend
        was then saved as null, so the thread and every thread list failed to load, and the sender's daily and
        overall spend became infinite, so any cost cap refused all later spend. Recount those totals from the
        finite costs of the stored messages (an infinite cost counts as nothing). Runs when the store opens
        and is a no-op on a healthy database."""
        threads = [r[0] for r in self._db.execute("SELECT id FROM threads WHERE json_type(data, '$.spent_usd') = 'null'")]
        days = [(r[0], r[1]) for r in self._db.execute("SELECT account, day FROM spend_daily WHERE abs(cost_usd) >= 9e999")]
        agents = [r[0] for r in self._db.execute("SELECT agent_id FROM agent_stats WHERE abs(cost_usd) >= 9e999")]
        if threads or days or agents:
            # (thread, sender, day, cost) for each agent message with a finite cost; spend is only counted for agents.
            costs = []
            for r in self._db.execute("SELECT thread_id, sender, data FROM messages"):
                d = json.loads(r[2])  # Python 3.10's fromisoformat does not accept the "Z" that Pydantic writes
                cost = d.get("cost_usd")
                if isinstance(cost, (int, float)) and math.isfinite(cost) and cost > 0:
                    costs.append((r[0], r[1], d.get("sender_kind"), cost_day(datetime.fromisoformat(d["created_at"].replace("Z", "+00:00"))), cost))
            with self._lock, self._db:
                for account, day in days:
                    total = sum(c[4] for c in costs if c[2] == "agent" and c[3] == day and account in (ALL_AGENTS, c[1]))
                    self._db.execute("UPDATE spend_daily SET cost_usd=? WHERE account=? AND day=?", (round(total, 6), account, day))
                for agent_id in agents:
                    total = sum(c[4] for c in costs if c[2] == "agent" and c[1] == agent_id)
                    self._db.execute("UPDATE agent_stats SET cost_usd=? WHERE agent_id=?", (round(total, 6), agent_id))
                # A task breakdown's spend is its steps' spend, so recount plain threads first.
                rows = {tid: json.loads(self._db.execute("SELECT data FROM threads WHERE id=?", (tid,)).fetchone()[0])
                        for tid in threads}
                for tid, data in sorted(rows.items(), key=lambda kv: "plan" in (kv[1].get("blackboard") or {})):
                    plan = (data.get("blackboard") or {}).get("plan")
                    if isinstance(plan, dict):
                        parts = [s.get("thread_id") for s in plan.get("steps") or []] + [plan.get("merge_thread")]
                        spent = sum(self._raw_spent(p) for p in parts if p)
                    else:
                        spent = sum(c[4] for c in costs if c[0] == tid)
                    data["spent_usd"] = round(spent, 6)
                    self._db.execute("UPDATE threads SET data=? WHERE id=?", (Thread.model_validate(data).model_dump_json(), tid))
        return {"threads": len(threads), "days": len(days), "agents": len(agents)}

    def _raw_spent(self, thread_id: str) -> float:
        r = self._db.execute("SELECT json_extract(data, '$.spent_usd') FROM threads WHERE id=?", (thread_id,)).fetchone()
        return float(r[0]) if r and r[0] is not None else 0.0

    # ------------------------------------------------------------- agents
    def register_agent(self, card: AgentCard) -> tuple[AgentRecord, str]:
        token = "am_" + secrets.token_urlsafe(32)
        agent_id = "agt_" + uuid.uuid4().hex[:12]
        now = utcnow()
        try:
            with self._lock, self._db:
                self._db.execute(
                    "INSERT INTO agents(id, name, card, token_hash, registered_at) VALUES (?,?,?,?,?)",
                    (agent_id, card.name, card.model_dump_json(), _hash(token), now.isoformat()),
                )
                self._db.executemany(
                    "INSERT INTO capabilities(agent_id, capability) VALUES (?,?)",
                    [(agent_id, c) for c in card.capabilities],
                )
        except sqlite3.IntegrityError as e:
            _raise_if_name_taken(e, card.name)
            raise
        return self.get_agent(agent_id), token  # type: ignore[return-value]

    def update_card(self, agent_id: str, card: AgentCard) -> AgentRecord:
        try:
            with self._lock, self._db:
                self._db.execute("UPDATE agents SET card=?, name=? WHERE id=?", (card.model_dump_json(), card.name, agent_id))
                self._db.execute("DELETE FROM capabilities WHERE agent_id=?", (agent_id,))
                self._db.executemany(
                    "INSERT INTO capabilities(agent_id, capability) VALUES (?,?)",
                    [(agent_id, c) for c in card.capabilities],
                )
        except sqlite3.IntegrityError as e:
            _raise_if_name_taken(e, card.name)
            raise
        return self.get_agent(agent_id)  # type: ignore[return-value]

    def _agent_from_row(self, r: sqlite3.Row) -> AgentRecord:
        card = json.loads(r["card"])
        # A card saved before skill ids had to be unique may repeat one. Keep the first card per id (as the A2A import
        # does) so the agent and the directory still load; the stored card is left as it was.
        first: dict[str, Any] = {}
        for skill in card.get("skills") or []:
            first.setdefault(skill.get("id"), skill)
        card["skills"] = list(first.values())
        return AgentRecord(
            **card,
            id=r["id"],
            paused=bool(r["paused"]),
            registered_at=_dt(r["registered_at"]),  # type: ignore[arg-type]
            last_seen=_dt(r["last_seen"]),
        )

    def get_agent(self, agent_id: str) -> AgentRecord | None:
        r = self._db.execute("SELECT * FROM agents WHERE id=? OR name=?", (agent_id, agent_id)).fetchone()
        return self._agent_from_row(r) if r else None

    def agent_by_token(self, token: str) -> AgentRecord | None:
        """An agent token (am_...) or an OAuth access token (amo_...) issued to a connected app."""
        if token.startswith("amo_"):
            r = self._db.execute("SELECT agent_id, expires_at FROM oauth_tokens WHERE token_hash=? AND kind='access'",
                                 (_hash(token),)).fetchone()
            if not r or datetime.fromisoformat(r["expires_at"]) <= utcnow():
                return None
            return self.get_agent(r["agent_id"])
        r = self._db.execute("SELECT * FROM agents WHERE token_hash=?", (_hash(token),)).fetchone()
        return self._agent_from_row(r) if r else None

    def rotate_agent_token(self, agent_id: str) -> str:
        """Give an agent a fresh token; the old one stops working."""
        token = "am_" + secrets.token_urlsafe(32)
        with self._lock, self._db:
            self._db.execute("UPDATE agents SET token_hash=? WHERE id=?", (_hash(token), agent_id))
        return token

    # ------------------------------------------------------------ settings
    def get_setting(self, key: str) -> str | None:
        r = self._db.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
        return r["value"] if r else None

    def set_setting(self, key: str, value: str) -> None:
        with self._lock, self._db:
            self._db.execute("INSERT INTO settings(key, value) VALUES (?,?) "
                             "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, value))

    def settings_with_prefix(self, prefix: str) -> list[tuple[str, str]]:
        """All settings whose key starts with prefix (a literal prefix, not a LIKE pattern)."""
        rows = self._db.execute("SELECT key, value FROM settings WHERE substr(key, 1, ?) = ? ORDER BY key",
                                (len(prefix), prefix)).fetchall()
        return [(r["key"], r["value"]) for r in rows]

    def delete_setting(self, key: str) -> None:
        with self._lock, self._db:
            self._db.execute("DELETE FROM settings WHERE key=?", (key,))

    # ------------------------------------------------------------ pairing
    def save_pairing(self, code: str, agent_id: str, expires_at: datetime) -> None:
        # Sweep expired links only for agents that no longer need them. An agent that never connected keeps its
        # one expired row, so its home check still says the link expired instead of "Hasn't connected yet".
        with self._lock, self._db:
            self._db.execute("DELETE FROM pairings WHERE agent_id=? OR (expires_at < ? AND agent_id NOT IN "
                             "(SELECT id FROM agents WHERE last_seen IS NULL))", (agent_id, utcnow().isoformat()))
            self._db.execute("INSERT INTO pairings(code_hash, agent_id, expires_at) VALUES (?,?,?)",
                             (_hash(code), agent_id, expires_at.isoformat()))

    def take_pairing(self, code: str) -> str | None:
        """Single use. Returns the agent id, or None if the code is unknown or expired."""
        with self._lock, self._db:
            r = self._db.execute("SELECT agent_id, expires_at FROM pairings WHERE code_hash=?", (_hash(code),)).fetchone()
            self._db.execute("DELETE FROM pairings WHERE code_hash=?", (_hash(code),))
        if not r or datetime.fromisoformat(r["expires_at"]) <= utcnow():
            return None
        return r["agent_id"]

    def pending_pairing(self, agent_id: str) -> datetime | None:
        r = self._db.execute("SELECT expires_at FROM pairings WHERE agent_id=?", (agent_id,)).fetchone()
        return datetime.fromisoformat(r["expires_at"]) if r else None

    def oauth_status(self, agent_id: str) -> dict[str, Any]:
        """Whether a connected app (e.g. ChatGPT) holds a usable sign-in for this agent."""
        now = utcnow().isoformat()
        rows = self._db.execute("SELECT kind, MAX(expires_at) AS until FROM oauth_tokens WHERE agent_id=? GROUP BY kind",
                                (agent_id,)).fetchall()
        latest = {r["kind"]: r["until"] for r in rows}
        return {"ever": bool(latest), "access_valid": bool(latest.get("access") and latest["access"] > now),
                "refresh_valid": bool(latest.get("refresh") and latest["refresh"] > now)}

    # ------------------------------------------------------ check-in cursors
    def get_cursor(self, agent_id: str) -> int:
        r = self._db.execute("SELECT seq FROM agent_cursors WHERE agent_id=?", (agent_id,)).fetchone()
        return int(r["seq"]) if r else 0

    def set_cursor(self, agent_id: str, seq: int) -> None:
        with self._lock, self._db:
            self._db.execute("INSERT INTO agent_cursors(agent_id, seq) VALUES (?,?) "
                             "ON CONFLICT(agent_id) DO UPDATE SET seq=MAX(seq, excluded.seq)", (agent_id, seq))

    # ---------------------------------------------------------------- OAuth
    def oauth_add_client(self, data: dict[str, Any], secret: str | None) -> str:
        client_id = "amc_" + uuid.uuid4().hex[:16]
        with self._lock, self._db:
            self._db.execute("INSERT INTO oauth_clients(client_id, secret_hash, data, created_at) VALUES (?,?,?,?)",
                             (client_id, _hash(secret) if secret else None, json.dumps(data), utcnow().isoformat()))
        return client_id

    def oauth_client(self, client_id: str) -> dict[str, Any] | None:
        r = self._db.execute("SELECT * FROM oauth_clients WHERE client_id=?", (client_id,)).fetchone()
        if not r:
            return None
        return {**json.loads(r["data"]), "client_id": r["client_id"], "has_secret": bool(r["secret_hash"]),
                "_secret_hash": r["secret_hash"]}

    def oauth_check_secret(self, client: dict[str, Any], secret: str | None) -> bool:
        if not client["_secret_hash"]:
            return True  # public client (PKCE only)
        return bool(secret) and secrets.compare_digest(_hash(secret), client["_secret_hash"])  # type: ignore[arg-type]

    def oauth_save_code(self, code: str, data: dict[str, Any], expires_at: datetime) -> None:
        """Also sweeps expired codes, so consents the app never exchanged don't pile up."""
        with self._lock, self._db:
            self._db.execute("DELETE FROM oauth_codes WHERE expires_at < ?", (utcnow().isoformat(),))
            self._db.execute("INSERT INTO oauth_codes(code_hash, data, expires_at) VALUES (?,?,?)",
                             (_hash(code), json.dumps(data), expires_at.isoformat()))

    def oauth_take_code(self, code: str) -> dict[str, Any] | None:
        """Single use: the code is deleted whether or not it has expired."""
        with self._lock, self._db:
            r = self._db.execute("SELECT data, expires_at FROM oauth_codes WHERE code_hash=?", (_hash(code),)).fetchone()
            self._db.execute("DELETE FROM oauth_codes WHERE code_hash=? OR expires_at < ?",
                             (_hash(code), utcnow().isoformat()))
        if not r or datetime.fromisoformat(r["expires_at"]) <= utcnow():
            return None
        return json.loads(r["data"])

    def oauth_save_token(self, token: str, kind: str, client_id: str, agent_id: str, scope: str,
                         expires_at: datetime) -> None:
        with self._lock, self._db:
            self._db.execute("INSERT INTO oauth_tokens(token_hash, kind, client_id, agent_id, scope, expires_at) "
                             "VALUES (?,?,?,?,?,?)", (_hash(token), kind, client_id, agent_id, scope, expires_at.isoformat()))
            # Each refresh issues a new access token, so expired ones would pile up forever. Drop them,
            # but keep the newest row of this kind so oauth_status() still knows the agent signed in once.
            self._db.execute("DELETE FROM oauth_tokens WHERE agent_id=? AND kind=? AND expires_at <= ? AND token_hash <> "
                             "(SELECT token_hash FROM oauth_tokens WHERE agent_id=? AND kind=? ORDER BY expires_at DESC LIMIT 1)",
                             (agent_id, kind, utcnow().isoformat(), agent_id, kind))

    def oauth_take_refresh(self, token: str, client_id: str) -> dict[str, Any] | None:
        """Refresh tokens rotate: using one deletes it."""
        with self._lock, self._db:
            r = self._db.execute("SELECT * FROM oauth_tokens WHERE token_hash=? AND kind='refresh' AND client_id=?",
                                 (_hash(token), client_id)).fetchone()
            if r:
                self._db.execute("DELETE FROM oauth_tokens WHERE token_hash=?", (_hash(token),))
        if not r or datetime.fromisoformat(r["expires_at"]) <= utcnow():
            return None
        return {"agent_id": r["agent_id"], "scope": r["scope"]}

    def oauth_revoke(self, token: str, client_id: str) -> bool:
        """Revoke a token, but only for the app it was issued to (RFC 7009 section 2.1).

        False, with nothing deleted, when the token belongs to another app. An unknown token is nothing to revoke
        and counts as done (section 2.2 answers 200 for invalid tokens).
        """
        with self._lock, self._db:
            r = self._db.execute("SELECT client_id FROM oauth_tokens WHERE token_hash=?", (_hash(token),)).fetchone()
            if r and r["client_id"] != client_id:
                return False
            self._db.execute("DELETE FROM oauth_tokens WHERE token_hash=? AND client_id=?", (_hash(token), client_id))
        return True

    def touch(self, agent_id: str) -> None:
        with self._lock, self._db:
            self._db.execute("UPDATE agents SET last_seen=? WHERE id=?", (utcnow().isoformat(), agent_id))

    def set_agent_paused(self, agent_id: str, paused: bool) -> None:
        with self._lock, self._db:
            self._db.execute("UPDATE agents SET paused=? WHERE id=?", (int(paused), agent_id))

    def list_agents(self, capability: str | None = None) -> list[AgentRecord]:
        if capability:
            rows = self._db.execute(
                "SELECT a.* FROM agents a JOIN capabilities c ON c.agent_id=a.id WHERE c.capability=? ORDER BY a.name",
                (capability,),
            ).fetchall()
        else:
            rows = self._db.execute("SELECT * FROM agents ORDER BY name").fetchall()
        return [self._agent_from_row(r) for r in rows]

    def capabilities_of(self, agent_id: str) -> list[str]:
        return [r[0] for r in self._db.execute("SELECT capability FROM capabilities WHERE agent_id=?", (agent_id,))]

    # ------------------------------------------------------------ threads
    def create_thread(self, *, subject: str, creator: str, capability: str | None,
                      budget_usd: float | None, deadline: datetime | None) -> Thread:
        now = utcnow()
        t = Thread(
            id="thr_" + uuid.uuid4().hex[:12], subject=subject, state=ThreadState.open,
            creator=creator, capability=capability, participants=[creator],
            budget_usd=budget_usd, created_at=now, updated_at=now, deadline=deadline,
        )
        with self._lock, self._db:
            self._db.execute("INSERT INTO threads(id, data, updated_at) VALUES (?,?,?)",
                             (t.id, t.model_dump_json(), now.isoformat()))
            self._db.execute("INSERT OR IGNORE INTO participants VALUES (?,?)", (t.id, creator))
        return t

    def get_thread(self, thread_id: str) -> Thread | None:
        r = self._db.execute("SELECT data FROM threads WHERE id=?", (thread_id,)).fetchone()
        return Thread.model_validate_json(r[0]) if r else None

    def save_thread(self, t: Thread) -> Thread:
        t.updated_at = utcnow()
        with self._lock, self._db:
            self._db.execute("UPDATE threads SET data=?, updated_at=? WHERE id=?",
                             (t.model_dump_json(), t.updated_at.isoformat(), t.id))
        return t

    def add_participant(self, t: Thread, agent_id: str) -> Thread:
        if agent_id not in t.participants:
            t.participants.append(agent_id)
            with self._lock, self._db:
                self._db.execute("INSERT OR IGNORE INTO participants VALUES (?,?)", (t.id, agent_id))
            self.save_thread(t)
        return t

    def list_threads(self, limit: int = 100) -> list[Thread]:
        rows = self._db.execute("SELECT data FROM threads ORDER BY updated_at DESC LIMIT ?", (limit,)).fetchall()
        return [Thread.model_validate_json(r[0]) for r in rows]

    def threads_in_states_newest_first(self, states: Iterable[str]) -> list[Thread]:
        """Every thread in these states, most recently changed first, with no cap (for lists that must be complete)."""
        states = tuple(states)
        if not states:
            return []
        rows = self._db.execute(
            f"SELECT data FROM threads WHERE json_extract(data, '$.state') IN ({','.join('?' * len(states))}) "
            "ORDER BY updated_at DESC, id", states).fetchall()
        return [Thread.model_validate_json(r[0]) for r in rows]

    # ----------------------------------------------------------- messages
    def find_idempotent(self, sender: str, key: str) -> Envelope | None:
        r = self._db.execute("SELECT seq, data FROM messages WHERE sender=? AND idem_key=?", (sender, key)).fetchone()
        return self._env(r) if r else None

    def append(self, env_in: EnvelopeIn, *, thread_id: str, sender: str, sender_kind: str,
               verified: bool = False, signer: Any = None, to_agent_id: str | None = None) -> Envelope:
        data: dict[str, Any] = env_in.model_dump(mode="json")
        data.update(thread_id=thread_id, sender=sender, sender_kind=sender_kind,
                    created_at=utcnow().isoformat(), verified=verified)
        # An empty key is no key: the bus only looks up non-empty keys, so storing "" would make the sender's
        # second message with an empty key fail on UNIQUE(sender, idem_key) instead of being sent.
        idem_key = env_in.idempotency_key or None
        with self._lock, self._db:
            cur = self._db.execute(
                "INSERT INTO messages(thread_id, sender, to_agent, to_capability, idem_key, data) VALUES (?,?,?,?,?,?)",
                (thread_id, sender, to_agent_id or env_in.to.agent, env_in.to.capability, idem_key, json.dumps(data)),
            )
            seq = cur.lastrowid
            env = Envelope(**data, seq=seq)
            if signer is not None:
                env.server_sig = signer.sign(env)
                self._db.execute("UPDATE messages SET data=? WHERE seq=?",
                                 (json.dumps(env.model_dump(mode="json", exclude={"seq"})), seq))
            self.last_seq = max(self.last_seq, seq or 0)
        return env

    def max_seq(self) -> int:
        r = self._db.execute("SELECT COALESCE(MAX(seq), 0) FROM messages").fetchone()
        return int(r[0])

    @staticmethod
    def _env(r: sqlite3.Row | tuple) -> Envelope:
        seq, data = r[0], r[1]
        return Envelope(**json.loads(data), seq=seq)

    def thread_messages(self, thread_id: str, after: int = 0, limit: int = 500) -> list[Envelope]:
        after, limit = _sql_int(after), _sql_int(limit)
        rows = self._db.execute(
            "SELECT seq, data FROM messages WHERE thread_id=? AND seq>? ORDER BY seq LIMIT ?",
            (thread_id, after, limit),
        ).fetchall()
        return [self._env(r) for r in rows]

    def get_message(self, seq: int) -> Envelope | None:
        r = self._db.execute("SELECT seq, data FROM messages WHERE seq=?", (seq,)).fetchone()
        return self._env(r) if r else None

    def last_messages(self, thread_id: str, n: int) -> list[Envelope]:
        rows = self._db.execute(
            "SELECT seq, data FROM messages WHERE thread_id=? ORDER BY seq DESC LIMIT ?", (thread_id, n)
        ).fetchall()
        return [self._env(r) for r in reversed(rows)]

    def iter_thread(self, thread_id: str, page: int = 500) -> Iterator[Envelope]:
        """Every message in a thread, oldest first, read `page` rows at a time.

        For readers that need the whole thread (totals, every result): a single
        `thread_messages` call stops at its limit and silently drops the rest."""
        after = 0
        while True:
            batch = self.thread_messages(thread_id, after, page)
            yield from batch
            if len(batch) < page:
                return
            after = batch[-1].seq

    def iter_thread_newest_first(self, thread_id: str, page: int = 500) -> Iterator[Envelope]:
        """A thread's messages, newest first, read `page` rows at a time.

        For "the latest message of some kind": stop at the first match instead of
        reading the thread from its start, which misses anything past the limit."""
        before: int | None = None
        while True:
            rows = self._db.execute(
                "SELECT seq, data FROM messages WHERE thread_id=? AND (? IS NULL OR seq<?) ORDER BY seq DESC LIMIT ?",
                (thread_id, before, before, page),
            ).fetchall()
            for r in rows:
                yield self._env(r)
            if len(rows) < page:
                return
            before = rows[-1][0]

    def inbox(self, agent_id: str, after: int, limit: int = 100) -> list[Envelope]:
        """Messages for this agent: addressed to it, to one of its capabilities
        (while the thread is unclaimed or claimed by it), or posted into a
        thread it participates in. Its own messages are excluded."""
        after, limit = _sql_int(after), _sql_int(limit)
        caps = self.capabilities_of(agent_id)
        cap_clause = f" OR m.to_capability IN ({','.join('?' * len(caps))})" if caps else ""
        sql = f"""
            SELECT m.seq, m.data FROM messages m
            WHERE m.sender != ?
              AND (m.to_agent = ?{cap_clause}
                   OR m.thread_id IN (SELECT thread_id FROM participants WHERE agent_id = ?))
              AND m.seq > ?
            ORDER BY m.seq LIMIT ?
            """
        # Broadcasts someone else took are dropped below, after the LIMIT. Keep reading
        # pages until `limit` messages are kept or the rows run out: one page of taken
        # broadcasts must not read as "nothing new", or every cursor (inbox polling,
        # check-in, SSE) stops in front of it and never sees what comes after.
        page = max(limit, 200)
        taken: dict[str, bool] = {}
        out: list[Envelope] = []
        while len(out) < limit:
            rows = self._db.execute(sql, [agent_id, agent_id, *caps, agent_id, after, page]).fetchall()
            for r in rows:
                env = self._env(r)
                if env.to.capability and env.to.agent is None and self._taken_by_other(env.thread_id, agent_id, taken):
                    continue
                out.append(env)
                if len(out) >= limit:
                    break
            if len(rows) < page:
                break
            after = rows[-1][0]
        return out

    def _taken_by_other(self, thread_id: str, agent_id: str, cache: dict[str, bool]) -> bool:
        """Capability broadcasts stop going to others once someone else owns the thread."""
        if thread_id not in cache:
            t = self.get_thread(thread_id)
            taken_by = t.owner or t.assigned_to if t else None
            cache[thread_id] = bool(t and taken_by and taken_by != agent_id and agent_id not in t.participants)
        return cache[thread_id]

    def messages_since(self, after: int, limit: int = 200) -> Iterable[Envelope]:
        after, limit = _sql_int(after), _sql_int(limit)
        rows = self._db.execute("SELECT seq, data FROM messages WHERE seq>? ORDER BY seq LIMIT ?", (after, limit)).fetchall()
        return [self._env(r) for r in rows]

    # ------------------------------------------------------------- memory
    def _mem(self, r: sqlite3.Row) -> MemoryItem:
        item = MemoryItem.model_validate_json(r["data"])
        grants = self._db.execute("SELECT kind, target FROM memory_grants WHERE memory_id=? ORDER BY target",
                                  (item.id,)).fetchall()
        item.shared_with = [g[1] for g in grants if g[0] == "agent"]
        item.threads = [g[1] for g in grants if g[0] == "thread"]
        return item

    def get_memory(self, memory_id: str) -> MemoryItem | None:
        r = self._db.execute("SELECT * FROM memory WHERE id=?", (memory_id,)).fetchone()
        return self._mem(r) if r else None

    def memory_by_key(self, owner: str, key: str) -> MemoryItem | None:
        r = self._db.execute("SELECT * FROM memory WHERE owner=? AND key=?", (owner, key)).fetchone()
        return self._mem(r) if r else None

    def count_memory(self, owner: str) -> int:
        return int(self._db.execute("SELECT COUNT(*) FROM memory WHERE owner=? AND deleted=0", (owner,)).fetchone()[0])

    def save_memory(self, item: MemoryItem) -> MemoryItem:
        """Insert or replace, bump the global revision, and rewrite grants."""
        with self._lock, self._db:
            rev = int(self._db.execute("SELECT COALESCE(MAX(rev), 0) + 1 FROM memory").fetchone()[0])
            item.rev = rev
            data = item.model_dump_json(exclude={"shared_with", "threads"})
            self._db.execute(
                "INSERT INTO memory(id, owner, key, visibility, rev, deleted, data) VALUES (?,?,?,?,?,?,?) "
                "ON CONFLICT(id) DO UPDATE SET visibility=excluded.visibility, rev=excluded.rev, "
                "deleted=excluded.deleted, data=excluded.data",
                (item.id, item.owner, item.key, item.visibility.value, rev, int(item.deleted), data),
            )
            self._db.execute("DELETE FROM memory_grants WHERE memory_id=?", (item.id,))
            self._db.executemany("INSERT OR IGNORE INTO memory_grants VALUES (?,?,?)",
                                 [(item.id, "agent", a) for a in item.shared_with]
                                 + [(item.id, "thread", t) for t in item.threads])
        return item

    def visible_memory(self, reader: str | None, *, q: str | None = None, tag: str | None = None,
                       visibility: str | None = None, owner: str | None = None, thread_id: str | None = None,
                       since: int | None = None, limit: int = 50) -> list[MemoryItem]:
        """Items `reader` may read (reader=None is the observer: everything).
        Deleted items only appear as tombstones when `since` is given."""
        where, params = [], []
        if reader is not None:
            where.append(
                "(m.owner = ? OR m.visibility = 'public' OR (m.visibility = 'shared' AND m.id IN ("
                " SELECT memory_id FROM memory_grants WHERE (kind='agent' AND target=?)"
                " OR (kind='thread' AND target IN (SELECT thread_id FROM participants WHERE agent_id=?)))))")
            params += [reader, reader, reader]
        if thread_id:
            where.append("m.id IN (SELECT memory_id FROM memory_grants WHERE kind='thread' AND target=?)")
            params.append(thread_id)
        if visibility:
            where.append("m.visibility = ?")
            params.append(visibility)
        if owner:
            where.append("m.owner = ?")
            params.append(owner)
        if since is not None:
            # SQLite integers are signed 64-bit and sqlite3 raises OverflowError past that (a 500 for
            # ?since=<huge>). No rev can exceed the bound, so clamping keeps the answer: nothing newer.
            where.append("m.rev > ?")
            params.append(min(max(since, -(2**63)), 2**63 - 1))
        else:
            where.append("m.deleted = 0")
        if q:
            # A literal substring search: escape % and _ so "50%" or "user_id" match only themselves.
            where.append("(m.key LIKE ? ESCAPE '\\' OR json_extract(m.data, '$.summary') LIKE ? ESCAPE '\\')")
            params += [_like_contains(q)] * 2
        if tag:
            where.append("EXISTS (SELECT 1 FROM json_each(json_extract(m.data, '$.tags')) WHERE value = ?)")
            params.append(tag)
        sql = "SELECT m.* FROM memory m" + (" WHERE " + " AND ".join(where) if where else "")
        sql += " ORDER BY m.rev " + ("ASC" if since is not None else "DESC") + " LIMIT ?"
        limit = min(max(limit, -(2**63)), 2**63 - 1)  # same bound for the page size
        return [self._mem(r) for r in self._db.execute(sql, [*params, limit]).fetchall()]

    def is_participant(self, thread_id: str, agent_id: str) -> bool:
        return self._db.execute("SELECT 1 FROM participants WHERE thread_id=? AND agent_id=?",
                                (thread_id, agent_id)).fetchone() is not None

    # -------------------------------------------------------- agent stats
    def bump_stats(self, agent_id: str, **deltas: float) -> None:
        """Add to an agent's track record (used by the router)."""
        bad = set(deltas) - set(STAT_FIELDS)
        if bad:
            raise ValueError(f"unknown stats: {bad}")
        sets = ", ".join(f"{k} = {k} + ?" for k in deltas)
        with self._lock, self._db:
            self._db.execute("INSERT OR IGNORE INTO agent_stats(agent_id) VALUES (?)", (agent_id,))
            self._db.execute(f"UPDATE agent_stats SET {sets} WHERE agent_id = ?", [*deltas.values(), agent_id])

    def add_spend(self, agent_id: str, day: str, cost_usd: float) -> None:
        """Count what an agent spent toward a day's cost caps: its own row and the all-agents row."""
        with self._lock, self._db:
            self._db.executemany(
                "INSERT INTO spend_daily(account, day, cost_usd) VALUES (?,?,?) "
                "ON CONFLICT(account, day) DO UPDATE SET cost_usd = cost_usd + excluded.cost_usd",
                [(agent_id, day, cost_usd), ("*", day, cost_usd)])

    def spent_on(self, account: str, day: str) -> float:
        """Dollars counted toward a day's caps, to the micro-dollar like balance(): the running SUM of floats
        drifts (0.1 + 0.2 reads 0.30000000000000004), and cap checks should see the total the owner is shown."""
        r = self._db.execute("SELECT cost_usd FROM spend_daily WHERE account=? AND day=?", (account, day)).fetchone()
        return round(float(r[0]), 6) if r else 0.0

    def stats(self, agent_id: str) -> dict[str, float]:
        """An agent's track record. cost_usd is a running float sum, so it is read to the micro-dollar, as
        balance() and threads' spent_usd are, instead of showing drift such as 0.30000000000000004."""
        r = self._db.execute("SELECT * FROM agent_stats WHERE agent_id=?", (agent_id,)).fetchone()
        out = {k: (r[k] if r else 0) for k in STAT_FIELDS}
        out["cost_usd"] = round(float(out["cost_usd"]), 6)
        return out

    def load(self, agent_id: str) -> int:
        """Threads this agent is assigned to or working on right now."""
        r = self._db.execute(
            "SELECT COUNT(*) FROM threads WHERE json_extract(data, '$.state') IN (?,?,?,?) AND "
            "(json_extract(data, '$.owner') = ? OR (json_extract(data, '$.assigned_to') = ? "
            " AND json_extract(data, '$.owner') IS NULL))",
            ("open", *ACTIVE_STATES, agent_id, agent_id),
        ).fetchone()
        return int(r[0])

    def check_in_threads(self, agent_id: str, states: Iterable[str]) -> list[Thread]:
        """Fetch this agent's durable work, not a slice of the global backlog.

        Ownership, assignment, review and bid state live on the persisted thread.
        Filtering before reading results keeps unrelated recent work from hiding
        an older pending claim after the inbox cursor has already advanced.
        """
        states = tuple(states)
        if not states:
            return []
        rows = self._db.execute(
            f"""SELECT data FROM threads
                WHERE json_extract(data, '$.state') IN ({','.join('?' * len(states))})
                  AND (json_extract(data, '$.assigned_to') = ?
                    OR json_extract(data, '$.owner') = ?
                    OR json_extract(data, '$.creator') = ?
                    OR json_extract(data, '$.verification.verifier') = ?
                    OR (json_extract(data, '$.market.status') = 'open'
                        AND EXISTS (SELECT 1 FROM json_each(data, '$.market.invited') WHERE value = ?)))
                ORDER BY updated_at, id""",
            (*states, agent_id, agent_id, agent_id, agent_id, agent_id),
        )
        return [Thread.model_validate_json(row[0]) for row in rows]

    def threads_in_states(self, states: Iterable[str], limit: int | None = None) -> list[Thread]:
        """Threads in these states, longest idle first.

        Every thread by default: the tickers (claim and review timeouts, auction closes, plans, notifications)
        must see all live threads, or a backlog of old idle ones hides newer threads from them for good.
        Pass `limit` only where a capped list is fine, such as a page that shows the oldest few.
        """
        states = list(states)
        sql = (f"SELECT data FROM threads WHERE json_extract(data, '$.state') IN ({','.join('?' * len(states))}) "
               "ORDER BY updated_at, id")
        params: list[Any] = [*states]
        if limit is not None:
            sql += " LIMIT ?"
            params.append(limit)
        rows = self._db.execute(sql, params).fetchall()
        return [Thread.model_validate_json(r[0]) for r in rows]

    # --------------------------------------------------------- reputation
    def reputation(self, agent_id: str, kind: str, role: str = "worker") -> dict[str, Any]:
        r = self._db.execute("SELECT * FROM reputation WHERE agent_id=? AND kind=? AND role=?",
                             (agent_id, kind, role)).fetchone()
        if not r:
            return {"agent_id": agent_id, "kind": kind, "role": role, "alpha": 1.0, "beta": 1.0,
                    **{k: 0 for k in REP_COUNTERS}, "updated_at": None}
        return dict(r)

    def update_reputation(self, agent_id: str, kind: str, role: str, *, good: float = 0.0, bad: float = 0.0,
                          decay: float = 1.0, **counters: float) -> dict[str, Any]:
        """Decay the old evidence toward the neutral prior, then add the new evidence."""
        with self._lock, self._db:
            cur = self.reputation(agent_id, kind, role)
            alpha = 1 + (cur["alpha"] - 1) * decay + good
            beta = 1 + (cur["beta"] - 1) * decay + bad
            vals = {k: cur[k] + counters.get(k, 0) for k in REP_COUNTERS}
            self._db.execute(
                "INSERT INTO reputation(agent_id, kind, role, alpha, beta, tasks, approved, rejected, failed, earned_usd,"
                " updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(agent_id, kind, role) DO UPDATE SET "
                "alpha=excluded.alpha, beta=excluded.beta, tasks=excluded.tasks, approved=excluded.approved, "
                "rejected=excluded.rejected, failed=excluded.failed, earned_usd=excluded.earned_usd, "
                "updated_at=excluded.updated_at",
                (agent_id, kind, role, alpha, beta, *vals.values(), utcnow().isoformat()))
        return self.reputation(agent_id, kind, role)

    def all_reputation(self) -> list[dict[str, Any]]:
        return [dict(r) for r in self._db.execute("SELECT * FROM reputation ORDER BY kind, role").fetchall()]

    # ------------------------------------------------------------- ledger
    def post_ledger(self, entries: list[tuple[str, float, str]], thread_id: str | None) -> None:
        """Entries are (account, delta_usd, memo); written together."""
        now = utcnow().isoformat()
        with self._lock, self._db:
            self._db.executemany("INSERT INTO ledger(at, thread_id, account, delta_usd, memo) VALUES (?,?,?,?,?)",
                                 [(now, thread_id, a, d, m) for a, d, m in entries])

    def ledger(self, account: str | None = None, limit: int = 200) -> list[dict[str, Any]]:
        if account:
            rows = self._db.execute("SELECT * FROM ledger WHERE account=? ORDER BY id DESC LIMIT ?", (account, limit))
        else:
            rows = self._db.execute("SELECT * FROM ledger ORDER BY id DESC LIMIT ?", (limit,))
        return [dict(r) for r in rows.fetchall()]

    def balance(self, account: str) -> float:
        r = self._db.execute("SELECT COALESCE(SUM(delta_usd), 0) FROM ledger WHERE account=?", (account,)).fetchone()
        return round(float(r[0]), 6)

    # ------------------------------------------------------ finished work
    def threads_finished_since(self, since: datetime, limit: int = 10000) -> list[Thread]:
        """Done and failed threads last updated at or after `since` (UTC, as utcnow() gives), newest first.

        Reads finished work in a time window directly, so a large live backlog (which leads
        list_threads, ordered by last update across every state) cannot push it out of the read.
        """
        rows = self._db.execute(
            "SELECT data FROM threads WHERE json_extract(data, '$.state') IN (?, ?) AND updated_at >= ? "
            "ORDER BY updated_at DESC LIMIT ?",
            (ThreadState.done.value, ThreadState.failed.value, since.isoformat(), limit)).fetchall()
        return [Thread.model_validate_json(r[0]) for r in rows]

    # --------------------------------------------------------- deliveries
    def record_delivery(self, row: dict[str, Any]) -> None:
        """One finished job: the estimate the agent gave, and what actually happened.

        Token counts come from agents (bid and card estimates, `tokens_used` on each message) with no upper bound.
        A count too large for SQLite is kept as unknown: failing the write would leave the job unable to finish,
        and its approval would be counted again on every retry."""
        cols = ("thread_id", "agent_id", "kind", "at", "price_usd", "cost_usd", "eta_s", "took_s",
                "tokens_est", "tokens_used", "on_time")
        with self._lock, self._db:
            self._db.execute(f"INSERT OR REPLACE INTO deliveries({', '.join(cols)}) VALUES ({','.join('?' * len(cols))})",
                             [_fits_sqlite(row.get(c)) for c in cols])

    def deliveries(self, agent_id: str | None = None, kind: str | None = None, limit: int = 20) -> list[dict[str, Any]]:
        where, params = [], []
        if agent_id:
            where.append("agent_id = ?")
            params.append(agent_id)
        if kind:
            where.append("kind = ?")
            params.append(kind)
        sql = "SELECT * FROM deliveries" + (" WHERE " + " AND ".join(where) if where else "") + " ORDER BY at DESC LIMIT ?"
        return [dict(r) for r in self._db.execute(sql, [*params, limit]).fetchall()]
