#!/usr/bin/env sh
# Run as a separate worker with a persistent /backups volume.
set -eu
: "${DATABASE_URL:?DATABASE_URL must be set in the host secret manager}"
export BACKUP_DIR="${BACKUP_DIR:-/backups}"
export RETENTION_DAYS="${RETENTION_DAYS:-7}"
INTERVAL_SECONDS="${BACKUP_INTERVAL_SECONDS:-86400}"
case "$INTERVAL_SECONDS" in *[!0-9]*|'') echo "BACKUP_INTERVAL_SECONDS must be a positive integer" >&2; exit 2;; esac
[ "$INTERVAL_SECONDS" -ge 3600 ] || { echo "Backup interval must be at least one hour" >&2; exit 2; }
while :; do
  /app/scripts/backup.sh
  sleep "$INTERVAL_SECONDS"
done
