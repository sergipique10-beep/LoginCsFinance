"""OBS-05: contadores diarios agregados (push enviadas y embudo de login)."""
import asyncio

import pytest
from firebase_admin import messaging

import counters
from notifications import service as notifications_service
from stores import CODE_TTL, _auth_codes
from tests.conftest import COUNTER_DB
from tests.test_notifications_service import FakeResult, _fake_fcm

# El fixture autouse sustituye flush; estos tests prueban el original.
_REAL_FLUSH = counters.flush


# ── push_kind: el mismo criterio que resolvePushTarget del front ─────────────

@pytest.mark.parametrize("data, kind", [
    ({"type": "price_alert", "marketHashName": "AK-47 | Redline (FT)"}, "alert"),
    ({"type": "price_alert"}, "home"),
    ({"newsId": "1", "url": "https://store.steampowered.com/news/1"}, "url"),
    ({"url": "http://inseguro"}, "home"),
    ({}, "home"),
])
def test_push_kind_mirrors_the_frontend(data, kind):
    assert counters.push_kind(data) == kind


# ── count / flush: egress acotado ────────────────────────────────────────────

class _FakeRpc:
    def __init__(self, fail=False):
        self.calls, self.fail = [], fail

    def rpc(self, name, params):
        self.calls.append((name, dict(params["p_counts"])))
        return self

    def execute(self):
        if self.fail:
            raise RuntimeError("supabase caído")


def test_count_only_touches_memory_and_skips_zero():
    counters.count("auth_started")
    counters.count("auth_started")
    counters.count("push_failed:alert", 0)
    assert COUNTER_DB == {"auth_started": 2}


def test_flush_sends_everything_in_one_rpc_and_empties_the_buffer(monkeypatch):
    fake = _FakeRpc()
    monkeypatch.setattr(counters, "get_supabase", lambda: fake)
    for _ in range(500):  # una ráfaga (o un bot) sigue siendo UNA llamada
        counters.count("auth_callback_failed")
    counters.count("push_sent:alert", 3)

    asyncio.run(_REAL_FLUSH())

    assert fake.calls == [("increment_daily_counters", {"auth_callback_failed": 500, "push_sent:alert": 3})]
    assert COUNTER_DB == {}


def test_flush_with_nothing_pending_makes_no_call(monkeypatch):
    fake = _FakeRpc()
    monkeypatch.setattr(counters, "get_supabase", lambda: fake)
    asyncio.run(_REAL_FLUSH())
    assert fake.calls == []


def test_failed_flush_keeps_the_numbers_for_the_next_one(monkeypatch):
    monkeypatch.setattr(counters, "get_supabase", lambda: _FakeRpc(fail=True))
    counters.count("auth_completed", 2)
    asyncio.run(_REAL_FLUSH())  # no lanza
    assert COUNTER_DB == {"auth_completed": 2}


# ── envío de push ─────────────────────────────────────────────────────────────

def test_send_counts_sent_and_failed_by_kind(monkeypatch):
    _fake_fcm(monkeypatch, [FakeResult(True), FakeResult(True), FakeResult(False, messaging.UnregisteredError("x"))])
    monkeypatch.setattr(notifications_service.repo, "delete_device_tokens", lambda t: asyncio.sleep(0))
    data = {"type": "price_alert", "marketHashName": "AK-47 | Redline (FT)"}

    asyncio.run(notifications_service.send_to_tokens(["a", "b", "c"], "t", "b", data))

    assert COUNTER_DB == {"push_sent:alert": 2, "push_failed:alert": 1}


# ── embudo de login ───────────────────────────────────────────────────────────

def test_login_start_is_counted(client):
    resp = client.get("/auth/steam", params={"platform": "web"}, follow_redirects=False)
    assert resp.status_code in (302, 307)
    assert COUNTER_DB == {"auth_started": 1}


def test_failed_callback_is_counted(client):
    assert client.get("/auth/steam/callback", params={"nonce": "falso"}).status_code == 400
    assert COUNTER_DB == {"auth_callback_failed": 1}


def test_token_exchange_counts_completed_and_failed(client):
    _auth_codes["bueno"] = ("76561198000000000", __import__("time").monotonic() + CODE_TTL)
    assert client.post("/auth/token", json={"code": "bueno"}).status_code == 200
    assert client.post("/auth/token", json={"code": "bueno"}).status_code == 400
    assert COUNTER_DB == {"auth_completed": 1, "auth_token_failed": 1}
