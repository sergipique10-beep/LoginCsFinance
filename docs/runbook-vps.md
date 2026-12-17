# Runbook del VPS (worker de precios)

Esqueleto de COST-01; COST-08 lo completa (alertas, `market_age_min`, incidencias).
El stack está en `deploy/compose.yml`: Valkey, TimescaleDB, worker (desde COST-02),
Uptime Kuma y **Nginx** como reverse proxy (no Caddy).

## Principios

- **Cero puertos públicos nuevos.** Solo Nginx publica, y solo en la IP de Tailscale.
  Valkey y Postgres viven en la red `internal` de Compose (sin salida a internet).
- **Secretos fuera del repo**: `/opt/csfinance/.env`, `chmod 600`, dueño root. Plantilla con
  los nombres en `deploy/.env.example`. La service key de Supabase solo existe en Render y aquí.
- No redimensionar el VPS (gama CX/CAX no disponible y con subidas en 2026).

## Estructura en disco

```
/opt/csfinance/
  .env            chmod 600
  app/            clon de LoginCsFinance (deploy/ dentro)
  tls/            <TS_HOSTNAME>.crt / .key de `tailscale cert`
  backups/        pg_dump diarios (los 3 más recientes) + backup.log
```

## Instalación (una vez)

1. Tailscale: `tailscale up`; anotar `tailscale ip -4` (→ `TAILSCALE_IP`) y el nombre MagicDNS
   (→ `TS_HOSTNAME`). Activar HTTPS en el tailnet y emitir el certificado:
   `tailscale cert --cert-file /opt/csfinance/tls/$TS_HOSTNAME.crt --key-file /opt/csfinance/tls/$TS_HOSTNAME.key $TS_HOSTNAME`.
   Caduca a los 90 días: cron mensual que lo reemite y hace `docker compose restart nginx`.
2. `cp deploy/.env.example /opt/csfinance/.env && chmod 600 /opt/csfinance/.env` y rellenar.
3. Arrancar: `docker compose --env-file /opt/csfinance/.env -f deploy/compose.yml up -d`.
   El primer arranque de Timescale crea el rol `worker` y el esquema (`deploy/vps/initdb/`).
4. Backups: cron de root `15 3 * * * /opt/csfinance/app/deploy/vps/backup.sh >> /opt/csfinance/backups/backup.log 2>&1`.

### Checklist ufw / Tailscale

- [ ] `ufw default deny incoming` y `ufw default allow outgoing`.
- [ ] `ufw allow in on tailscale0` (todo lo del tailnet) y SSH **solo** por Tailscale
      (`ufw delete allow OpenSSH` cuando el acceso por tailnet esté probado).
- [ ] `ufw allow 41641/udp` (WireGuard directo de Tailscale; sin él va por DERP, más lento).
- [ ] ⚠️ Docker se salta ufw con los `ports:` publicados: por eso el único publish está atado a
      `${TAILSCALE_IP}` y nunca a todas las interfaces. Revisar `docker ps` tras cada cambio.
- [ ] Desde fuera del tailnet: `nmap -Pn -p- <IP pública>` → solo lo que ya había (SSH si sigue).

## Verificación (criterio de COST-01)

```bash
C="docker compose --env-file /opt/csfinance/.env -f deploy/compose.yml"
$C ps                                                    # todo healthy
docker ps --format '{{.Names}} {{.Ports}}'                # solo nginx con <TAILSCALE_IP>:443
$C exec valkey sh -c 'REDISCLI_AUTH=$VALKEY_PASSWORD valkey-cli ping'          # PONG
$C exec timescaledb psql -U postgres -d csfinance -c \
  "select hypertable_name from timescaledb_information.hypertables"             # market_quotes, market_ref
curl -s https://$TS_HOSTNAME/healthz                     # ok (desde el tailnet)
/opt/csfinance/app/deploy/vps/backup.sh                  # backup ok …
```

Probado en local el 2026-10-13 (Docker, `TAILSCALE_IP=127.0.0.1`, certificado autofirmado):
cuatro servicios healthy, 2 hypertables + 2 agregados continuos + 8 políticas (columnstore,
retención, refresco), `worker` sin permisos en `public` ni en la BD `postgres`, `FLUSHALL`
deshabilitado, `noeviction`, Valkey sin contraseña → `NOAUTH`, Nginx sirve `/healthz` y Kuma,
rechaza el handshake TLS con otro Host, y un dump se restaura entero. **Falta en el VPS real:**
el `nmap` desde fuera del tailnet y el acceso por la IP de Tailscale.

