"""Sentry en la API (OBS-01): errores del backend durante la prueba cerrada de Google Play.

Solo se activa con `SENTRY_DSN`: sin la variable no se inicializa nada, así que los tests y el
desarrollo local no envían.

Contrato con la política de privacidad (LAUNCH-16): Sentry recibe la traza técnica, la ruta y el
método de la petición y la versión del servidor; nunca IP, cabeceras, cookies, tokens, cuerpo,
query string ni SteamID. Dos capas lo garantizan:

1. `data_collection` (sentry-sdk 3.x, sustituye a `send_default_pii`): sin identidad de usuario,
   cookies, cabeceras, query, cuerpos ni variables locales; sin breadcrumbs de logging (los
   `logger.info` llevan `steam_id=%s`).
2. `before_send`: lo vuelve a borrar aunque el SDK cambie sus defaults, quita la query de las URLs
   salientes (la clave de steamwebapi viaja en `?key=`), enmascara cualquier SteamID que quede en
   mensajes o rutas y descarta los errores esperados que gastarían la cuota (5.000 eventos/mes).
"""
import logging
import os
import re
from typing import TYPE_CHECKING, Any, cast

import sentry_sdk
from sentry_sdk.integrations.logging import LoggingIntegration
from starlette.exceptions import HTTPException

from settings import ENV

if TYPE_CHECKING:
    from sentry_sdk._types import Event

# 4xx que la API devuelve a propósito: sesión caducada, recurso inexistente, rate limit propio.
EXPECTED_STATUS = frozenset({401, 404, 429})
# De `request` solo salen la URL (sin query) y el método.
REQUEST_KEYS_KEPT = frozenset({"url", "method"})
# SteamID64: 17 dígitos que empiezan por 7656119.
STEAMID = re.compile(r"7656119\d{10}")
STEAMID_MASK = "[steamid]"


def _is_expected(hint: dict[str, Any]) -> bool:
    exc = (hint.get("exc_info") or (None, None, None))[1]
    if not isinstance(exc, HTTPException):
        return False
    if exc.status_code in EXPECTED_STATUS:
        return True
    # 503 upstream_quota / upstream_rate_limit: steamwebapi lleno, ya avisado al usuario (SEC-16).
    detail: dict[str, Any] = exc.detail if isinstance(exc.detail, dict) else {}
    return exc.status_code == 503 and str(detail.get("code", "")).startswith("upstream_")


def _scrub_request(request: dict[str, Any]) -> None:
    for key in list(request):
        if key not in REQUEST_KEYS_KEPT:
            del request[key]
    if isinstance(request.get("url"), str):
        request["url"] = request["url"].split("?", 1)[0]


def _scrub_breadcrumbs(event: dict[str, Any]) -> None:
    crumbs = event.get("breadcrumbs")
    values = crumbs.get("values", []) if isinstance(crumbs, dict) else crumbs or []
    for crumb in values:
        data = crumb.get("data")
        if not isinstance(data, dict):
            continue
        data.pop("http.query", None)
        if isinstance(data.get("url"), str):
            data["url"] = data["url"].split("?", 1)[0]


def _mask_steamids(value: Any) -> Any:
    """Recorre el evento entero: el SteamID puede ir en el mensaje, la excepción o la ruta."""
    if isinstance(value, str):
        return STEAMID.sub(STEAMID_MASK, value)
    if isinstance(value, dict):
        return {k: _mask_steamids(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_mask_steamids(v) for v in value]
    return value


def before_send(event: "Event", hint: dict[str, Any]) -> "Event | None":
    if _is_expected(hint):
        return None
    raw = cast(dict[str, Any], event)
    raw.pop("user", None)
    if isinstance(raw.get("request"), dict):
        _scrub_request(raw["request"])
    _scrub_breadcrumbs(raw)
    return cast("Event", _mask_steamids(raw))


def init_sentry(dsn: str | None = None) -> bool:
    """Inicializa Sentry si hay DSN. Devuelve si lo ha hecho (lo usa el test y el log de arranque)."""
    dsn = os.environ.get("SENTRY_DSN", "") if dsn is None else dsn
    if not dsn:
        return False
    sentry_sdk.init(
        dsn=dsn,
        environment=ENV,
        release=os.environ.get("RENDER_GIT_COMMIT"),  # el SHA desplegado: enlaza cada error con su commit
        traces_sample_rate=0.0,  # sin trazas de rendimiento: la cuota es para errores
        data_collection={
            "user_info": False,
            "cookies": {"mode": "off"},
            "http_headers": {"request": {"mode": "off"}},
            "url_query_params": {"mode": "off"},
            "http_bodies": [],
            "stack_frame_variables": False,  # los locales pueden llevar claves o tokens
        },
        # sentry-sdk 3.x separa tres niveles: `level` (producto Sentry Logs) y `breadcrumb_level`
        # apagados (los logger.info llevan steam_id); `event_level` hay que pedirlo (por defecto None).
        integrations=[LoggingIntegration(level=None, event_level=logging.ERROR, breadcrumb_level=None)],
        before_send=before_send,
    )
    return True
