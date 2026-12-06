"""Restart regression for durable cloud assignment discovery."""

from fastapi.testclient import TestClient

from agentsmessenger import Bus, Client, Store
from agentsmessenger.router import RouterConfig
from agentsmessenger.server import create_app


def test_lost_checkin_and_claim_responses_recover_from_sqlite(tmp_path):
    path = str(tmp_path / "messenger.db")

    def start():
        bus = Bus(Store(path), router=RouterConfig(verify=False))
        return bus, TestClient(create_app(bus, observer_token="observer-test", tick_seconds=0))

    bus, http = start()
    with http:
        asker = Client(http=http, token="observer-test")
        asker.register("asker", [])
        worker = Client(http=http, token="observer-test")
        worker.register("cloud-worker", ["research"], pickup_window_s=3600)
        for i in range(1001):
            bus.store.create_thread(subject=f"unrelated {i}", creator="human", capability=None,
                                    budget_usd=None, deadline=None)
        tid = asker.request("research", {"question": "fixture"}, subject="old task")["thread_id"]
        # Model the caller losing the response after the server advanced its cursor.
        assert worker.check_in()["todo"]["to_claim"][0]["thread_id"] == tid

    restarted, fresh_http = start()
    with fresh_http:
        recovered = Client(http=fresh_http, token=worker.token)
        check = recovered.check_in()
        assert check["new"] == []
        assert [row["thread_id"] for row in check["todo"]["to_claim"]] == [tid]
        recovered.claim(tid)  # This response is lost as well.

    _, final_http = start()
    with final_http:
        worker_again = Client(http=final_http, token=worker.token)
        assert worker_again.check_in()["todo"]["working"][0]["thread_id"] == tid
        assert worker_again.claim(tid)["owner"] == worker_again.me()["id"]
        notes = restarted.store.thread_messages(tid)
        assert sum(note.payload.get("event") == "claimed" for note in notes) == 1
