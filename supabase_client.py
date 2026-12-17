"""Cliente Supabase síncrono seguro entre hilos (PERF-25).

postgrest crea por defecto un `httpx.Client(http2=True)`. Los repos cachean un cliente por
proceso y lo usan desde varios `asyncio.to_thread` a la vez; una sola conexión HTTP/2
compartida entre hilos se rompe (`ReadError`, `RemoteProtocolError: ConnectionTerminated`)
y el endpoint responde 500. Con HTTP/1.1 httpx reparte las peticiones en un pool de
conexiones, que sí es seguro entre hilos.
"""
import httpx
from postgrest.constants import DEFAULT_POSTGREST_CLIENT_TIMEOUT
from supabase import Client, ClientOptions, create_client


def make_client(url: str, key: str) -> Client:
    http = httpx.Client(http2=False, timeout=DEFAULT_POSTGREST_CLIENT_TIMEOUT, follow_redirects=True)
    return create_client(url, key, options=ClientOptions(httpx_client=http))
