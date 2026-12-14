"""OBS-05: contadores diarios agregados (push enviadas y embudo de login)."""
import asyncio

import pytest
from firebase_admin import messaging

import counters
from notifications import service as notifications_service
from stores import CODE_TTL, _auth_codes
from tests.conftest import COUNTER_DB
from tests.test_notifications_service import FakeResult, _fake_fcm

# Los fixtures autouse sustituyen increment/count; estos tests prueban los originales.
_REAL_INCREMENT = counters.increment
_REAL_COUNT = counters.count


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


# ── increment / count ─────────────────────────────────────────────────────────

class _FakeRpc:
    def __init__(self, fail=False):
        self.calls, self.fail = [], fail

    def rpc(self, name, params):
        self.calls.append((name, params))
        return self

    def execute(self):
        if self.fail:
            raise RuntimeError("supabase caído")


def test_increment_calls_the_atomic_rpc(monkeypatch):
    fake = _FakeRpc()
    monkeypatch.setattr(counters, "get_supabase", lambda: fake)
    asyncio.run(_REAL_INCREMENT("auth_started"))
    assert fake.calls == [("increment_daily_counter", {"p_metric": "auth_started", "p_by": 1})]


def test_increment_skips_zero(monkeypatch):
    fake = _FakeRpc()
    monkeypatch.setattr(counters, "get_supabase", lambda: fake)
    asyncio.run(_REAL_INCREMENT("push_failed:alert", 0))
    assert fake.calls == []


def test_increment_never_raises(monkeypatch):
    monkeypatch.setattr(counters, "get_supabase", lambda: _FakeRpc(fail=True))
    asyncio.run(_REAL_INCREMENT("auth_started"))  # no lanza: un contador no tumba el login


def test_count_runs_in_background(monkeypatch):
    fake = _FakeRpc()
    monkeypatch.setattr(counters, "get_supabase", lambda: fake)
    monkeypatch.setattr(counters, "increment", _REAL_INCREMENT)

    async def _go():
        _REAL_COUNT("auth_completed")
        assert fake.calls == []  # la petición no espera al contador
        while counters._pending:
            await asyncio.sleep(0.01)

    asyncio.run(_go())
    assert fake.calls == [("increment_daily_counter", {"p_metric": "auth_completed", "p_by": 1})]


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
