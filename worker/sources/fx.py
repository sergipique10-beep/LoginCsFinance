"""Tipo de cambio diario USD→CNY (frankfurter, BCE). Solo hace falta si Buff viene en CNY."""
from typing import Any

from worker.sources._fetch import get_json

# COST-22: el host .app responde 301 a .dev; URL fija, sin seguir redirecciones.
URL = "https://api.frankfurter.dev/v1/latest"


async def usd_cny(state: Any) -> Any:
    return await get_json(state, URL, params={"base": "USD", "symbols": "CNY"})
