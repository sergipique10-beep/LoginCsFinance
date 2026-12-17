import asyncio
import logging
import os
from contextlib import asynccontextmanager
import uvicorn

import httpx
from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware

from settings import (
    ALLOWED_CORS_ORIGINS, JWT_SECRET, STEAM_API_KEY,
    SUPABASE_URL, SUPABASE_SERVICE_KEY, CAP_TICK_TOKEN,
    REVIEW_USER, REVIEW_PASSWORD, REVIEW_STEAM_ID,
    FIREBASE_SERVICE_ACCOUNT_JSON, NEWS_TICK_TOKEN, BROADCAST_TOKEN,
    GEMINI_API_KEY, RAG_INGEST_TOKEN, PRICE_TICK_TOKEN, ALERTS_TICK_TOKEN,
    COOKIE_SECURE, DEV_TOKEN_ENABLED, ENV, ALERTS_TICK_INTERVAL,
)
from middleware import SecurityHeadersMiddleware, UnhandledErrorMiddleware
from auth.service import token_matches
from auth.router import router as auth_router
from steam.routes import router as steam_router
from steam import own_source_repo
from steam.services.catalog_service import fetch_static_images
from notifications.router import router as notifications_router
from alerts.router import router as alerts_router
from alerts.service import run_tick_loop
import counters
from portfolio.router import router as portfolio_router
from rag.router import router as rag_router
from chat.router import router as chat_router
from stats.router import router as stats_router
from observability import init_sentry

logger = logging.getLogger("uvicorn.error")

# OBS-01: antes de crear la app, como pide Sentry; sin SENTRY_DSN no hace nada.
SENTRY_ACTIVE = init_sentry()


@asynccontextmanager
async def lifespan(app: FastAPI):
    if DEV_TOKEN_ENABLED:
        logger.warning(
            "[startup] /auth/dev-token ACTIVO (DEBUG=true, ENV=%s) — emite tokens "
            "para cualquier SteamID sin pasar por Steam. NUNCA en producción.",
            ENV,
        )
    logger.info("[startup] Sentry %s (ENV=%s)", "activo" if SENTRY_ACTIVE else "desactivado: sin SENTRY_DSN", ENV)
    if not COOKIE_SECURE:
        logger.warning(
            "[startup] COOKIE_SECURE=false — la cookie de refresh viaja sin el "
            "flag Secure. Correcto sólo en local por HTTP."
        )
    if JWT_SECRET == "change-this-secret":
        logger.warning(
            "JWT_SECRET es el valor por defecto inseguro — "
            "define un secreto fuerte en .env"
        )
    if len(JWT_SECRET) < 32:
        logger.warning(
            "JWT_SECRET tiene menos de 32 caracteres — "
            "usa secrets.token_urlsafe(48) para generar un secreto seguro"
        )
    if not STEAM_API_KEY:
        logger.warning(
            "STEAM_API_KEY no está configurada — "
            "los endpoints de Steam Web API no funcionarán"
        )
    _cap_missing = [name for name, value in (("SUPABASE_URL", SUPABASE_URL),
                                              ("SUPABASE_SERVICE_KEY", SUPABASE_SERVICE_KEY),
                                              ("CAP_TICK_TOKEN", CAP_TICK_TOKEN)) if not value]
    if _cap_missing:
        # Nombrar solo lo que falta: el aviso antiguo listaba las tres y hacía creer que Supabase
        # estaba sin configurar cuando solo faltaba el token del tick (COST-12, servicio `next`).
        logger.warning(
            "%s no está configurada — "
            "el histórico del índice de precio (POST /internal/cap-tick) no funcionará",
            " / ".join(_cap_missing),
        )
    if not (REVIEW_USER and REVIEW_PASSWORD and REVIEW_STEAM_ID):
        logger.info("[startup] review-login desactivado (REVIEW_USER/PASSWORD/STEAM_ID incompletos)")
    if not FIREBASE_SERVICE_ACCOUNT_JSON:
        logger.warning(
            "FIREBASE_SERVICE_ACCOUNT_JSON no está configurada — "
            "las push notifications no funcionarán"
        )
    if not NEWS_TICK_TOKEN:
        logger.warning(
            "NEWS_TICK_TOKEN no está configurada — "
            "el cron de noticias (news-tick) no funcionará"
        )
    if not BROADCAST_TOKEN:
        logger.warning(
            "BROADCAST_TOKEN no está configurada — "
            "el anuncio manual (POST /internal/broadcast) no funcionará"
        )
    if not GEMINI_API_KEY:
        logger.warning(
            "GEMINI_API_KEY no está configurada — "
            "el chat de Sharky (POST /rag/chat) no funcionará"
        )
    if not RAG_INGEST_TOKEN:
        logger.warning(
            "RAG_INGEST_TOKEN no está configurada — "
            "la ingesta de noticias del RAG (POST /internal/rag-ingest) no funcionará"
        )
    if not PRICE_TICK_TOKEN:
        logger.warning(
            "PRICE_TICK_TOKEN no está configurada — "
            "la captura de precios históricos (POST /internal/price-tick) no funcionará"
        )
    if not ALERTS_TICK_TOKEN:
        logger.warning(
            "ALERTS_TICK_TOKEN no está configurada — "
            "las alertas de precio (POST /internal/alerts-tick) no se evaluarán"
        )
    app.state.http_client = httpx.AsyncClient(timeout=10.0)
    await fetch_static_images(app.state.http_client)

    try:
        from steam.services.price_capture_service import seed_tracked
        await seed_tracked()
    except Exception as exc:  # noqa: BLE001
        logger.warning("[price] seed inicial falló: %s", exc)

    # PUSH-10: tick interno de alertas; el workflow de GitHub queda de respaldo.
    tick_task = None
    if ALERTS_TICK_INTERVAL > 0:
        tick_task = asyncio.create_task(run_tick_loop(app.state.http_client, ALERTS_TICK_INTERVAL))
        logger.info("[alerts] tick interno cada %s s", ALERTS_TICK_INTERVAL)

    # OBS-05: contadores agregados, una sola RPC a Supabase cada 15 min (egress acotado).
    counters_task = asyncio.create_task(counters.run_flush_loop())

    yield

    if tick_task is not None:
        tick_task.cancel()
    counters_task.cancel()
    await counters.flush()  # lo pendiente no se pierde al apagar o redesplegar
    await app.state.http_client.aclose()


