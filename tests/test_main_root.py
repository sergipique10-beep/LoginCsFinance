"""COST-08 · C1: `GET /` expone la edad de los datos de mercado que escribe el worker.

Es la alarma principal tras el corte: si el worker se para, la app enseña precios viejos
sin ningún error. El health de Render no puede caer por datos, y `HEAD /` (el pinger de
PERF-07) no genera lecturas."""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from steam import own_source_repo
from steam.errors import StorageError


@pytest.fixture
def latest(monkeypatch):
    """Sustituye la lectura de `max(updated_at)` y cuenta las llamadas."""
    calls = {"n": 0, "value": None, "exc": None}

    def _fake():
        calls["n"] += 1
        if calls["exc"]:
            raise calls["exc"]
        return calls["value"]

    monkeypatch.setattr(own_source_repo, "_latest_market_update", _fake)
    return calls


def test_root_expone_market_age_min(client, latest):
    latest["value"] = (datetime.now(timezone.utc) - timedelta(minutes=17, seconds=5)).isoformat()

    body = client.get("/").json()

    assert body["status"] == "ok"
    assert body["market_age_min"] == 17


def test_root_sin_filas_da_null(client, latest):
    assert client.get("/").json()["market_age_min"] is None


@pytest.mark.parametrize("exc", [StorageError("caído"), RuntimeError("sin credenciales")])
def test_root_con_supabase_caido_da_null_y_200(client, latest, exc):
    latest["exc"] = exc

    resp = client.get("/")

    assert resp.status_code == 200
    assert resp.json()["status"] == "ok"
    assert resp.json()["market_age_min"] is None


def test_head_no_consulta_supabase(client, latest):
    assert client.head("/").status_code == 200
    assert latest["n"] == 0


def test_cache_60s(client, latest, monkeypatch):
    latest["value"] = datetime.now(timezone.utc).isoformat()
    reloj = {"t": 1000.0}
    # Solo la referencia del módulo: congelar time.monotonic global para el reloj de asyncio (EL-32).
    monkeypatch.setattr(own_source_repo, "time", SimpleNamespace(monotonic=lambda: reloj["t"]))

    client.get("/")
    reloj["t"] += 59
    client.get("/")
    assert latest["n"] == 1

    reloj["t"] += 2
    client.get("/")
    assert latest["n"] == 2


def test_el_fallo_tambien_se_cachea(client, latest):
    # Con Supabase caído, un GET / por segundo no debe convertirse en un reintento por segundo.
    latest["exc"] = StorageError("caído")
    client.get("/")
    client.get("/")
    assert latest["n"] == 1
