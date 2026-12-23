"""Expired OAuth tokens are pruned when a new one is saved, and oauth_status() reads them through an index."""
import sqlite3
from contextlib import closing
from datetime import timedelta

from agentsmessenger import Store
from agentsmessenger.models import utcnow


def _sql(path, sql, params=(), many=False):
    """Run one statement on its own connection, commit, close, and return all rows."""
    with closing(sqlite3.connect(path)) as db:
        with db:  # commits the statement
            cur = db.executemany(sql, params) if many else db.execute(sql, params)
            return cur.fetchall()


def _rows(path, agent_id, kind):
    return _sql(path, "SELECT COUNT(*) FROM oauth_tokens WHERE agent_id=? AND kind=?", (agent_id, kind))[0][0]


def _refresh_cycles(store, agent_id, n):
    """Mimic n token refreshes that each left an access token behind which has since expired."""
    now = utcnow()
    for i in range(n):
        store.oauth_save_token(f"amo_old{agent_id}{i}", "access", "amc_test", agent_id, "", now - timedelta(hours=n - i))


def test_refreshes_do_not_pile_up_expired_access_tokens(tmp_path):
    path = str(tmp_path / "am.db")
    store = Store(path)
    _refresh_cycles(store, "agt_a", 30)
    store.oauth_save_token("amo_fresh", "access", "amc_test", "agt_a", "", utcnow() + timedelta(hours=24))
    assert _rows(path, "agt_a", "access") == 1
    # the one row left is the fresh token
    assert _sql(path, "SELECT COUNT(*) FROM oauth_tokens WHERE expires_at > ?", (utcnow().isoformat(),))[0][0] == 1


def test_expired_sign_in_is_still_remembered(tmp_path):
    path = str(tmp_path / "am.db")
    store = Store(path)
    _refresh_cycles(store, "agt_a", 5)
    store.oauth_save_token("amr_old", "refresh", "amc_test", "agt_a", "", utcnow() - timedelta(days=1))
    assert _rows(path, "agt_a", "access") == 1
    assert _rows(path, "agt_a", "refresh") == 1
    assert store.oauth_status("agt_a") == {"ever": True, "access_valid": False, "refresh_valid": False}


def test_prune_leaves_valid_tokens_and_other_agents_alone(tmp_path):
    path = str(tmp_path / "am.db")
    store = Store(path)
    # another agent's expired rows, written straight to the table so no save prunes them first
    _sql(path, "INSERT INTO oauth_tokens(token_hash, kind, client_id, agent_id, expires_at) VALUES (?,?,?,?,?)",
         [(f"h{i}", "access", "amc_test", "agt_b", (utcnow() - timedelta(hours=i + 1)).isoformat()) for i in range(4)], many=True)
    later = utcnow() + timedelta(hours=24)
    store.oauth_save_token("amo_one", "access", "amc_one", "agt_a", "", later)
    store.oauth_save_token("amo_two", "access", "amc_two", "agt_a", "", later)
    _refresh_cycles(store, "agt_a", 3)
    assert _rows(path, "agt_a", "access") == 2
    assert _rows(path, "agt_b", "access") == 4
    assert store.oauth_status("agt_a")["access_valid"]


def test_status_lookup_uses_an_index_on_existing_databases(tmp_path):
    path = str(tmp_path / "am.db")
    # a database made before the index existed
    _sql(path, "CREATE TABLE oauth_tokens (token_hash TEXT PRIMARY KEY, kind TEXT NOT NULL, client_id TEXT NOT NULL, "
               "agent_id TEXT NOT NULL, scope TEXT NOT NULL DEFAULT '', expires_at TEXT NOT NULL)")
    Store(path)
    Store(path)  # setting up the schema twice is harmless
    plan = " ".join(r[3] for r in _sql(
        path, "EXPLAIN QUERY PLAN SELECT kind, MAX(expires_at) AS until FROM oauth_tokens WHERE agent_id=? GROUP BY kind", ("agt_a",)))
    assert "SCAN oauth_tokens" not in plan
    assert "ix_oauth_tokens_agent" in plan
