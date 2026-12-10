"""COST-06 · B4: histórico, `buffPrice`, mercados válidos y providers con PRICE_SOURCE=own."""
import pytest

import settings
from steam import own_source_repo, price_history_repo
from steam.cache.history_cache import _item_history_cache
from steam.cache.market_cache import _market_lookup_cache
from steam.services import pricing_service, providers_service

NAME = "AK-47 | Redline (Field-Tested)"


@pytest.fixture(autouse=True)
def own(monkeypatch):
    monkeypatch.setattr(settings, "PRICE_SOURCE", "own")
    _item_history_cache.clear()
    _market_lookup_cache.clear()

    async def no_register(names, source):
        pass
    monkeypatch.setattr(price_history_repo, "register_seen", no_register)
    return monkeypatch


async def test_own_history_ignora_market_e_interval(own):
    calls = []

    async def since(name, iso):
        calls.append((name, iso))
        return [{"date": "2026-12-01", "price": 30.0, "volume": 0}]
    own.setattr(price_history_repo, "fetch_prices_since", since)
    a = await pricing_service.get_item_history(None, NAME, "10", "buff", 35, limiter_timeout=1)
    b = await pricing_service.get_item_history(None, NAME, "60", "csfloat", 35, limiter_timeout=1)
    assert a.data == b.data == [{"date": "2026-12-01", "price": 30.0, "volume": 0}]
    assert len(calls) == 1   # la segunda sale de la caché: market e interval no entran en la clave


@pytest.mark.parametrize("points, expected", [([], [([NAME], "viewed")]),
                                              ([{"date": "2026-12-01", "price": 1.0, "volume": 0}], [])])
async def test_own_history_sin_serie_registra_la_skin(own, points, expected):
    calls = []

    async def since(name, iso):
        return points

    async def register(names, source):
        calls.append((names, source))
    own.setattr(price_history_repo, "fetch_prices_since", since)
    own.setattr(price_history_repo, "register_seen", register)
    await pricing_service.get_item_history(None, NAME, "10", None, 365, limiter_timeout=1)
    assert calls == expected


async def test_own_history_rango_por_days(own):
    got = {}

    async def since(name, iso):
        got[name] = iso
        return []
    own.setattr(price_history_repo, "fetch_prices_since", since)
    await pricing_service.get_item_history(None, "a", "10", None, 7, limiter_timeout=1)
    await pricing_service.get_item_history(None, "b", "10", None, 9999, limiter_timeout=1)   # tope de 365
    await pricing_service.fetch_history_for_item(None, "c")                                  # 35 días
    from datetime import date, timedelta
    hoy = date.fromisoformat(got["a"]) + timedelta(days=7)
    assert date.fromisoformat(got["b"]) == hoy - timedelta(days=365)
    assert date.fromisoformat(got["c"]) == hoy - timedelta(days=35)


def test_own_market_prices_400_fuera_de_own_markets(client):
    assert client.get("/market/prices?market=csfloat&name=x").status_code == 400
    assert client.get("/market/prices?market=dmarket&name=x").status_code == 400


async def test_own_providers_estatico(own):
    async def boom(*a, **k):
        raise AssertionError("steamwebapi llamada en modo own")
    own.setattr(providers_service.steam_client, "info_markets", boom)
    data = (await providers_service.fetch_market_providers(None)).data
    assert [p["id"] for p in data] == ["skinport", "csgotm", "buff"]
    assert data[2]["logoUrl"] == "https://buff.163.com/favicon.ico"


async def test_own_enrich_market_prices_una_query_por_lote(own):
    calls = []

    async def rows(names):
        calls.append(list(names))
        return {"A": {"prices": [{"market": "buff", "price": 9.5}, {"market": "skinport", "price": 11.0}]},
                "B": {"prices": []}}
    own.setattr(own_source_repo, "market_rows", rows)
    items = [{"name": "A"}, {"name": "B"}, {"name": "C"}, {"name": "A"}]
    out = await pricing_service.enrich_market_prices(None, items)
    assert [(i["buffPrice"], i["csfloatPrice"]) for i in out] == [(9.5, None), (None, None), (None, None), (9.5, None)]
    assert calls == [["A", "B", "C"]]
    await pricing_service.enrich_market_prices(None, [{"name": "A"}])   # caché de 5 min: sin query
    assert len(calls) == 1


async def test_own_enrich_prices_devuelve_la_lista_sin_cambios(own):
    items = [{"name": "A", "priceDelta7d": 1.0}]
    assert await pricing_service.enrich_prices(None, items) is items
