"""
Contadores diarios agregados (OBS-05): push enviadas por tipo y embudo de login.

Solo nombre de métrica y número por día (UTC): ningún token, SteamID ni IP, así que no
son datos personales ni dependen del consentimiento de Analytics. Son el denominador
de M12 y M14 del criterio de la prueba cerrada (OBS-04).

Contar nunca puede romper un login ni un envío: el incremento va en segundo plano y
cualquier fallo de Supabase se registra y se descarta.
"""
import asyncio
import logging

from steam.cap_history_repo import get_supabase

logger = logging.getLogger("uvicorn.error")

# Las tareas en vuelo se guardan para que el recolector no las cancele a medias.
_pending: set[asyncio.Task] = set()


def push_kind(data: dict[str, str]) -> str:
    """El mismo `kind` que `resolvePushTarget` del front, para cruzarlo con `push_open`."""
    if data.get("type") == "price_alert" and data.get("marketHashName"):
        return "alert"
    if data.get("url", "").startswith("https://"):
        return "url"
    return "home"


async def increment(metric: str, by: int = 1) -> None:
    """Suma `by` al contador de hoy. Atómico en la base de datos (RPC con upsert)."""
    if by <= 0:
        return
    try:
        await asyncio.to_thread(
            lambda: get_supabase().rpc(
                "increment_daily_counter", {"p_metric": metric, "p_by": by}
            ).execute()
        )
    except Exception:  # noqa: BLE001 — un contador caído no tumba el login ni la push
        logger.warning("[counters] no se pudo incrementar %s", metric, exc_info=True)


def count(metric: str, by: int = 1) -> None:
    """Incrementa en segundo plano, sin añadir latencia a la petición."""
    task = asyncio.get_running_loop().create_task(increment(metric, by))
    _pending.add(task)
    task.add_done_callback(_pending.discard)
