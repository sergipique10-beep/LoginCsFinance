"""CLEAN-15: status y reason de los `Fetched` de `steam/services/{market,rankings}_service.py` ante una
fuente caída, 402, 429 y payload corrupto. El contrato HTTP lo fijan
tests/test_steam_contract_*; aquí se mira lo que ve la ruta antes de traducir."""
import httpx
import pytest

import settings
from steam import own_source_repo
from steam.api import steam_client
from steam.errors import InvalidPayload, QuotaExhausted, RateLimited, SourceTimeout, StorageError, UnexpectedPayload
from steam.services import cap_history_service, market_service, rankings_service
from steam.cache.history_cache import _topmovers_raw_cache
from steam.cache.market_cache import _item_price_cache, _market_index_cache, _market_prices_cache, _search_cache
from tests.test_steam_contract_market import NAME, RAW

TOPMOVERS = {"topmovers": {"gainers": [{"markethashname": "G", "price": 1, "change24h": 5}], "losers": []}}


@pytest.fixture
def http(steam_api):
    import main
    return main.app.state.http_client


# ── rankings ──────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("compute", [rankings_service.compute_movers, rankings_service.compute_trending])
@pytest.mark.parametrize("route, reason", [
    ({"status": 500}, "http_500"), ({"status": 402}, "quota"), ({"status": 429}, "rate_limit"),
    ({"exc": httpx.ReadTimeout("t")}, "timeout"), ({"content": b"<html>"}, "invalid_json"),
    ({"json": {"no": "lista"}}, "unexpected_format"),
])
async def test_rankings_caen_a_topmovers_con_el_motivo(steam_api, http, compute, route, reason):
    steam_api.on("api/items", **route)
    steam_api.on("market-index/cs2", json=TOPMOVERS)
    fetched = await compute(http)
    assert (fetched.status, fetched.reason) == ("partial", reason)
    assert fetched.data


@pytest.mark.parametrize("compute, vacio", [
    (rankings_service.compute_movers, {"hot": [], "cold": []}), (rankings_service.compute_trending, []),
])
async def test_rankings_sin_fuentes(steam_api, http, compute, vacio):
    steam_api.on("api/items", status=500)
    steam_api.on("market-index/cs2", content=b"<html>")
    fetched = await compute(http)
    assert fetched == market_service.Fetched(vacio, "error", "http_500")


async def test_topmovers_fresco_se_reutiliza_y_caducado_no(steam_api, http):
    steam_api.on("market-index/cs2", json=TOPMOVERS)
    assert (await market_service.get_market_index(http, "24h")).status == "ok"
    steam_api.on("api/items", status=500)
    steam_api.on("market-index/cs2", status=500)
    assert (await rankings_service.compute_movers(http)).status == "partial"   # cache fresca
    _topmovers_raw_cache.put("latest", _topmovers_raw_cache.stale("latest"), now=-1e9)
    fetched = await rankings_service.compute_movers(http)
    assert (fetched.status, fetched.reason) == ("error", "topmovers_stale")   # CAL-12


# ── búsqueda, item e índice ───────────────────────────────────────────────────

@pytest.mark.parametrize("fn, cache, key", [
    (market_service.search_market, _search_cache, f"market:{NAME.lower()}"),
    (market_service.get_item_full, _item_price_cache, NAME.lower()),
])
async def test_402_stale_o_sube(steam_api, http, fn, cache, key):
    steam_api.on("api/items", status=402)
    with pytest.raises(QuotaExhausted):
        await fn(http, NAME)
    cache.put(key, [{"name": NAME}] if cache is _search_cache else {"name": NAME}, now=-1e9)
    fetched = await fn(http, NAME)
    assert (fetched.status, fetched.reason) == ("stale", "quota")


@pytest.mark.parametrize("route, exc", [
    ({"status": 429}, RateLimited), ({"exc": httpx.ReadTimeout("t")}, SourceTimeout),
    ({"content": b"<html>"}, InvalidPayload), ({"json": {"no": "lista"}}, UnexpectedPayload),
])
async def test_busqueda_fallos_tipados_sin_cachear(steam_api, http, route, exc):
    steam_api.on("api/items", **route)
    with pytest.raises(exc):
        await market_service.search_market(http, NAME)
    assert not _search_cache


async def test_busqueda_ok_con_namespace(steam_api, http):
    steam_api.on("api/items", json=[RAW])
    fetched = await market_service.search_market(http, NAME)
    assert fetched.status == "ok" and [i["name"] for i in fetched.data] == [NAME]
    assert set(_search_cache) == {f"market:{NAME.lower()}"}   # CAL-11


async def test_indice_402_stale_e_invalid_payload(steam_api, http):
    _market_index_cache.put("24h", {"x": 1}, now=-1e9)
    steam_api.on("market-index/cs2", status=402)
    fetched = await market_service.get_market_index(http, "24h")
    assert (fetched.data, fetched.status, fetched.reason) == ({"x": 1}, "stale", "quota")
    steam_api.on("market-index/cs2", content=b"<html>")
    with pytest.raises(InvalidPayload):
        await market_service.get_market_index(http, "7d")


# ── COST-06 · B3: PRICE_SOURCE=own ────────────────────────────────────────────

OWN_ROW = {"market_hash_name": NAME, "ref_price_usd": 30.0, "volume_24h": 12, "card": {
    "priceDelta7d": -4.2, "image": "https://cdn/x.png", "rarity": "Classified", "rarityColor": "d32ce6"},
    "prices": [{"market": "skinport", "price": 31.0, "listings": 40, "used": True},
               {"market": "skinport_sales", "price": 30.5, "volume": 3, "used": True},
               {"market": "marketcsgo", "price": 29.0, "listings": 5, "used": True},
               {"market": "buff", "price": 28.5, "listings": 90, "used": True}]}