## Esquema

`deploy/vps/schema.sql` es idempotente. Para aplicar un cambio sin recrear el volumen:

```bash
$C exec -T timescaledb psql -U postgres -d csfinance -v ON_ERROR_STOP=1 -c "set role worker" -f - \
    < /opt/csfinance/app/deploy/vps/schema.sql
```

⚠️ **No usar `-f /schema/schema.sql`** (el fichero montado en el contenedor): `./vps/schema.sql` se monta
como **fichero**, y un `git pull` que lo cambie escribe un inode nuevo que el contenedor no ve. El
2026-10-16 así se aplicó una versión vieja sin `market_latest` y el worker nuevo falló dos ticks con
`UndefinedTableError`. El fichero del host por stdin es siempre el del repo. Comprobar al final con
`\d <tabla nueva>` o con la salida (`CREATE TABLE`, `INSERT 0 n`).

Cuando un cambio de código depende de un objeto nuevo del esquema, **primero el esquema y después
`up -d --build`**: el worker viejo ignora la tabla nueva, pero el nuevo falla sin ella. Ejemplo:
`market_latest` (2026-10-16): su relleno inicial desde `market_quotes` tarda ~1 min con 8,6 M de
filas y solo se ejecuta si la tabla está vacía. Comprobar después que `compute_reference` vuelve a
UP en Kuma en el siguiente cuarto de hora (2, 17, 32, 47).

### Cambiar una política (retención, columnstore, chunk)

Las políticas de `schema.sql` llevan `if_not_exists => true`: **relanzar el fichero no cambia una
política que ya existe**, ni da error. Un valor nuevo se aplica a mano, como `worker`, y además se
edita `schema.sql` para que una instalación desde cero nazca igual. Así se aplicó COST-15 el
2026-11-15 (el disco llegó al 100 % con 400 días de bruto; BD estimada en régimen: ~29 G → ~7 G):

```bash
$C exec -T timescaledb psql -U postgres -d csfinance -v ON_ERROR_STOP=1 <<'SQL'
set role worker;
set search_path = worker, public;
select remove_retention_policy('market_quotes');
select add_retention_policy('market_quotes', drop_after => interval '90 days');
select remove_retention_policy('market_ref');
select add_retention_policy('market_ref', drop_after => interval '90 days');
call remove_columnstore_policy('market_quotes');
call add_columnstore_policy('market_quotes', after => interval '2 days');
call remove_columnstore_policy('market_ref');
call add_columnstore_policy('market_ref', after => interval '2 days');
select set_chunk_time_interval('market_ref', interval '1 day');   -- solo chunks nuevos
alter materialized view market_daily set (timescaledb.enable_columnstore = true);
alter materialized view market_ref_daily set (timescaledb.enable_columnstore = true);
call add_columnstore_policy('market_daily', after => interval '7 days');
call add_columnstore_policy('market_ref_daily', after => interval '7 days');
SQL
```

Comprobar con:

```bash
$C exec -T timescaledb psql -U postgres -d csfinance -c "select job_id, proc_name, hypertable_name, config
  from timescaledb_information.jobs where hypertable_schema in ('worker', '_timescaledb_internal')
  order by hypertable_name, proc_name"
```

Tienen que salir 10 jobs: retención a 90 d en el bruto y 400 d en los agregados, columnstore a
2 d (bruto) y 7 d (agregados) y los dos refrescos. ⚠️ Bajar una retención **borra datos** en la
siguiente ejecución del job: antes, un backup restaurable (§ Restaurar un backup).

## Restaurar un backup

El `pg_dump` avisa de FK circulares en el catálogo de Timescale: es normal, pero la restauración
tiene que ir entre `timescaledb_pre_restore()` y `timescaledb_post_restore()`, **en un solo hilo**
(con `-j 4` falla la FK `dimension_slice_chunk_id_fkey`) y con el rol `worker` ya creado (los jobs
de Timescale son suyos: sin él, `COPY failed for table "bgw_job": role "worker" does not exist`).
En el VPS el rol existe; en otra máquina, `create role worker` antes. Probado el 2026-12-10 en
Docker Desktop con el dump de ese día: 6,5 min y recuentos idénticos a producción (COST-15).

