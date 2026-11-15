#!/bin/sh
# pg_dump nocturno de la Timescale del worker (COST-01). Cron del host, como root:
#   15 3 * * * /opt/csfinance/app/deploy/vps/backup.sh >> /opt/csfinance/backups/backup.log 2>&1
# Formato custom (-Fc): se restaura con pg_restore (runbook § Restaurar un backup).
#
# COST-15: el 2026-11-12 un dump de ~660 M con el disco al 99 % llenó el disco y tumbó la BD, y
# los .part de los volcados fallidos no se borraban nunca. Por eso:
#   - no vuelca si el espacio libre no llega a 2 × el último dump (mínimo BACKUP_MIN_FREE_KB);
#   - el .part se borra siempre que el volcado no termine (trap), y los huérfanos al empezar;
#   - conserva los BACKUP_KEEP dumps más recientes (3), y solo tras uno nuevo bueno.
# Los dumps viven en el mismo disco que los datos: no sustituyen a una copia fuera del VPS.
set -eu
DIR=${BACKUP_DIR:-/opt/csfinance/backups}
KEEP=${BACKUP_KEEP:-3}
MIN_FREE_KB=${BACKUP_MIN_FREE_KB:-1048576}
COMPOSE="docker compose --env-file ${CSFINANCE_ENV_FILE:-/opt/csfinance/.env} -f $(dirname "$0")/../compose.yml"
mkdir -p "$DIR"
umask 077
OUT="$DIR/csfinance-$(date +%F).dump"

# Restos de ejecuciones que murieron sin llegar al trap (kill -9, reinicio): nunca valen nada.
rm -f "$DIR"/csfinance-*.dump.part

LAST=$(ls -1t "$DIR"/csfinance-*.dump 2>/dev/null | head -1)
NEED_KB=$MIN_FREE_KB
if [ -n "$LAST" ]; then
    TWICE_KB=$(( $(du -k "$LAST" | cut -f1) * 2 ))
    if [ "$TWICE_KB" -gt "$NEED_KB" ]; then NEED_KB=$TWICE_KB; fi
fi
FREE_KB=$(df -Pk "$DIR" | awk 'NR == 2 { print $4 }')
if [ "$FREE_KB" -lt "$NEED_KB" ]; then
    echo "$(date -Is) backup ABORTADO: libres ${FREE_KB} KB < ${NEED_KB} KB necesarios en $DIR"
    exit 1
fi

trap 'st=$?; rm -f "$OUT.part"; [ "$st" -eq 0 ] || echo "$(date -Is) backup FALLIDO (salida $st)"' EXIT
trap 'exit 1' HUP INT TERM
$COMPOSE exec -T timescaledb pg_dump -U postgres -d csfinance -Fc > "$OUT.part"
mv "$OUT.part" "$OUT"

# Rotación por número, no por edad: -mtime +7 dejaba 8 dumps. Nombres sin espacios (fecha ISO).
ls -1t "$DIR"/csfinance-*.dump | tail -n +"$((KEEP + 1))" | xargs -r rm -f
echo "$(date -Is) backup ok $(du -h "$OUT" | cut -f1) $OUT"
