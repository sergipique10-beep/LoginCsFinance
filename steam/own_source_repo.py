"""Supabase para el inventario y el perfil que descarga el worker del VPS (COST-07).

Render no habla con Steam en este camino: pide (`fetch_requests`), espera (long-poll sobre la
petición) y lee lo que el worker dejó (`OWN_INVENTORY_TABLE`, `steam_profiles`,
`market_current`). DDL en docs/sql/{fetch_requests,steam_profiles,inventory_snapshots_shadow,
market_current}.sql. Mismo cliente y traducción de errores que el resto (`storage_call`).
"""
import asyncio
import logging
import time
from datetime import datetime, timezone
from typing import Any, cast

from settings import MARKET_CURRENT_TABLE, OWN_INVENTORY_TABLE
from steam.cap_history_repo import get_supabase, storage_call

logger = logging.getLogger("uvicorn.error")
PRIO_INTERACTIVE, PRIO_ALERT, PRIO_BACKGROUND = 0, 1, 2


def _rows(resp: Any) -> list[dict[str, Any]]:
    """supabase-py tipa `data` como JSON genérico; aquí siempre es una lista de filas."""
    return cast(list[dict[str, Any]], resp.data or [])


async def request(kind: str, steam_id: str, prio: int) -> int:
    def _do() -> int:
        resp = get_supabase().table("fetch_requests").insert(
            {"kind": kind, "steam_id": steam_id, "prio": prio}).execute()
        return int(_rows(resp)[0]["id"])
    return await storage_call(_do)


async def request_state(request_id: int) -> tuple[str, str | None]:
    """(status, error) de una petición: pending | queued | done | error."""
    def _do() -> tuple[str, str | None]:
        resp = get_supabase().table("fetch_requests").select("status, error").eq("id", request_id).limit(1).execute()
        row = (_rows(resp) or [{"status": "pending", "error": None}])[0]
        return row["status"], row.get("error")
    return await storage_call(_do)


async def load_snapshot(steam_id: str) -> tuple[list, str] | None:
    def _do() -> tuple[list, str] | None:
        resp = (get_supabase().table(OWN_INVENTORY_TABLE).select("items, captured_at")
                .eq("steam_id", steam_id).limit(1).execute())
        rows = _rows(resp)
        return (rows[0]["items"], rows[0]["captured_at"]) if rows else None
    return await storage_call(_do)


async def save_snapshot(steam_id: str, items: list[dict[str, Any]], captured_at: str) -> None:
    """COST-07b: el inventario que sube el móvil, en la misma tabla que escribía el worker."""
    def _do() -> None:
        get_supabase().table(OWN_INVENTORY_TABLE).upsert(
            {"steam_id": steam_id, "items": items, "captured_at": captured_at}, on_conflict="steam_id").execute()
    await storage_call(_do)


async def load_profile(steam_id: str) -> dict[str, Any] | None:
    def _do() -> dict[str, Any] | None:
        resp = get_supabase().table("steam_profiles").select("*").eq("steam_id", steam_id).limit(1).execute()
        rows = _rows(resp)
        return rows[0] if rows else None
    return await storage_call(_do)


async def market_rows(names: list[str], chunk: int = 200, columns: str = "*") -> dict[str, dict[str, Any]]:
    """{market_hash_name: fila de market_current} para los nombres pedidos. `columns` acota el egress
    (PERF-20): quien solo comprueba que el nombre existe no necesita el jsonb de la fila."""
    def _do() -> dict[str, dict[str, Any]]:
        out: dict[str, dict[str, Any]] = {}
        for i in range(0, len(names), chunk):
            resp = (get_supabase().table(MARKET_CURRENT_TABLE).select(columns)
                    .in_("market_hash_name", names[i:i + chunk]).execute())
            out.update({r["market_hash_name"]: r for r in _rows(resp)})
        return out
    return await storage_call(_do) if names else {}


async def search_current(query: str, limit: int) -> list[dict[str, Any]]:
    """COST-06: búsqueda por nombre en `market_current`. `%`, `_` y la barra invertida se buscan
    literales (se escapan para `ilike`); orden por facturación 24 h, los nulos al final.

    pg_trgm solo saca trigramas de letras y cifras: con menos de 3 el índice no filtra y Postgres
    relee toda la tabla (5-7 s por el jsonb, 503 en `next`). El front ya exige 3 caracteres; aquí
    se responde vacío sin consultar, para que nadie pueda lanzar esa lectura a mano."""
    if sum(c.isalnum() for c in query) < 3:
        return []
    pattern = "%" + query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"

    def _do() -> list[dict[str, Any]]:
        resp = (get_supabase().table(MARKET_CURRENT_TABLE).select("*").ilike("market_hash_name", pattern)
                .order("turnover_24h", desc=True, nullsfirst=False).limit(limit).execute())
        return _rows(resp)
    return await storage_call(_do)


async def current_row(name: str) -> dict[str, Any] | None:
    def _do() -> dict[str, Any] | None:
        resp = get_supabase().table(MARKET_CURRENT_TABLE).select("*").eq("market_hash_name", name).limit(1).execute()
        rows = _rows(resp)
        return rows[0] if rows else None
    return await storage_call(_do)


_AGE_TTL_S = 60.0
_age_cache: tuple[float, int | None] | None = None   # (monotonic de la lectura, minutos)


def _latest_market_update() -> str | None:
    """`max(updated_at)` de market_current. Depende del índice `market_current_updated_at`:
    sin él es un seq scan de ~49 k filas (3,5 s) y PostgREST corta la lectura (EL-33)."""
    resp = (get_supabase().table(MARKET_CURRENT_TABLE).select("updated_at")
            .order("updated_at", desc=True).limit(1).execute())
    rows = _rows(resp)
    return rows[0]["updated_at"] if rows else None


async def market_age_min() -> int | None:
    """COST-08: minutos desde la última escritura del worker en market_current, para `GET /`.

    None sin filas o si la lectura falla por lo que sea: el health de Render no puede caer por
    datos. El resultado, fallo incluido, se cachea 60 s: `GET /` es público y no debe
    convertirse en una lectura (ni en un reintento) por petición."""
    global _age_cache
    now = time.monotonic()
    if _age_cache is not None and now - _age_cache[0] < _AGE_TTL_S:
        return _age_cache[1]
    age: int | None = None
    try:
        ts = await asyncio.to_thread(_latest_market_update)
        if ts:
            delta = datetime.now(timezone.utc) - datetime.fromisoformat(ts)
            age = max(int(delta.total_seconds() // 60), 0)
    except Exception as exc:   # ponytail: el health no distingue causas; el log sí
        logger.warning("[health] market_age_min no disponible: %s %s", type(exc).__name__,
                       getattr(exc, "code", None))
    _age_cache = (now, age)
    return age


async def delete_for_user(steam_id: str) -> None:
    """DELETE /me: lo del worker con SteamID. inventory_assets vive en el VPS: se pide su
    borrado con una petición `delete` (la fila queda cerrada y se purga con las demás)."""
    def _do() -> None:
        sb = get_supabase()
        sb.table("fetch_requests").delete().eq("steam_id", steam_id).execute()
        sb.table("steam_profiles").delete().eq("steam_id", steam_id).execute()
        sb.table(OWN_INVENTORY_TABLE).delete().eq("steam_id", steam_id).execute()
        sb.table("fetch_requests").insert({"kind": "delete", "steam_id": steam_id, "prio": 0}).execute()
    await storage_call(_do)
