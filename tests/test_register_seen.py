"""`register_seen`: solo nombres de `market_current`, con tope y sin romper la petición."""
import pytest

from steam import own_source_repo, price_history_repo as repo
from steam.errors import StorageError


@pytest.fixture
def fake(monkeypatch):
    done = []

    async def rows(names):
        return {n: {} for n in names if n != "inventada"}

    async def register(names, source):
        done.append((names, source))
    monkeypatch.setattr(own_source_repo, "market_rows", rows)
    monkeypatch.setattr(repo, "register_tracked", register)
    monkeypatch.setattr(repo, "_count_tracked", lambda: 0)
    return done


async def test_descarta_lo_que_no_esta_en_el_catalogo(fake):
    await repo.register_seen(["AK", "inventada"], "viewed")
    assert fake == [(["AK"], "viewed")]


async def test_en_el_tope_no_registra(fake, monkeypatch):
    monkeypatch.setattr(repo, "_count_tracked", lambda: repo.TRACKED_MAX)
    await repo.register_seen(["AK"], "viewed")
    assert fake == []


async def test_un_fallo_de_supabase_no_sube(fake, monkeypatch):
    async def boom(names):
        raise StorageError("caído")
    monkeypatch.setattr(own_source_repo, "market_rows", boom)
    await repo.register_seen(["AK"], "inventory")
    assert fake == []
