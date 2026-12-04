"""COST-06 · B6 (D5): con PRICE_SOURCE=own los cinco ticks de precio de Render responden 410
(el worker del VPS los sustituye) y no tocan steamwebapi; el resto de /internal/* sigue igual."""
from unittest.mock import AsyncMock

import pytest

import settings
from alerts import router as alerts_router
from notifications import router as notif_router
from rag import router as rag_router
from steam.routes import market as market_routes
from steam.services import cap_history_service, rankings_service

CAP = {"X-Cap-Token": "secret123"}
TICKS_DE_PRECIO = [
    ("/internal/cap-tick", CAP),
    ("/internal/trending-tick", CAP),
    ("/internal/enrich-tick", CAP),
    ("/internal/movers-tick", CAP),
    ("/internal/price-tick", {"X-Price-Tick-Token": "secret123"}),
]


@pytest.fixture
def own(monkeypatch):
    monkeypatch.setattr(settings, "PRICE_SOURCE", "own")
    monkeypatch.setattr(market_routes, "CAP_TICK_TOKEN", "secret123")
    monkeypatch.setattr(market_routes, "PRICE_TICK_TOKEN", "secret123")
    services = {
        "cap": AsyncMock(), "trending": AsyncMock(), "enrich": AsyncMock(),
        "movers": AsyncMock(), "price": AsyncMock(),
    }
    monkeypatch.setattr(cap_history_service, "capture_cap_snapshot", services["cap"])
    monkeypatch.setattr(rankings_service, "capture_trending", services["trending"])
    monkeypatch.setattr(rankings_service, "enrich_trending", services["enrich"])
    monkeypatch.setattr(rankings_service, "capture_movers", services["movers"])
    monkeypatch.setattr(market_routes, "price_capture_run", services["price"])
    return services


@pytest.mark.parametrize("path,headers", TICKS_DE_PRECIO)
def test_own_ticks_de_precio_dan_410(client, own, path, headers):
    resp = client.post(path, headers=headers)

    assert resp.status_code == 410
    for svc in own.values():
        svc.assert_not_awaited()


@pytest.mark.parametrize("path,headers", TICKS_DE_PRECIO)
def test_own_sin_token_sigue_dando_401(client, own, path, headers):
    # El 410 no se enseña a quien no se autentica: no revela el modo.
    assert client.post(path).status_code == 401


def test_own_ticks_que_no_son_de_precio_siguen_en_200(client, own, monkeypatch):
    monkeypatch.setattr(alerts_router, "ALERTS_TICK_TOKEN", "t")
    monkeypatch.setattr(alerts_router.service, "evaluate_alerts", AsyncMock(return_value={"ok": 1}))
    monkeypatch.setattr(notif_router, "NEWS_TICK_TOKEN", "t")
    monkeypatch.setattr(notif_router.service, "check_and_notify_new_news", AsyncMock(return_value={"ok": 1}))
    monkeypatch.setattr(notif_router, "BROADCAST_TOKEN", "t")
    monkeypatch.setattr(notif_router.service, "send_broadcast", AsyncMock(return_value={"ok": 1}))
    monkeypatch.setattr(rag_router, "RAG_INGEST_TOKEN", "t")
    monkeypatch.setattr(rag_router, "ingest", AsyncMock(return_value={"ok": 1}))

    assert client.post("/internal/alerts-tick", headers={"X-Alerts-Tick-Token": "t"}).status_code == 200
    assert client.post("/internal/news-tick", headers={"X-News-Tick-Token": "t"}).status_code == 200
    assert client.post("/internal/broadcast", headers={"X-Broadcast-Token": "t"},
                       json={"title": "a", "body": "b"}).status_code == 200
    assert client.post("/internal/rag-ingest", headers={"X-Rag-Ingest-Token": "t"}).status_code == 200


def test_steamwebapi_ticks_siguen_vivos(client, own, monkeypatch):
    monkeypatch.setattr(settings, "PRICE_SOURCE", "steamwebapi")
    own["movers"].return_value = {"hot": 0}

    assert client.post("/internal/movers-tick", headers=CAP).status_code == 200
    own["movers"].assert_awaited_once()
