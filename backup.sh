#!/usr/bin/env sh
set -eu

: "${DATABASE_URL:?DATABASE_URL must be set in the host secret manager}"
BACKUP_DIR="${BACKUP_DIR:-./backups}"
RETENTION_DAYS="${RETENTION_DAYS:-7}"
mkdir -p "$BACKUP_DIR"
STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
FILE="$BACKUP_DIR/nox_${STAMP}.dump"
TMP_FILE="$FILE.partial"
cleanup() { rm -f "$TMP_FILE"; }
trap cleanup EXIT
trap 'exit 1' HUP INT TERM

pg_dump "$DATABASE_URL" --format=custom --no-owner --no-acl --file="$TMP_FILE"
mv "$TMP_FILE" "$FILE"
find "$BACKUP_DIR" -type f -name 'nox_*.dump' -mtime "+$RETENTION_DAYS" -delete
printf 'Backup created: %s\n' "$FILE"