```bash
$C exec -T timescaledb createdb -U postgres restaurada
$C exec -T timescaledb psql -U postgres -d restaurada -c "create extension if not exists timescaledb; select timescaledb_pre_restore();"
$C exec -T timescaledb pg_restore -U postgres -d restaurada < /opt/csfinance/backups/csfinance-AAAA-MM-DD.dump
$C exec -T timescaledb psql -U postgres -d restaurada -c "select timescaledb_post_restore();"
$C exec -T timescaledb psql -U postgres -d restaurada -c \
  "select hypertable_name, pg_size_pretty(hypertable_size(format('%I.%I', hypertable_schema, hypertable_name)))
   from timescaledb_information.hypertables"                                  # las 4, con tamaño
$C exec -T timescaledb dropdb -U postgres restaurada                          # al terminar, siempre
```

⚠️ **Espacio:** la BD restaurada ocupa lo mismo que la viva (no lo que el dump), y en el mismo disco.
Antes de restaurar en el VPS, `df -h /` tiene que dar más del doble de `select
pg_size_pretty(pg_database_size('csfinance'))`; si no, restaurar en otra máquina (el dump viaja
cifrado o por el tailnet: contiene inventarios y SteamIDs). Restaurar con el disco justo repetiría
la caída del 2026-11-12 (COST-15).

**Backups (`backup.sh`, COST-15):** no vuelca si el espacio libre no llega a 2 × el último dump
(`backup ABORTADO` en `backup.log`); borra el `.part` si el volcado falla (`backup FALLIDO`) y los
huérfanos al empezar. Tras cada dump bueno lo sube **cifrado con restic** a la Storage Box
(`u746264`, BX11, Helsinki; alias `storagebox` en `/root/.ssh/config`, clave
`/root/.ssh/storagebox`, puerto 23) y aplica allí la retención: 7 diarios, 4 semanales y 6
mensuales. En local queda **un** dump (`BACKUP_KEEP=1`). Si la subida falla, `backup OFFSITE
FALLIDO` y no rota nada en local. Probado en `tests/test_backup_sh.py` (`deploy/vps/test-backup.sh`,
con `docker` y `restic` falsos). Si `KUMA_PUSH_TOKENS` trae `backup=<token>`, avisa a Kuma (monitor
push `backup`, intervalo 26 h); sin él, solo `backup.log`.

⚠️ **La contraseña del repositorio** está en `/root/.restic-pass` (600) **y en el gestor de
contraseñas de Marc**. Sin ella los backups no se pueden descifrar: perder el VPS sin esa copia es
perderlo todo. La ruta del repositorio es **relativa** (`sftp:storagebox:csfinance`): el SFTP de la
Storage Box es un chroot y `/csfinance` da `SSH_FX_FAILURE`.

```bash
R="restic -r sftp:storagebox:csfinance --password-file /root/.restic-pass"
sudo $R snapshots                                   # qué hay fuera
sudo $R check                                       # integridad del repositorio
sudo $R restore latest --target /tmp/r              # trae el último dump a /tmp/r/opt/csfinance/backups/
```

Para restaurar la BD a partir de ese dump, § Restaurar un backup (y su aviso de espacio).

## Operación