SLAB = {"market_hash_name": "Sticker Slab | X", "ref_price_usd": 5.0, "card": {"itemType": "Sticker Slab"}, "prices": []}


@pytest.fixture
def own(steam_api, monkeypatch):
    """Modo own con steamwebapi prohibida: cualquier llamada a `steam_client.*` rompe el test."""
    monkeypatch.setattr(settings, "PRICE_SOURCE", "own")

    async def boom(*a, **k):
        raise AssertionError("steamwebapi llamada en modo own")
    for fn in ("items", "market_index", "market_prices", "item_history"):
        if hasattr(steam_client, fn):
            monkeypatch.setattr(steam_client, fn, boom)
    return monkeypatch


async def test_own_search_no_llama_a_steamwebapi(own, http):
    calls = []

    async def search(q, limit):
        calls.append((q, limit))
        return [OWN_ROW, SLAB]
    own.setattr(own_source_repo, "search_current", search)
    fetched = await market_service.search_market(http, "redline")
    assert [c["name"] for c in fetched.data] == [NAME]           # el slab queda fuera
    assert fetched.data[0]["priceDelta7d"] == -4.2 and calls == [("redline", 30)]
    assert set(_search_cache) == {"own:market:redline"}


async def test_own_item_full_exacto(own, http):
    async def row(name):
        return OWN_ROW if name == NAME else None
    own.setattr(own_source_repo, "current_row", row)
    fetched = await market_service.get_item_full(http, NAME)
    assert fetched.data["name"] == NAME and fetched.data["priceLatest"] == 30.0
    assert (await market_service.get_item_full(http, "otro")).data is None
    assert set(_item_price_cache) == {f"own:{NAME.lower()}"}


async def test_own_index_desde_cap_history_y_movers(own, http):
    rows = [{"ts": "2026-12-01T10:00:00Z", "priceindex": 100.0, "turnover24h": 5.0, "sold24h": 7},
            {"ts": "2026-12-01T11:00:00Z", "priceindex": 110.0, "turnover24h": 9.5, "sold24h": 42}]

    async def fetch_range(cutoff):
        return rows

    async def snapshot():
        return [{"name": NAME, "bucket": "hot", "rank": 1, "price_latest": 30.0, "price_delta_24h": 12.5}]
    own.setattr(cap_history_service, "fetch_range", fetch_range)
    own.setattr(rankings_service.movers_repo, "fetch_snapshot", snapshot)
    body = (await market_service.get_market_index(http, "24h")).data       # "24h" no es un tf de cap-history
    assert (body["turnover24h"], body["sold24h"]) == (9.5, 42)
    assert body["hottestItem"] == {"name": NAME, "change24h": 12.5, "price": 30.0, "rarity": None, "rarityColor": None} \
        or body["hottestItem"]["name"] == NAME
    assert body["hottestItem"]["change24h"] == 12.5 and body["hottestItem"]["price"] == 30.0
    assert [p["price"] for p in body["history"]] == [100.0, 110.0]
    assert set(body["history"][0]) == {"date", "price", "change", "volume"}
    assert set(_market_index_cache) == {"own:24h"}


async def test_own_prices_por_mercado(own, http):
    async def row(name):
        return OWN_ROW
    own.setattr(own_source_repo, "current_row", row)
    skin = (await market_service.get_market_prices(http, "skinport", NAME, None)).data
    assert skin == [{"market_hash_name": NAME, "price": 31.0}]
    assert (await market_service.get_market_prices(http, "csgotm", NAME, None)).data == [{"market_hash_name": NAME, "price": 29.0}]
    assert (await market_service.get_market_prices(http, "buff", NAME, None)).data == [{"market_hash_name": NAME, "price": 28.5}]
    assert (await market_service.get_market_prices(http, "csfloat", NAME, None)).data == []
    assert "own:skinport:" + NAME.lower() + ":usd" in _market_prices_cache


async def test_own_storage_caido_sirve_stale_y_sin_stale_503(own, http, steam_api):
    async def caido(*a, **k):
        raise StorageError("supabase caído")
    own.setattr(own_source_repo, "search_current", caido)
    own.setattr(own_source_repo, "current_row", caido)
    own.setattr(cap_history_service, "fetch_range", caido)
    for call in (lambda: market_service.search_market(http, "x"), lambda: market_service.get_item_full(http, "x"),
                 lambda: market_service.get_market_index(http, "24h")):
        with pytest.raises(StorageError):
            await call()
    _search_cache.put("own:market:x", [{"name": "x"}], now=-1e9)
    _market_index_cache.put("own:24h", {"x": 1}, now=-1e9)
    fetched = await market_service.search_market(http, "x")
    assert (fetched.data, fetched.status, fetched.reason) == ([{"name": "x"}], "stale", "storage")
    assert (await market_service.get_market_index(http, "24h")).status == "stale"


def test_own_storage_caido_en_la_ruta_es_503(own, client):
    async def caido(*a, **k):
        raise StorageError("supabase caído")
    own.setattr(own_source_repo, "search_current", caido)
    assert client.get("/market/items?q=x").status_code == 503


async def test_flag_por_defecto_es_steamwebapi(steam_api, http):
    assert settings.PRICE_SOURCE == "steamwebapi"
    steam_api.on("api/items", json=[RAW])
    assert [i["name"] for i in (await market_service.search_market(http, NAME)).data] == [NAME]
    assert set(_search_cache) == {f"market:{NAME.lower()}"}
