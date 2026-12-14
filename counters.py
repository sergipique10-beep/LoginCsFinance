"""
Contadores diarios agregados (OBS-05): push enviadas por tipo y embudo de login.

Solo nombre de métrica y número por día (UTC): ningún token, SteamID ni IP, así que no
son datos personales ni dependen del consentimiento de Analytics. Son el denominador
de M12 y M14 del criterio de la prueba cerrada (OBS-04).

Egress acotado por diseño (cuota de Supabase free): `count()` solo suma en memoria y
`flush()` manda TODO lo acumulado en una única RPC cada FLUSH_INTERVAL. Como mucho
96 llamadas al día de ~1 KB, venga el tráfico que venga: un bot que machaque
/auth/steam/callback no genera ni una petición más a Supabase.

Contar nunca rompe un login ni un envío: un fallo de Supabase deja un warning y los
números vuelven al buffer para el siguiente intento.
"""
import asyncio
import logging
from collections import Counter

from steam.cap_history_repo import get_supabase

logger = logging.getLogger("uvicorn.error")

FLUSH_INTERVAL = 900  # s; lo que se pierde como mucho si el proceso muere sin apagarse

_buffer: Counter[str] = Counter()


def push_kind(data: dict[str, str]) -> str:
    """El mismo `kind` que `resolvePushTarget` del front, para cruzarlo con `push_open`."""
    if data.get("type") == "price_alert" and data.get("marketHashName"):
        return "alert"
    if data.get("url", "").startswith("https://"):
        return "url"
    return "home"


def count(metric: str, by: int = 1) -> None:
    """Suma en memoria. Sin E/S: no añade latencia ni tráfico a la petición."""
    if by > 0:
        _buffer[metric] += by


async def flush() -> None:
    """Envía lo acumulado en una sola RPC atómica (upsert por día y métrica)."""
    if not _buffer:
        return
    batch = dict(_buffer)
    _buffer.clear()
    try:
        await asyncio.to_thread(
            lambda: get_supabase().rpc("increment_daily_counters", {"p_counts": batch}).execute()
        )
    except Exception:  # noqa: BLE001 — un contador caído no tumba nada
        logger.warning("[counters] flush falló; se reintenta en el siguiente", exc_info=True)
        _buffer.update(batch)


async def run_flush_loop(interval: float = FLUSH_INTERVAL) -> None:
    while True:
        await asyncio.sleep(interval)
        await flush()