- Logs: `$C logs -f --tail=200 <servicio>` (rotados a 3 × 10 MB por servicio).
- Actualizar: `git -C /opt/csfinance/app pull && $C up -d --build`.
- Uptime Kuma: `https://$TS_HOSTNAME:$NGINX_PORT/` desde el tailnet. Nueve monitores **push** (uno por job del
  worker más `noop` e `inventory`; intervalo ≈ 2× la cadencia, `maxretries` 1, regla en «Alertas») y el de
  **disco** (abajo).
  COST-04 añade dos push más: `steam_topn` (cada hora, intervalo 7 200 s) y `steam_priceoverview`
  (`STEAM_PRICEOVERVIEW_CRON`, por defecto cada 30 min → intervalo 4 500 s); sus tokens van en
  `KUMA_PUSH_TOKENS` con esos nombres. Un 429 de Steam deja `steam_priceoverview` en DOWN mientras dure el
  cooldown (1 h, ×2 por reincidencia): es la señal, no un fallo. Steam da ~100–150 `priceoverview` por cubo
  (IP + `Accept-Encoding`) y ventana de horas: el ritmo (`STEAM_PRICEOVERVIEW_PER_TICK`, cron, presupuesto)
  medido el 2026-10-17: 55 peticiones hasta el 429 y ~2 h de silencio para volver (363/día; fórmula en
  `worker/settings.py`), así que los defectos (2 cada 30 min) valen y el cooldown del primer 429 es de 2 h.
  `STEAM_PRICEOVERVIEW_PER_TICK=0` en el `.env` para el job si hay que medir otra vez (nadie sondea mientras).
  COST-05 añade tres push más: `compute_rankings` (cada 15 min → 2 250 s), `compute_index` (cada hora →
  9 000 s) y `daily_close` (00:05 → 216 000 s). Escriben en las tablas sombra `*_own` de Supabase
  (`docs/sql/market_rankings_own.sql`, aplicado con el conector); no hay esquema nuevo en la Timescale.
  Comparación diaria con las tablas de steamwebapi: SQL al final de ese fichero.
- Alertas (COST-08): una notificación de Kuma (Telegram o email, creada en la UI con «Default enabled» y
  «Apply on all existing monitors») enlazada a todos los monitores. Comprobar el enlace en la sqlite, no en la
  UI: `docker exec csfinance-uptime-kuma-1 sqlite3 /app/data/kuma.db 'select count(*) from monitor_notification'`
  tiene que dar el número de monitores. Canal real: Discord, con las notificaciones del canal activas en el móvil.
  **Regla de los monitores de jobs (OBS-06):** Kuma avisa solo al *cambiar* de estado, así que con
  `resend_interval` 0 un job caído durante días da **un** mensaje (COST-21: `compute_index` cayó el 07-12, llegó
  un aviso a Discord y se perdió entre ~160 falsos DOWN al mes de los jobs de 15 min con intervalo 1 200 s).
  Por eso: intervalo ≈ 2× la cadencia (jobs de 15 min: 1 800 s), Retries 1, reintento 900 s, y «Resend
  Notification if Down X times» ≈ 24 h / intervalo. Comprobarlo:
  `docker exec csfinance-uptime-kuma-1 sqlite3 /app/data/kuma.db 'select name,interval,maxretries,retry_interval,resend_interval from monitor'`.
  Prueba: `$C stop worker`, esperar a que `noop` pase a DOWN (150 s de
  intervalo + 1 reintento ≈ 5 min), `$C start worker` → llegan el aviso de DOWN y el de UP.
- Disco (COST-08): `deploy/vps/disk-check.sh` empuja `up`/`down` al monitor push `disk` según `df /` supere el
  90 % (`DISK_MAX_PCT`; era 80 hasta COST-15: el régimen normal del host es 82-89 % y el monitor se
  quedaba en `down` fijo). 90 avisa antes del ~94 % en que `backup.sh` aborta por no tener 2× el dump libre. Lo lanza un cron de root cada 5 min (línea en la cabecera del script); el token va en
  `KUMA_PUSH_TOKENS` como `disk=<token>`. Si el disco ya está por encima al instalarlo, el primer aviso es real:
  la mitad del uso es de otros stacks del host (IRIS/n8n), no del worker.

## Incidencias (COST-08)

Primero mirar **qué edad tienen los datos** y **qué dice el worker**, en este orden:

```bash
curl -s https://cs-finance-api.onrender.com/ | jq .market_age_min   # minutos desde la última escritura en market_current
$C ps                                                              # worker, scheduler, inventory: Up y healthy
$C logs --since=2h worker | grep -E '\[source-health\]|\[breaker\]|\[market-sync\]'
```

`[source-health]` solo escribe cuando una fuente cambia de estado (`state=fail error=…` / `state=ok tras N fallos`)
y `[breaker]` cuando un host abre o cierra el circuito, así que pocas líneas bastan para saber desde cuándo.
`market_age_min` lo cachea Render 60 s y vale `null` si Supabase no responde. El monitor HTTP de Kuma avisa a partir
de 60 min.

