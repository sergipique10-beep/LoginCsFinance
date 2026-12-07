"""COST-06 · B2: adaptador de `market_current` (steam/adapters/own_adapter.py) y su repo."""
from types import SimpleNamespace

import pytest

from steam import own_source_repo as repo
from steam.adapters import own_adapter
from steam.domain.models import SkinCard
from steam.mappers.item_mapper import _map_item
from worker.adapters import own_card

NAME = "AK-47 | Redline (Field-Tested)"
CARD = {"id": NAME, "name": NAME, "slug": "", "weaponType": "Rifle", "itemName": "Redline", "itemType": "ak-47",
        "image": "https://cdn/x.png", "rarity": "Classified", "rarityColor": "d32ce6", "borderColor": "d32ce6",
        "quality": "Normal", "isStatTrak": False, "isSouvenir": False, "isStar": False, "exterior": "Field-Tested",
        "priceLatest": 30.0, "buffPrice": 28.5, "priceDelta24h": 1.5, "priceDelta7d": -4.2, "priceDelta30d": 9.0,
        "priceReal": 29.0, "sold24h": 12, "sold7d": 80, "sold30d": 300, "offerVolume": 40}
PRICES = [{"market": "skinport", "price": 31.0, "volume": None, "listings": 40, "used": True},
          {"market": "buff", "price": 28.5, "volume": None, "listings": 90, "used": True}]
ROW = {"market_hash_name": NAME, "ref_price_usd": "30.0", "volume_24h": 12, "prices": PRICES, "card": CARD}


def test_tarjeta_con_card_lleva_deltas_y_liquidez():
    c = own_adapter.card_from_current(ROW)
    assert (c["priceDelta24h"], c["priceDelta7d"], c["priceDelta30d"]) == (1.5, -4.2, 9.0)
    assert c["buffPrice"] == 28.5 and c["image"] == "https://cdn/x.png"
    assert (c["rarity"], c["weaponType"], c["itemName"]) == ("Classified", "Rifle", "Redline")
    assert c["priceLatest"] == 30.0 and c["sold7d"] == 80 and c["liquidityScore"] is not None
    assert {p["market"] for p in c["externalPrices"]} == {"skinport", "buff"}


def test_sin_ventas_en_skinport_la_liquidez_es_desconocida():
    """Las ventas salen solo de Skinport, que da 0 en el 93 % del catálogo (2026-12-07). Un 0 ahí
    es «no lo sabemos», no «nadie lo vende»: la liquidez queda en None en vez de un 0-14 % falso."""
    row = {**ROW, "volume_24h": 0, "card": {**CARD, "sold24h": 0, "sold7d": 0}}
    c = own_adapter.card_from_current(row)
    assert c["liquidityScore"] is None and c["liquidityBreakdown"] is None
    assert c["priceLatest"] == 30.0


def test_fila_sin_card_da_precio_sin_deltas():
    c = own_adapter.card_from_current({"market_hash_name": "X", "ref_price_usd": 5.0, "prices": [], "card": None})
    assert c["priceLatest"] == 5.0 and c["priceDelta7d"] is None and c["name"] == "X"
    own_adapter.card_from_current({"market_hash_name": "Y"})     # sin precio ni prices: tampoco rompe


def test_overlay_conserva_float_e_id_del_asset():
    asset = _map_item(own_adapter.item_from_current({"market_hash_name": NAME}))
    asset = {**asset, "id": "111", "floatValue": 0.0123, "image": "https://asset.png"}
    c = own_adapter.overlay_card(asset, ROW)
    assert (c["id"], c["floatValue"], c["image"]) == ("111", 0.0123, "https://asset.png")
    assert (c["priceDelta7d"], c["buffPrice"]) == (-4.2, 28.5)
    assert own_adapter.overlay_card(asset, None) == asset
    assert own_adapter.overlay_card(asset, {**ROW, "card": None}) == asset


def test_contrato_de_la_tarjeta():
    c = own_adapter.card_from_current(ROW)
    base = _map_item(own_adapter.item_from_current(ROW))
    assert set(c) == set(base) and set(SkinCard.__annotations__) <= set(c)
    assert c["liquidityBreakdown"] is not None


def test_la_tarjeta_del_worker_se_adapta_entera():
    """Las claves de `own_card.card` son las que el adaptador lee (si cambian, esto avisa)."""
    ref = SimpleNamespace(market_hash_name=NAME, ref_price_usd=30.0, volume_24h=12, prices=PRICES)
    w = own_card.card(ref, None, None, own_card.Closes(d1=29.0, d7=31.0, d30=27.0))
    c = own_adapter.card_from_current({"market_hash_name": NAME, "ref_price_usd": 30.0, "prices": PRICES, "card": w})
    assert c["priceDelta7d"] == w["priceDelta7d"] and c["buffPrice"] == 28.5 and c["steamUrl"] == w["steamUrl"]


class FakeSB:
    def __init__(self, data):
        self.data, self.calls = data, []

    def table(self, name):
        self.calls.append(("table", name))
        return self

    def __getattr__(self, name):
        def f(*a, **k):
            self.calls.append((name, a, k))
            return self
        return f

    def execute(self):
        return SimpleNamespace(data=self.data)


async def test_search_current_escapa_comodines(monkeypatch):
    sb = FakeSB([ROW])
    monkeypatch.setattr(repo, "get_supabase", lambda: sb)
    assert await repo.search_current(r"50%_off\x", 20) == [ROW]
    assert ("ilike", ("market_hash_name", r"%50\%\_off\\x%"), {}) in sb.calls
    assert ("order", ("turnover_24h",), {"desc": True, "nullsfirst": False}) in sb.calls
    assert ("limit", (20,), {}) in sb.calls


@pytest.mark.parametrize("q", ["%", "%%%", "★ -", "a_b"])
async def test_search_current_sin_trigramas_no_consulta(monkeypatch, q):
    """pg_trgm ignora lo no alfanumérico: sin 3 letras o cifras el índice no filtra y Postgres
    relee toda la tabla (5-7 s, 503 en `next` el 2026-12-07). Se responde vacío sin consultar."""
    def boom():
        raise AssertionError("no debe consultar Supabase")
    monkeypatch.setattr(repo, "get_supabase", boom)
    assert await repo.search_current(q, 20) == []


async def test_current_row(monkeypatch):
    sb = FakeSB([ROW])
    monkeypatch.setattr(repo, "get_supabase", lambda: sb)
    assert await repo.current_row(NAME) == ROW and ("eq", ("market_hash_name", NAME), {}) in sb.calls
    monkeypatch.setattr(repo, "get_supabase", lambda: FakeSB([]))
    assert await repo.current_row(NAME) is None
