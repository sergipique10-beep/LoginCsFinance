"""PERF-25: cliente Supabase sin HTTP/2 y 500 no capturados con cabeceras CORS."""
from fastapi.testclient import TestClient

import supabase_client


def test_make_client_usa_http1(monkeypatch):
    seen = {}
    monkeypatch.setattr(supabase_client, "create_client",
                        lambda url, key, options: seen.setdefault("opts", options))
    supabase_client.make_client("https://x.supabase.co", "k")
    http = seen["opts"].httpx_client
    # httpx no expone http2 en el Client: lo lleva el transporte del pool.
    assert http._transport._pool._http2 is False


def test_500_no_capturado_lleva_cors(monkeypatch):
    import main
    monkeypatch.setattr(main, "BROADCAST_TOKEN", "secret123")
    origin = main.ALLOWED_CORS_ORIGINS[0]
    r = TestClient(main.app).post("/internal/sentry-check",
                                  headers={"X-Broadcast-Token": "secret123", "Origin": origin})
    assert r.status_code == 500
    assert r.headers.get("access-control-allow-origin") == origin
