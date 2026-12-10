#!/bin/sh
# pg_dump nocturno de la Timescale del worker (COST-01). Cron del host, como root:
#   15 3 * * * /opt/csfinance/app/deploy/vps/backup.sh >> /opt/csfinance/backups/backup.log 2>&1
# Formato custom (-Fc): se restaura con pg_restore (runbook § Restaurar un backup).
#
# COST-15: el 2026-11-12 un dump de ~660 M con el disco al 99 % llenó el disco y tumbó la BD, y
# los .part de los volcados fallidos no se borraban nunca. Por eso:
#   - no vuelca si el espacio libre no llega a 2 × el último dump (mínimo BACKUP_MIN_FREE_KB);
#   - el .part se borra siempre que el volcado no termine (trap), y los huérfanos al empezar;
#   - conserva los BACKUP_KEEP dumps locales más recientes, y solo tras uno nuevo bueno.
#
# COST-15 (2026-12-10): copia fuera del VPS. Tras cada dump bueno, restic lo sube cifrado a la
# Storage Box (alias `storagebox` en /root/.ssh/config; repositorio relativo al home del chroot) y
# aplica la retención allí (7 diarios, 4 semanales, 6 mensuales). Con eso basta UN dump local, para
# restaurar rápido. Si la subida falla, no se rota nada en local (mejor disco lleno que sin copias)
# y sale con error. La contraseña del repositorio vive en BACKUP_RESTIC_PASSWORD_FILE (root, 600)
# y en el gestor de contraseñas de Marc: sin ella los backups no se pueden descifrar.
# Si KUMA_PUSH_TOKENS del .env trae `backup=<token>`, avisa a Uptime Kuma: up si todo fue bien.
set -eu
DIR=${BACKUP_DIR:-/opt/csfinance/backups}
KEEP=${BACKUP_KEEP:-1}
MIN_FREE_KB=${BACKUP_MIN_FREE_KB:-1048576}
OFFSITE=${BACKUP_OFFSITE:-1}
RESTIC_REPO=${BACKUP_RESTIC_REPO:-sftp:storagebox:csfinance}
RESTIC_PASS=${BACKUP_RESTIC_PASSWORD_FILE:-/root/.restic-pass}
ENV_FILE=${CSFINANCE_ENV_FILE:-/opt/csfinance/.env}
COMPOSE="docker compose --env-file $ENV_FILE -f $(dirname "$0")/../compose.yml"
mkdir -p "$DIR"
umask 077
OUT="$DIR/csfinance-$(date +%F).dump"

# Latido a Kuma (monitor push `backup`). Sin token, no hace nada; un fallo del aviso no tumba el backup.
kuma() {
    token=$(sed -nE 's/^KUMA_PUSH_TOKENS=(.*,)?backup=([^,]*).*/\2/p' "$ENV_FILE" 2>/dev/null || true)
    [ -n "$token" ] || return 0
    $COMPOSE exec -T uptime-kuma curl -fsS -G "http://127.0.0.1:3001/api/push/$token" \
        --data-urlencode "status=$1" --data-urlencode "msg=$2" >/dev/null 2>&1 || true
}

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
    kuma down "sin espacio para el dump"
    exit 1
fi

trap 'st=$?; rm -f "$OUT.part"; [ "$st" -eq 0 ] || { echo "$(date -Is) backup FALLIDO (salida $st)"; kuma down "backup fallido ($st)"; }' EXIT
trap 'exit 1' HUP INT TERM
$COMPOSE exec -T timescaledb pg_dump -U postgres -d csfinance -Fc > "$OUT.part"
mv "$OUT.part" "$OUT"

if [ "$OFFSITE" = 1 ]; then
    R="restic -r $RESTIC_REPO --password-file $RESTIC_PASS"
    if ! $R backup --quiet --tag csfinance "$OUT"; then
        echo "$(date -Is) backup OFFSITE FALLIDO: el dump se queda en local y no se rota nada"
        exit 2
    fi
    if ! $R forget --quiet --tag csfinance --keep-daily 7 --keep-weekly 4 --keep-monthly 6 --prune; then
        echo "$(date -Is) backup: subido, pero la retención de restic falló (revisar el repositorio)"
        exit 2
    fi
fi

# Rotación por número, no por edad: -mtime +7 dejaba 8 dumps. Nombres sin espacios (fecha ISO).
ls -1t "$DIR"/csfinance-*.dump | tail -n +"$((KEEP + 1))" | xargs -r rm -f
echo "$(date -Is) backup ok $(du -h "$OUT" | cut -f1) $OUT$( [ "$OFFSITE" = 1 ] && echo ' + offsite')"
kuma up "ok $(du -h "$OUT" | cut -f1)"
