"""`register_seen`: solo nombres de `market_current`, con tope y sin romper la petición."""
import pytest

from steam import own_source_repo, price_history_repo as repo
from steam.errors import StorageError


@pytest.fixture
def fake(monkeypatch):
    done = []

    async def rows(names, **_kw):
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
    async def boom(names, **_kw):
        raise StorageError("caído")
    monkeypatch.setattr(own_source_repo, "market_rows", boom)
    await repo.register_seen(["AK"], "inventory")
    assert fake == []


class _Q:
    """Cadena de PostgREST que apunta las columnas pedidas y los kwargs de cada escritura."""
    def __init__(self, log):
        self.log = log

    def table(self, _name):
        return self

    def select(self, cols, **_kw):
        self.log.append(("select", cols))
        return self

    def upsert(self, _rows, **kw):
        self.log.append(("upsert", kw.get("returning")))
        return self

    def update(self, _vals, **kw):
        self.log.append(("update", kw.get("returning")))
        return self

    def in_(self, *_a):
        return self

    def execute(self):
        return type("R", (), {"data": [{"market_hash_name": "AK"}]})()


async def test_pide_solo_el_nombre_y_escribe_sin_eco(monkeypatch):
    """PERF-20: comprobar el catálogo no trae el jsonb de market_current y el alta no devuelve filas."""
    from postgrest import ReturnMethod
    log = []
    monkeypatch.setattr(own_source_repo, "get_supabase", lambda: _Q(log))
    monkeypatch.setattr(repo, "get_supabase", lambda: _Q(log))
    monkeypatch.setattr(repo, "_count_tracked", lambda: 0)
    await repo.register_seen(["AK"], "inventory")
    assert log == [("select", "market_hash_name"),
                   ("upsert", ReturnMethod.minimal), ("update", ReturnMethod.minimal)]