app = FastAPI(title="Steam Login", lifespan=lifespan)

# Antes que CORS: el último añadido es el más externo, y este tiene que quedar dentro.
app.add_middleware(UnhandledErrorMiddleware)
app.add_middleware(
    CORSMiddleware,
    allow_origins=ALLOWED_CORS_ORIGINS,
    allow_credentials=True,
    allow_methods=["GET", "POST", "DELETE"],  # DELETE: /alerts/{id}
    allow_headers=["Authorization", "Content-Type"],
    # PERF-14: sin esto el WebView no deja leer las cabeceras del inventario degradado.
    expose_headers=["X-Inventory-Stale", "X-Inventory-Captured-At", "X-Inventory-Needs-Upload"],
)
app.add_middleware(SecurityHeadersMiddleware)
app.include_router(auth_router)
app.include_router(steam_router)
app.include_router(notifications_router)
app.include_router(alerts_router)
app.include_router(portfolio_router)
app.include_router(rag_router)
app.include_router(chat_router)
app.include_router(stats_router)


# HEAD además de GET: los pingers gratuitos (UptimeRobot) solo hacen HEAD (PERF-07).
# `commit`: el SHA desplegado (Render lo inyecta en RENDER_GIT_COMMIT). Lo lee
# deploy-smoke.yml para esperar al deploy NUEVO y no dar por bueno el anterior (AOS-02).
# `market_age_min` (COST-08): minutos desde la última escritura del worker en market_current;
# null si no se puede leer. Solo en GET: el HEAD del pinger no genera lecturas.
@app.api_route("/", methods=["GET", "HEAD"])
async def root(request: Request):
    body: dict[str, object] = {"status": "ok", "commit": os.environ.get("RENDER_GIT_COMMIT")}
    if request.method == "GET":
        body["market_age_min"] = await own_source_repo.market_age_min()
    return body


# OBS-01: error provocado para comprobar en producción que Sentry recibe el evento y lo limpia.
# Mismo token que /internal/broadcast (acción manual de Marc); sin token, 401 (no se reporta).
@app.post("/internal/sentry-check", include_in_schema=False)
async def sentry_check(x_broadcast_token: str | None = Header(default=None)):
    if not token_matches(x_broadcast_token, BROADCAST_TOKEN):
        raise HTTPException(status_code=401, detail="Unauthorized")
    # El SteamID del mensaje es de prueba: en Sentry tiene que verse como [steamid].
    raise RuntimeError("OBS-01 sentry-check steam_id=76561190000000000")

if __name__ == "__main__":
    uvicorn.run("main:app", host="127.0.0.1", port=8000, reload=True)
