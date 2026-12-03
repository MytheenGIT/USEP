#!/usr/bin/env sh
# Starts the database from nothing: backs up the current data, drops the old tables, then builds the new model.
# Destructive. Run from services/connectors with the postgres service up: sh db/reset_database.sh
set -eu
BACKUP="$HOME/usep_backups/usep_ingestion_before_reset_$(date +%Y%m%d_%H%M%S).sql"
mkdir -p "$(dirname "$BACKUP")" && chmod 700 "$(dirname "$BACKUP")"
docker compose exec -T postgres pg_dump -U usep -d usep_ingestion > "$BACKUP"
chmod 600 "$BACKUP"
echo "backup written to $BACKUP"
docker compose exec -T postgres psql -U usep -d usep_ingestion -v ON_ERROR_STOP=1 < db/reset/drop_legacy_tables.sql
docker compose run --rm db-init
