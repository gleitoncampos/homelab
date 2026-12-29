#!/bin/bash
# Backup C1 na nuvem: restic num repositório do Google Drive (backend rclone).
# Gerido pelo playbooks/11-backup-nuvem.yml; gate em tests/gates_backup_nuvem.py.
#
#   backup-nuvem arquivos   pasta BACKUP_ORIGEM, só com BACKUP_MOUNTPOINT montado;
#                           depois unlock, forget --prune (todos os hosts) e a
#                           métrica de idade por host em BACKUP_TEXTFILE.
#   backup-nuvem securo     pg_dump do container BACKUP_ORIGEM, por
#                           --stdin-from-command: dump com rc != 0 não vira snapshot.
#
# Saída: 0 sucesso; 2 pré-condição (sem mountpoint, sem container); outro, falha.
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
    restic backup --host "$BACKUP_HOST" "$BACKUP_ORIGEM"
    restic unlock
    restic forget --keep-daily 7 --keep-weekly 4 --keep-monthly 6 --group-by host --prune
    tmp="$(mktemp "${BACKUP_TEXTFILE}.XXXXXX")"
    {
      echo "# HELP homelab_backup_nuvem_ultimo_snapshot_timestamp Hora do snapshot restic mais novo, por host."
      echo "# TYPE homelab_backup_nuvem_ultimo_snapshot_timestamp gauge"
      # Epoch antes de comparar: o texto RFC 3339 com fusos diferentes não ordena.
      restic snapshots --json | jq -r '.[] | "\(.hostname) \(.time)"' |
        while read -r host hora; do echo "$host $(date -d "$hora" +%s)"; done |
        awk '$2 > m[$1] { m[$1] = $2 } END { for (h in m) printf "homelab_backup_nuvem_ultimo_snapshot_timestamp{host=\"%s\"} %d\n", h, m[h] }'
    } > "$tmp"
    chmod 0644 "$tmp"
    mv "$tmp" "$BACKUP_TEXTFILE"
    ;;
  securo)
    id="$(docker ps -q -f "name=$BACKUP_ORIGEM" | head -1)"
    if [ -z "$id" ]; then
      echo "backup-nuvem: container $BACKUP_ORIGEM não está neste host; nada enviado" >&2
      exit 2
    fi
    restic backup --stdin-filename securo.dump --host "$BACKUP_HOST" --stdin-from-command -- docker exec "$id" pg_dump -Fc -U postgres securo
    ;;
  *)
    echo "uso: backup-nuvem arquivos|securo" >&2
    exit 2
    ;;
esac
