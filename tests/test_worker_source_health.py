"""COST-08 · C2: `[source-health]` solo se escribe cuando una fuente cambia de estado.

Un log por tick (cada 5 min por fuente) sería ruido; uno por transición es lo que hay que
mirar en `docker compose logs` cuando Kuma avisa. El estado anterior lo devuelve la propia
sentencia SQL (`prev_failures`), así que no hace falta una lectura aparte."""
import asyncio
import logging
from contextlib import asynccontextmanager

import pytest

from worker.store import market


class FakePool:
    def __init__(self, prev_failures):
        self.prev, self.calls = prev_failures, []

    @asynccontextmanager
    async def acquire(self):
        yield self

    async def fetchval(self, sql, *args):
        self.calls.append(args)
        return self.prev


def _log(caplog, prev, fn, *args):
    caplog.clear()
    caplog.set_level(logging.INFO, logger="worker.store.market")
    asyncio.run(fn(FakePool(prev), *args))
    return [r.getMessage() for r in caplog.records if "[source-health]" in r.getMessage()]


@pytest.mark.parametrize("prev", [0, None])
def test_ok_a_ok_no_escribe_nada(caplog, prev):
    assert _log(caplog, prev, market.source_ok, "skinport_items") == []


def test_fail_a_ok_escribe_state_ok(caplog):
    assert _log(caplog, 3, market.source_ok, "skinport_items") == [
        "[source-health] source=skinport_items state=ok tras 3 fallos"]


@pytest.mark.parametrize("prev", [0, None])
def test_ok_a_fail_escribe_state_fail_con_el_error(caplog, prev):
    assert _log(caplog, prev, market.source_fail, "skinport_items", "HTTPStatusError('503')") == [
        "[source-health] source=skinport_items state=fail error=HTTPStatusError('503')"]


def test_fail_a_fail_no_escribe_nada(caplog):
    assert _log(caplog, 1, market.source_fail, "skinport_items", "x") == []


def test_el_error_se_trunca_a_500(caplog):
    pool = FakePool(0)
    asyncio.run(market.source_fail(pool, "s", "e" * 900))
    assert len(pool.calls[0][1]) == 500
