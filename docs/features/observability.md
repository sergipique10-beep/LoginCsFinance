---
feature: observability
files:
  - observability.py
  - counters.py
---

# Observabilidad de la API: Sentry (OBS-01)

Errores del backend de Render en Sentry, plan Developer gratuito (1 usuario, 5.000 errores al
mes), con avisos por correo. Se activa solo si existe `SENTRY_DSN`: los tests y el desarrollo
local no envían nada.

## Qué se envía y qué no

Contrato con la política de privacidad (LAUNCH-16): Sentry recibe la traza técnica, la ruta y el
método de la petición y la versión del servidor. Nunca recibe IP, cabeceras, cookies, tokens,
cuerpo, query string ni SteamID.

| Se envía | No se envía |
|---|---|
| Excepciones sin capturar y `HTTPException` 5xx | 401, 404 y 429 (esperados) |
| `logger.error`/`logger.exception` como eventos (en sentry-sdk 3.x hay que pedirlo: `event_level`) | 503 `upstream_*` (steamwebapi lleno, SEC-16) |
| `request.url` sin query y `request.method` | Ninguna cabecera (tampoco `X-Forwarded-For`), cookies, cuerpo, query, `user` |
| Breadcrumbs de las llamadas HTTP salientes, sin query | Breadcrumbs de logging (los `logger.info` llevan `steam_id=%s`) y variables locales |
| `environment` = `ENV`, `release` = `RENDER_GIT_COMMIT` | SteamID64: se enmascara como `[steamid]` en todo el evento |
| — | Trazas de rendimiento (`traces_sample_rate=0`) ni Sentry Logs |

Hay dos capas. `data_collection` de sentry-sdk 3.x (sustituye a `send_default_pii`) y nuestro
`before_send`. La segunda capa no es redundante. Sin ella, el SDK enviaba el `code` de OpenID de
la query de `/auth/token`, como demostró la mutación de `tests/test_observability.py`. Además, la
clave de steamwebapi viaja en `?key=` en las URLs salientes.

**Fuera del código:** en el proyecto de Sentry, «Prevent Storing of IP Addresses» (Settings →
Security & Privacy) tiene que estar activo. Si no, Sentry puede guardar la IP del remitente
(Render).

## Comprobar en producción

`POST /internal/sentry-check` con la cabecera `X-Broadcast-Token` (el mismo token que
`/internal/broadcast`) lanza un error a propósito. En Sentry tiene que aparecer un evento
`RuntimeError: OBS-01 sentry-check steam_id=[steamid]`, con `environment=production` y sin
cabeceras. Sin token responde 401, que no se reporta.

## Worker del VPS: no reporta a Sentry (decisión de OBS-01)

- **Ya tiene alarma:** cada job captura sus excepciones y las publica en Kuma (`health.push`),
  con aviso a Discord, y en `source_health`. Sentry solo vería excepciones sin capturar, que no
  hay.
- **Cuota:** si se capturan los `log.error`, los fallos recurrentes del worker gastarían los
  5.000 eventos compartidos con la API. Son fallos esperados (429 de Steam y cooldowns cada
  tick) o tormentas como EL-29, que fallaba en cada tick. Entonces los errores de usuarios
  reales de la prueba cerrada dejarían de llegar.
- **Coste:** habría que meter `sentry-sdk` en `requirements-worker.txt` con hashes y
  redesplegar el VPS.

Se revisa cuando un fallo del worker necesite una traza que el log (`job=X ok=False {...}`) no
dé. En ese caso: mismo DSN con `environment=worker`, `before_send` que descarte `RateLimited` y
`HostCoolingDown`, y un límite de eventos en Sentry (Spike Protection / rate limit por
proyecto).

## Contadores diarios agregados (OBS-05)

`counters.py` suma por día (UTC) en la tabla `daily_counters` de Supabase (DDL en
`docs/sql/daily_counters.sql`, función atómica `increment_daily_counters(jsonb)`). Son el denominador
de dos métricas del criterio de la prueba cerrada (OBS-04): apertura de push (M12) y embudo de
login (M14). Solo guardan nombre de métrica y número: ni token, ni SteamID, ni IP, así que no
dependen del consentimiento de Analytics y dan el total real.

| Métrica | Dónde se cuenta |
|---|---|
| `push_sent:<kind>` / `push_failed:<kind>` | `notifications.service.send_to_tokens`, por dispositivo; `kind` = `alert`, `url` o `home`, el mismo que el evento `push_open` del front |
| `auth_started` | `GET /auth/steam` tras validar el origen |
| `auth_callback_ok` / `auth_callback_failed` | `GET /auth/steam/callback` (cualquier `HTTPException` cuenta como fallo) |
| `auth_completed` / `auth_token_failed` | `POST /auth/token` |
| `auth_review` | `POST /auth/review-login`, aparte: el revisor de Google no es del embudo |

**Egress acotado (cuota de Supabase free):** `counters.count` solo suma en memoria; el lifespan
manda todo lo acumulado en **una** RPC cada 15 min (`FLUSH_INTERVAL`) y otra al apagar. Como mucho
96 llamadas al día de ~1 KB (≈ 3 MB/mes), sea cual sea el tráfico: un bot que machaque
`/auth/steam/callback` (sin rate limit) no añade peticiones a Supabase. Si el flush falla, los números
vuelven al buffer; si el proceso muere sin apagarse se pierden como mucho 15 min. Un lote que cruza
la medianoche UTC se apunta al día del flush.

`auth_started` lo puede inflar un bot que visite `/auth/steam`: leer el embudo con
`auth_callback_ok` (vuelta de Steam con éxito) como referencia principal.

Lectura para el informe: `select metric, sum(count) from daily_counters where day between
'<inicio>' and '<fin>' group by metric order by metric;`
