#!/bin/sh
# Saves a backup. Item names stay encrypted in it, so keep DATA_KEY somewhere else.
set -eu
umask 077
file="${1:-maqadi-$(date +%Y%m%d-%H%M%S).dump}"
docker compose exec -T db pg_dump -U maqadi_owner -d maqadi -Fc > "$file.part"
mv "$file.part" "$file"
echo "Saved $file"