### El worker no escribe (`market_age_min` crece)

1. `$C ps`: si `worker` o `scheduler` no están `Up`, `$C up -d` y mirar `$C logs --tail=200 <servicio>`.
   Sin `scheduler` no se encola nada aunque `worker` esté vivo.
2. Si están `Up`: buscar `[market-sync] job=compute_reference` en los logs. Un error repetido ahí es el que
   para `market_current`; las fuentes pueden estar bien.
3. Disco lleno (monitor `disk`): Timescale deja de aceptar escrituras. Liberar espacio (dumps viejos de
   `/opt/csfinance/backups`) antes de reiniciar nada.
4. Mientras tanto la app sirve el último precio sin error: no hace falta tocar Render salvo que vaya para largo
   (horas). Ya no hay marcha atrás a steamwebapi (abajo).
5. Si la parada cruzó las **00:05 UTC**, ese día no hay cierre en el histórico: `daily_close` no recupera
   ejecuciones perdidas. Relanzarlo a mano lo rellena, porque siempre calcula el día anterior y escribe
   con upsert (pasó el 2026-12-07, tras la prueba de C3):

   ```bash
   $C exec -T scheduler python -c "import asyncio; from worker.broker import broker; from worker.jobs.rankings import daily_close as job; exec('async def m():\n    await broker.startup(); await job.kiq(); await broker.shutdown()'); asyncio.run(m())"
   ```

   Sirve para cualquier job: cambiar el import (`from worker.jobs.market_sync import fx_daily as job`, …).
   Tiene que ir en **una sola línea**, con `\n` dentro de `exec(...)`: la versión anterior partía la cadena
   de `exec('…')` en varias líneas y Python la rechaza con `SyntaxError: unterminated string literal`
   (COST-22, 2026-12-17).

   Solo sirve el mismo día de la parada: al día siguiente calcularía otro día. Para un día más antiguo hay que
   llamar a `run_daily_close` con la fecha.

### Skinport en 429, bloqueado o sin permiso (COST-13)

- Un 429 no abre el breaker (lo gestiona el cooldown del gate); un 5xx o la red, sí, a los 5 fallos seguidos
  (`[breaker] host=api.skinport.com closed -> open`, reintenta a los 300 s).
- La referencia se calcula con las fuentes que queden (market.csgo, csgotrader): baja `ref_confidence`, no se para.
  `market_age_min` sigue sano, así que el aviso es el monitor push del job de Skinport.
- Si el corte viene de Skinport (respuesta negativa a COST-13 o bloqueo persistente), no hay flag para apagarla
  todavía: abrir issue para la fuente opcional y revisar el índice, que usa `skinport_sales`.

### Steam bloquea la IP (COST-14)

Ya ocurrió: Steam bloquea el rango de Hetzner. La respuesta es el modo `client` (`INVENTORY_SOURCE=client` en Render):
el móvil descarga su inventario y lo sube a `POST /inventory/upload`. El worker no habla con Steam para precios.

### Marcha atrás del corte de precios

**Ya no existe.** Desde el 2026-11-29 steamwebapi está en el plan Free (10 peticiones al mes), así que volver a
`PRICE_SOURCE=steamwebapi` dejaría la app sin precios. Los problemas tras el corte se arreglan hacia delante.
El mecanismo, por si se contratara un plan de pago: `PRICE_SOURCE=steamwebapi` en Render y reactivar los workflows
`cap-tick`, `market-tick` y `price-tick` (`gh workflow enable <nombre>`). Detalle en `docs/configuration.md` § `PRICE_SOURCE`.

### Supabase pausado o caído

- Síntomas: `market_age_min: null` en `GET /`, `[source-health] … state=fail` en los jobs que escriben en Supabase
  (`compute_reference`, `compute_rankings`, `compute_index`) y, con `PRICE_SOURCE=own`, la app sirve la caché
  caducada o responde 503.
- El plan gratuito pausa el proyecto tras días sin actividad: reactivarlo desde el panel de Supabase
  (proyecto `cs-finance`). El worker reintenta solo en el siguiente tick; no hay que reiniciarlo.
- La Timescale del VPS sigue guardando cotizaciones durante la caída: al volver Supabase, el siguiente
  `compute_reference` vuelve a escribir las filas que cambiaron.
