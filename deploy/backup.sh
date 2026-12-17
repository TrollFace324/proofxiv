#!/usr/bin/env bash
# Nightly backup into a local directory (e.g. a mounted external disk or a synced folder):
# database dump + artifact files (content-addressed, so copies are incremental).
# Cron example: 30 3 * * * /opt/proofxiv/deploy/backup.sh /mnt/backup/proofxiv
set -euo pipefail
TARGET="$(realpath -m "${1:?usage: backup.sh <local backup dir>}")"
if [[ ${2:-} == --full ]]; then
    # Called by the Full updater after it verifies ownership of the three
    # containers, locks the project and stops every writer except PostgreSQL.
    # A stopped container's /data may be on a rootless Docker volume.
    umask 077
    [[ $# == 5 && -d $TARGET && ! -e $TARGET/proofxiv.dump ]]
    pg=$3 api=$4 caddy=$5
    [[ $(docker inspect -f '{{.State.Running}}' "$api") == false &&
       $(docker inspect -f '{{.State.Running}}' "$caddy") == false ]]
    docker exec "$pg" pg_dump -U proofxiv -Fc proofxiv >"$TARGET/proofxiv.dump"
    docker exec -i "$pg" pg_restore -f /dev/null <"$TARGET/proofxiv.dump"
    docker cp "$api:/data/." - >"$TARGET/data.tar"
    docker cp "$caddy:/data/." - >"$TARGET/tls.tar"
    for data in data tls; do
        test -s "$TARGET/$data.tar"
        tar -tf "$TARGET/$data.tar" >/dev/null
    done
    (cd "$TARGET" && sha256sum proofxiv.dump data.tar tls.tar >SHA256SUMS)
    exit 0
fi
STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
mkdir -p "$TARGET/db" "$TARGET/data"
cd "$(dirname "$0")"
docker compose exec -T postgres pg_dump -U proofxiv -Fc proofxiv >"$TARGET/db/proofxiv-$STAMP.dump"
docker run --rm -v proofxiv_data:/data:ro -v "$TARGET/data":/backup alpine cp -a -u /data/. /backup/
find "$TARGET/db" -name 'proofxiv-*.dump' -mtime +30 -delete
echo "backup $STAMP done"
