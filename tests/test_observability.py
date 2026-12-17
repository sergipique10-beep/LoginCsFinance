"""OBS-01: Sentry no envía nada sin DSN y, con DSN, ningún secreto sale en un evento.

El caso extremo a extremo monta una app FastAPI mínima con el SDK real y un transporte que
guarda los envelopes en memoria: así se prueba lo que de verdad saldría hacia Sentry, no solo
la función `before_send` aislada."""
import logging

import httpx
import pytest
import sentry_sdk
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from sentry_sdk.transport import Transport

import observability
from steam.errors import UPSTREAM_QUOTA_DETAIL

STEAM_KEY = "CLAVE-STEAMWEBAPI-DE-PRUEBA"
BEARER = "Bearer eyJ-token-de-acceso"
TICK = "token-del-cron-de-prueba"
SID = "76561198000000001"
IP = "203.0.113.7"


class MemoryTransport(Transport):
    def __init__(self, options=None):
        super().__init__(options)
        self.events: list[dict] = []

    def capture_envelope(self, envelope):
        for item in envelope.items:
            if item.type == "event":
                self.events.append(item.payload.json)


@pytest.fixture
def sentry(monkeypatch):
    transport = MemoryTransport()
    real_init = sentry_sdk.init
    monkeypatch.setattr(observability.sentry_sdk, "init", lambda **kw: real_init(transport=transport, **kw))
    assert observability.init_sentry("https://clave@o0.ingest.sentry.io/0") is True
    yield transport
    sentry_sdk.get_client().close()
    sentry_sdk.get_global_scope().set_client(None)


def _app() -> FastAPI:
    app = FastAPI()

    @app.post("/auth/token")
    async def auth_token():
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(200))) as c:
            await c.get(f"https://www.steamwebapi.com/steam/api/item?key={STEAM_KEY}&name=AK")
        raise RuntimeError("fallo en auth")

    @app.post("/internal/alerts-tick")
    async def tick():
        raise RuntimeError("fallo en tick")

    @app.get("/inventory/{steam_id}")
    async def inventory(steam_id: str):
        logging.getLogger("steam").info("ingest steam_id=%s", steam_id)
        logging.getLogger("steam").error("inventario roto steam_id=%s", steam_id)
        raise RuntimeError(f"fallo para {steam_id}")

    @app.get("/gone")
    async def gone():
        raise HTTPException(status_code=404)

    @app.get("/quota")
    async def quota():
        raise HTTPException(status_code=503, detail=UPSTREAM_QUOTA_DETAIL)

    @app.get("/roto")
    async def roto():
        raise HTTPException(status_code=500, detail="roto de verdad")

    return app


def test_sin_dsn_no_inicializa(monkeypatch):
    monkeypatch.delenv("SENTRY_DSN", raising=False)
    monkeypatch.setattr(observability.sentry_sdk, "init", lambda **kw: pytest.fail("init sin DSN"))
    assert observability.init_sentry() is False


def test_evento_sin_secretos(sentry):
    client = TestClient(_app(), raise_server_exceptions=False)
    client.post("/auth/token?code=CODIGO-OPENID", json={"refresh_token": "REFRESH-SECRETO"},
                headers={"Authorization": BEARER, "Cookie": "refresh_token=COOKIE-SECRETA"})
    client.post("/internal/alerts-tick", headers={"X-Alerts-Tick-Token": TICK})
    client.get(f"/inventory/{SID}?sort=precio", headers={"X-Forwarded-For": IP, "User-Agent": "A55"})

    # /inventory da dos eventos: el logger.error y la excepción.
    assert len(sentry.events) == 4
    dump = repr(sentry.events)
    for secreto in (STEAM_KEY, BEARER, TICK, "CODIGO-OPENID", "REFRESH-SECRETO", "COOKIE-SECRETA",
                    SID, IP, "A55", "sort=precio"):
        assert secreto not in dump, secreto
    assert "[steamid]" in dump
    for ev in sentry.events:
        assert set(ev.get("request", {})) <= {"url", "method"}, ev.get("request")
        assert "user" not in ev
        # Sin breadcrumbs de logging: el logger.info con steam_id no viaja.
        assert all(b.get("category") != "steam" for b in ev.get("breadcrumbs", {}).get("values", []))
    auth = sentry.events[0]
    assert auth["environment"] == observability.ENV
    # El breadcrumb de la llamada a steamwebapi se conserva, pero sin la query.
    urls = [b.get("data", {}).get("url") for b in auth.get("breadcrumbs", {}).get("values", [])]
    assert "https://www.steamwebapi.com/steam/api/item" in urls


def test_errores_esperados_no_se_envian(sentry):
    client = TestClient(_app(), raise_server_exceptions=False)
    client.get("/gone")
    client.get("/quota")
    assert sentry.events == []
    client.get("/roto")
    assert len(sentry.events) == 1


@pytest.mark.parametrize("status", sorted(observability.EXPECTED_STATUS))
def test_before_send_descarta_4xx_esperados(status):
    exc = HTTPException(status_code=status)
    assert observability.before_send({}, {"exc_info": (type(exc), exc, None)}) is None


def test_before_send_limpia_sin_sdk():
    """La segunda capa no depende de los defaults del SDK: limpia aunque el evento llegue crudo."""
    event = {
        "request": {"url": "https://api/auth/refresh", "data": {"refresh_token": "x"}, "query_string": "a=1",
                    "cookies": {"refresh_token": "x"},
                    "headers": {"Authorization": "x", "X-News-Tick-Token": "x", "User-Agent": "ok"}},
        "breadcrumbs": [{"data": {"url": "https://h/p?key=x", "http.query": "key=x"}}],
    }
    out = observability.before_send(event, {})
    assert out["request"] == {"url": "https://api/auth/refresh"}
    assert out["breadcrumbs"] == [{"data": {"url": "https://h/p"}}]
    assert observability.before_send({"message": f"x {SID}", "user": {"id": SID}}, {}) == {"message": "x [steamid]"}


def test_sentry_check_con_token_lanza_el_error_de_prueba(client, monkeypatch):
    """El endpoint de verificación en producción falla a propósito, y solo con el token."""
    import main
    monkeypatch.setattr(main, "BROADCAST_TOKEN", "secret123")
    # PERF-25: UnhandledErrorMiddleware la registra (y Sentry la recibe por logging) y responde 500.
    r = client.post("/internal/sentry-check", headers={"X-Broadcast-Token": "secret123"})
    assert r.status_code == 500
