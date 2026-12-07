"""COST-06 · B5: alertas y `lookup_item` con PRICE_SOURCE=own (precio de `market_current`)."""
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock

import pytest

import settings
from alerts import service
from steam import own_source_repo
from steam.api import steam_client
from steam.errors import StorageError
from steam.services import price_capture_service as price_capture

NAME = "AK-47 | Redline (Field-Tested)"


def _iso(delta: timedelta) -> str:
    return (datetime.now(timezone.utc) + delta).isoformat()


def _row(ref: float | None, age: timedelta) -> dict:
    return {"market_hash_name": NAME, "ref_price_usd": ref, "ref_ts": _iso(-age), "prices": []}


@pytest.fixture(autouse=True)
def own(monkeypatch):
    monkeypatch.setattr(settings, "PRICE_SOURCE", "own")
    # Cualquier llamada a steamwebapi en modo own es un fallo.
    monkeypatch.setattr(steam_client, "item", AsyncMock(side_effect=AssertionError("steamwebapi")))
    return monkeypatch


def _tick(own, rows, alerts):
    own.setattr(own_source_repo, "market_rows", AsyncMock(return_value=rows))
    own.setattr(service.repo, "count_active", AsyncMock(return_value=len(alerts)))
    own.setattr(service.repo, "fetch_active", AsyncMock(return_value=alerts))
    mark_triggered, mark_checked = AsyncMock(), AsyncMock()
    own.setattr(service.repo, "mark_triggered", mark_triggered)
    own.setattr(service.repo, "mark_checked", mark_checked)
    own.setattr(service.notif_repo, "list_device_tokens_for", AsyncMock(return_value={"u1": ["t1"]}))
    own.setattr(service, "send_to_tokens", AsyncMock(return_value={"sent": 1, "failed": 0, "pruned": 0}))
    lookup = AsyncMock(side_effect=AssertionError("lookup en el tick own"))
    own.setattr(price_capture, "lookup_item", lookup)
    return mark_triggered, mark_checked, lookup


def _alert(**extra) -> dict:
    return {"id": 1, "steam_id": "u1", "market_hash_name": NAME, "direction": "below",
            "threshold": 40.0, "last_checked_at": None, **extra}


async def test_own_alerta_se_dispara_con_ref_fresca(own):
    mark_triggered, _, lookup = _tick(own, {NAME: _row(39.0, timedelta(minutes=10))}, [_alert()])

    out = await service.evaluate_alerts(MagicMock())

    assert out["triggered"] == 1 and out["sent"] == 1 and out["errors"] == 0
    mark_triggered.assert_awaited_once_with(1, 39.0)
    lookup.assert_not_awaited()


async def test_own_ref_vieja_no_evalua(own):
    # Ref de hace 2 h y alerta sin evaluar nunca: en modo steamwebapi habría lookup; aquí no.
    mark_triggered, mark_checked, lookup = _tick(own, {NAME: _row(39.0, timedelta(hours=2))}, [_alert()])

    out = await service.evaluate_alerts(MagicMock())

    assert out["triggered"] == 0 and out["errors"] == 0
    mark_triggered.assert_not_awaited()
    lookup.assert_not_awaited()
    mark_checked.assert_awaited_once_with([1])          # la rueda avanza igual


async def test_own_supabase_caido_no_dispara_nada(own):
    _, mark_checked, _ = _tick(own, {}, [_alert()])
    own.setattr(own_source_repo, "market_rows", AsyncMock(side_effect=StorageError("caído")))

    out = await service.evaluate_alerts(MagicMock())

    assert out["triggered"] == 0
    mark_checked.assert_awaited_once_with([1])


def _create(own, *, row):
    own.setattr(service.repo, "count_active", AsyncMock(return_value=0))
    own.setattr(service.repo, "exists_active", AsyncMock(return_value=False))
    own.setattr(service.price_history_repo, "is_tracked", AsyncMock(return_value=False))
    register, create = AsyncMock(), AsyncMock(return_value={"id": 7})
    own.setattr(service.price_history_repo, "register_tracked", register)
    own.setattr(service.repo, "create", create)
    own.setattr(own_source_repo, "market_rows", AsyncMock(return_value={NAME: row} if row else {}))
    own.setattr(own_source_repo, "current_row", AsyncMock(return_value=row))
    return register, create


async def test_own_create_sin_fila_da_price_unavailable(own):
    _, create = _create(own, row=None)

    with pytest.raises(service.PriceUnavailable):
        await service.create_alert(MagicMock(), "u1", NAME, "below", 10.0)
    create.assert_not_awaited()


async def test_own_create_con_ref_vieja_acepta_la_skin(own):
    # La skin existe aunque su ref no esté fresca: se crea y se registra.
    register, create = _create(own, row=_row(12.0, timedelta(hours=5)))

    await service.create_alert(MagicMock(), "u1", NAME, "below", 10.0)

    register.assert_awaited_once_with([NAME], "alert")
    create.assert_awaited_once()


async def test_own_no_llama_a_steamwebapi(own):
    own.setattr(own_source_repo, "current_row", AsyncMock(return_value=_row(25.5, timedelta(hours=3))))
    acquire = AsyncMock()
    own.setattr(price_capture._history_limiter, "acquire", acquire)

    item = await price_capture.lookup_item(MagicMock(), NAME)

    assert item is not None and item.market_hash_name == NAME and item.price_latest == 25.5
    steam_client.item.assert_not_awaited()
    acquire.assert_not_awaited()


async def test_own_lookup_sin_fila_es_none(own):
    own.setattr(own_source_repo, "current_row", AsyncMock(return_value=None))

    assert await price_capture.lookup_item(MagicMock(), NAME) is None
