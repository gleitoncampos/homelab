#!/bin/bash
# Backup C1 na nuvem: restic num repositório do Google Drive (backend rclone).
# Gerido pelo playbooks/11-backup-nuvem.yml; gate em tests/gates_backup_nuvem.py.
#
#   backup-nuvem arquivos   unlock (lock órfão), pasta BACKUP_ORIGEM só com
#                           BACKUP_MOUNTPOINT montado, forget --prune (todos os
#                           hosts) e a métrica de idade de cada host de
#                           BACKUP_HOSTS_ESPERADOS em BACKUP_TEXTFILE (0 = nunca
#                           gravou, para o alerta de atraso disparar).
#   backup-nuvem securo     pg_dump do serviço Swarm BACKUP_ORIGEM, por
#                           --stdin-from-command: dump com rc != 0 não vira snapshot.
#
# --retry-lock: os dois timers com Persistent=true disparam juntos depois de
# uma queda; sem ele um sai com "already locked" e só tenta em 24 h.
#
# Saída: 0 sucesso (rc 3 do restic, snapshot com arquivo ilegível, é aviso);
# 2 pré-condição (sem mountpoint, sem container); outro, falha. Falha do
# forget não impede a métrica: o snapshot do dia já está gravado.
set -euo pipefail

# shellcheck disable=SC1090
. "${BACKUP_ENV:-/etc/backup-nuvem/env}"
export RESTIC_REPOSITORY RESTIC_PASSWORD_FILE RCLONE_CONFIG

modo="${1:-}"
case "$modo" in
  arquivos)
    if ! mountpoint -q "$BACKUP_MOUNTPOINT"; then
      echo "backup-nuvem: $BACKUP_MOUNTPOINT não está montado; nada enviado" >&2
      exit 2
    fi
    restic unlock
    rc=0
    restic backup --retry-lock 30m --host "$BACKUP_HOST" "$BACKUP_ORIGEM" || rc=$?
    if [ "$rc" -eq 3 ]; then
      echo "backup-nuvem: aviso: snapshot gravado, mas algum arquivo de $BACKUP_ORIGEM não foi lido" >&2
    elif [ "$rc" -ne 0 ]; then
      exit "$rc"
    fi
    rc_forget=0
    restic forget --retry-lock 30m --keep-daily 7 --keep-weekly 4 --keep-monthly 6 --group-by host --prune ||
      rc_forget=$?
    tmp="$(mktemp "${BACKUP_TEXTFILE}.XXXXXX")"
    trap 'rm -f "$tmp"' EXIT
    {
      echo "# HELP homelab_backup_nuvem_ultimo_snapshot_timestamp Hora do snapshot restic mais novo, por host."
      echo "# TYPE homelab_backup_nuvem_ultimo_snapshot_timestamp gauge"
      # Epoch antes de comparar: o texto RFC 3339 com fusos diferentes não ordena.
      restic snapshots --json | jq -r '.[] | "\(.hostname) \(.time)"' |
        while read -r host hora; do echo "$host $(date -d "$hora" +%s)"; done |
        awk -v esperados="$BACKUP_HOSTS_ESPERADOS" '
          $2 > m[$1] { m[$1] = $2 }
          END {
            n = split(esperados, e, " ")
            for (i = 1; i <= n; i++)
              printf "homelab_backup_nuvem_ultimo_snapshot_timestamp{host=\"%s\"} %d\n", e[i], (e[i] in m ? m[e[i]] : 0)
          }'
    } > "$tmp"
    chmod 0644 "$tmp"
    mv "$tmp" "$BACKUP_TEXTFILE"
    exit "$rc_forget"
    ;;
  securo)
    # Label exata do serviço: o filtro name= casa por substring.
    id="$(docker ps -q -f "label=com.docker.swarm.service.name=$BACKUP_ORIGEM" | head -1)"
    if [ -z "$id" ]; then
      echo "backup-nuvem: container $BACKUP_ORIGEM não está neste host; nada enviado" >&2
      exit 2
    fi
    restic backup --retry-lock 30m --stdin-filename securo.dump --host "$BACKUP_HOST" --stdin-from-command -- docker exec "$id" pg_dump -Fc -U postgres securo
    ;;
  *)
    echo "uso: backup-nuvem arquivos|securo" >&2
    exit 2
    ;;
esac
