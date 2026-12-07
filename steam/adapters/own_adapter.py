"""`market_current` (fila + `card` del worker) → `SteamItem` / `SkinCard` (COST-06, § 2.5).

Es el adaptador de la fuente propia en Render: la misma forma que `_map_item` produce desde
steamwebapi, para que inventario, búsqueda y precio salgan por el mismo mapper y el contrato con el
front no cambie. La `card` (jsonb, la escribe `worker/adapters/own_card.py`) trae lo que Render no
puede calcular: deltas, `buffPrice`, catálogo. Sin `card` (el nombre aún no pasó por
`compute_rankings`) se sirve el precio sin deltas, nunca una excepción.
"""
from typing import Any

from steam.domain.models import PriceQuote, SkinCard, SteamItem
from steam.mappers.item_mapper import _map_item

# Nombre de mercado que ve el front en externalPrices; las ventas de Skinport cuentan como Skinport.
_MARKET_LABEL = {"skinport": "skinport", "skinport_sales": "skinport", "marketcsgo": "marketcsgo", "buff": "buff"}
_FROM_CARD = ("priceDelta24h", "priceDelta7d", "priceDelta30d", "buffPrice")


def _float(v: Any) -> float | None:
    return float(v) if v is not None else None


def _sales(v: Any) -> Any:
    """Ventas de Skinport (la única fuente de ventas): un 0 es «no lo sabemos», no «nadie vende».
    Skinport es pequeño y da 0 en el 93 % del catálogo; tratarlo como dato hundía la liquidez a un
    0-14 % falso. Con None la liquidez queda sin calcular. La fuente real es COST-18."""
    return v or None


def item_from_current(row: dict[str, Any]) -> SteamItem:
    """Parte de mercado (y catálogo, si hay `card`) de una fila de `market_current`."""
    c = row.get("card") or {}
    prices = [p for p in row.get("prices") or [] if p.get("price") is not None]
    used = [p["price"] for p in prices if p.get("used")]
    ref = _float(row.get("ref_price_usd"))
    name = row["market_hash_name"]
    return SteamItem(
        id=name, asset_id=None, market_hash_name=name, market_name=name, slug=None,
        weapon_type=c.get("weaponType"), item_type=c.get("itemType"), item_name=c.get("itemName"),
        image=c.get("image") or None, rarity=c.get("rarity"), color=c.get("rarityColor"),
        border_color=c.get("borderColor"), quality=c.get("quality"), is_stattrak=c.get("isStatTrak"),
        is_souvenir=c.get("isSouvenir"), is_star=c.get("isStar"), exterior=c.get("exterior"),
        float_value=None, float_min=None, float_max=None, paint_index=None, variants=(),
        # `latest_price` (→ priceLatest) mira primero price_latest_sell: ahí va la referencia.
        price_latest_sell=ref, price=None, lowest_price=None, price_usd=None, price_latest=ref,
        price_median=None, price_real=ref, price_real_24h=None, price_real_7d=None, price_real_30d=None,
        price_safe=ref, price_min=min(used) if used else None, price_max=max(used) if used else None,
        prices=tuple(PriceQuote(market=_MARKET_LABEL.get(p["market"], p["market"]), price=p["price"],
                                quantity=p.get("listings") or p.get("volume")) for p in prices),
        sold_24h=_sales(row.get("volume_24h")), sold_7d=_sales(c.get("sold7d")), sold_30d=c.get("sold30d"), sold_total=None,
        offer_volume=sum(p.get("listings") or 0 for p in prices) or None,
        buy_order_volume=None, buy_order_price=None, hours_to_sold=None,
        marketable=None, tradable=None, trade_lock_days=None, steam_url=c.get("steamUrl"))


def overlay_card(card: SkinCard, row: dict[str, Any] | None) -> SkinCard:
    """Deltas y `buffPrice` de la `card` sobre una tarjeta ya hecha (la de un asset del inventario:
    conserva su float, su id y su imagen). Sin fila o sin `card`, la tarjeta queda igual."""
    c = (row or {}).get("card")
    if not c:
        return card
    return {**card, **{k: c.get(k) for k in _FROM_CARD}}  # type: ignore[typeddict-item]


def card_from_current(row: dict[str, Any]) -> SkinCard:
    return overlay_card(_map_item(item_from_current(row)), row)

