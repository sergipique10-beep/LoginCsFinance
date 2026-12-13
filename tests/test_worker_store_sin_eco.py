"""PERF-20: ninguna escritura del worker pide a PostgREST que le devuelva las filas.

El eco (`Prefer: return=representation`, el defecto de supabase-py) agotó el egress del plan
Free. Se usa el cliente real y se captura la cabecera `Prefer` justo antes de salir a la red.
"""
import asyncio

import pytest
from postgrest._sync import request_builder as rb

from worker.store import supabase as sb_store


@pytest.fixture
def prefers(monkeypatch):
    seen: list[str] = []

    def fake_execute(self):
        seen.append(self.request.headers.get("prefer", ""))
        return type("R", (), {"data": [], "count": None})()

    # upsert/insert devuelven un QueryRequestBuilder; update/delete, un FilterRequestBuilder.
    for cls in {rb.SyncQueryRequestBuilder, rb.SyncFilterRequestBuilder}:
        monkeypatch.setattr(cls, "execute", fake_execute)
    return seen


@pytest.fixture
def sb():
    return sb_store.client("https://example.supabase.co", "sb_secret_dummy")


def test_ninguna_escritura_pide_eco(sb, prefers):
    rows = [{"name": f"n{i}"} for i in range(3)]

    async def todas():
        assert await sb_store.upsert(sb, "t", rows, "name", batch=2) == 3   # 2 lotes
        await sb_store.set_status(sb, [1], "queued")
        await sb_store.finish(sb, "inv", "765", "done")
        assert await sb_store.replace_all(sb, "t", rows) == 3            # delete + insert
        await sb_store.delete_older(sb, "t", "ts", "2026-01-01")
    asyncio.run(todas())

    assert len(prefers) == 7
    for p in prefers:
        assert "return=minimal" in p
        assert "return=representation" not in p
