#!/bin/sh
# Replaces ALL current data with a backup.
set -eu
file="${1:?usage: scripts/restore.sh FILE.dump}"
printf 'This replaces all current data with %s. Type yes to continue: ' "$file"
read -r answer
[ "$answer" = yes ] || exit 1
docker compose stop app worker
docker compose exec -T db pg_restore -U maqadi_owner -d maqadi --clean --if-exists \
  --single-transaction --exit-on-error < "$file"
docker compose up -d
