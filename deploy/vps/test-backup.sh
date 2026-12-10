#!/bin/sh
# Prueba de backup.sh con un `docker` falso en el PATH. Uso: sh test-backup.sh <ruta a backup.sh>
set -u
SCRIPT=$1
T=$(mktemp -d)
mkdir -p "$T/bin" "$T/b"
cat > "$T/bin/docker" <<'EOF'
#!/bin/sh
case "${FAKE_DUMP:-ok}" in
  ok)   printf 'DUMP' ;;
  fail) printf 'medio'; exit 3 ;;
esac
EOF
chmod +x "$T/bin/docker"
# restic falso: apunta cada llamada (subcomando) y falla si FAKE_RESTIC lo pide.
cat > "$T/bin/restic" <<'EOF2'
#!/bin/sh
for a in "$@"; do case "$a" in backup|forget) echo "$a" >> "$T_CALLS" ;; esac; done
case "${FAKE_RESTIC:-ok}" in
  ok) exit 0 ;;
  fail-backup) for a in "$@"; do [ "$a" = backup ] && exit 1; done; exit 0 ;;
  fail-forget) for a in "$@"; do [ "$a" = forget ] && exit 1; done; exit 0 ;;
esac
EOF2
chmod +x "$T/bin/restic"
fail=0
check() { if eval "$2"; then echo "ok   $1"; else echo "FAIL $1"; fail=1; fi; }
run() { : > "$T/calls"; PATH="$T/bin:$PATH" T_CALLS="$T/calls" BACKUP_DIR="$T/b" CSFINANCE_ENV_FILE=/dev/null \
    BACKUP_RESTIC_PASSWORD_FILE=/dev/null "$@" sh "$SCRIPT" >"$T/out" 2>&1; echo $? >"$T/rc"; }
TODAY=$(date +%F)

# 1. Volcado que falla: sale con error, no queda .part y el log lo dice.
FAKE_DUMP=fail BACKUP_MIN_FREE_KB=1 run env
check "fallo: rc != 0" '[ "$(cat $T/rc)" != 0 ]'
check "fallo: sin .part" '! ls $T/b/*.part >/dev/null 2>&1'
check "fallo: log FALLIDO" 'grep -q FALLIDO $T/out'

# 2. .part huérfano de una ejecución anterior: se borra.
touch "$T/b/csfinance-2026-01-01.dump.part"
FAKE_DUMP=ok BACKUP_MIN_FREE_KB=1 run env
check "ok: rc 0" '[ "$(cat $T/rc)" = 0 ]'
check "ok: dump de hoy" '[ "$(cat $T/b/csfinance-$TODAY.dump)" = DUMP ]'
check "ok: huérfano borrado" '[ ! -e $T/b/csfinance-2026-01-01.dump.part ]'

# 3. Rotación con BACKUP_KEEP=3: con 5 dumps viejos + el nuevo, quedan 3 y el de hoy entre ellos.
for d in 01 02 03 04 05; do echo x > "$T/b/csfinance-2026-10-$d.dump"; touch -d "2026-10-$d" "$T/b/csfinance-2026-10-$d.dump"; done
touch "$T/b/csfinance-$TODAY.dump"
FAKE_DUMP=ok BACKUP_MIN_FREE_KB=1 BACKUP_KEEP=3 run env
check "rotación: quedan 3" '[ "$(ls $T/b/*.dump | wc -l)" -eq 3 ]'
check "rotación: hoy sigue" '[ -e $T/b/csfinance-$TODAY.dump ]'
check "rotación: borra el más viejo" '[ ! -e $T/b/csfinance-2026-10-01.dump ]'

# 4. Espacio insuficiente: aborta sin llamar a pg_dump y sin tocar los dumps existentes.
before=$(ls "$T/b" | sort)
FAKE_DUMP=ok BACKUP_MIN_FREE_KB=999999999999 run env
check "espacio: rc != 0" '[ "$(cat $T/rc)" != 0 ]'
check "espacio: log ABORTADO" 'grep -q ABORTADO $T/out'
check "espacio: dumps intactos" '[ "$(ls $T/b | sort)" = "$before" ]'

# 5. Offsite (COST-15): sube y aplica retención; por defecto queda UN dump local.
FAKE_DUMP=ok BACKUP_MIN_FREE_KB=1 run env
check "offsite: rc 0" '[ "$(cat $T/rc)" = 0 ]'
check "offsite: backup y forget" '[ "$(cat $T/calls | tr "\n" " ")" = "backup forget " ]'
check "offsite: queda 1 dump local" '[ "$(ls $T/b/*.dump | wc -l)" -eq 1 ]'
check "offsite: log + offsite" 'grep -q "backup ok.*+ offsite" $T/out'

# 6. La subida falla: rc != 0, no se rota nada en local y el log lo dice.
echo x > "$T/b/csfinance-2026-09-01.dump"; touch -d 2026-09-01 "$T/b/csfinance-2026-09-01.dump"
FAKE_DUMP=ok FAKE_RESTIC=fail-backup BACKUP_MIN_FREE_KB=1 run env
check "offsite falla: rc != 0" '[ "$(cat $T/rc)" != 0 ]'
check "offsite falla: log" 'grep -q "OFFSITE FALLIDO" $T/out'
check "offsite falla: no rota" '[ -e $T/b/csfinance-2026-09-01.dump ]'
check "offsite falla: sin forget" '! grep -q forget $T/calls'

# 7. Falla la retención: rc != 0 y tampoco rota.
FAKE_DUMP=ok FAKE_RESTIC=fail-forget BACKUP_MIN_FREE_KB=1 run env
check "forget falla: rc != 0" '[ "$(cat $T/rc)" != 0 ]'
check "forget falla: no rota" '[ -e $T/b/csfinance-2026-09-01.dump ]'

# 8. BACKUP_OFFSITE=0: no llama a restic (instalación sin Storage Box).
FAKE_DUMP=ok BACKUP_OFFSITE=0 BACKUP_MIN_FREE_KB=1 run env
check "sin offsite: rc 0" '[ "$(cat $T/rc)" = 0 ]'
check "sin offsite: restic no se llama" '[ ! -s $T/calls ]'

rm -rf "$T"
exit $fail
