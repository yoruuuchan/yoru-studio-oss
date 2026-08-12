#!/usr/bin/env bash
# Destructive database-only production restore.  This is deliberately NOT the
# 7.2c recovery drill: it neither selects nor restores an uploads snapshot.
# Both application writers must already be stopped, and the explicit mode flag
# prevents the old runbook command from overwriting a live database by accident.
set -euo pipefail

# shellcheck source=./backup-common-linux.sh
source "$(dirname "$(readlink -f "$0")")/backup-common-linux.sh"

if [[ $# -ne 2 || "$1" != "--database-only" ]]; then
  echo "Usage: $0 --database-only /absolute/backup.sqlite3" >&2
  echo "This command is not a restore drill; restore matching uploads separately before starting the app." >&2
  exit 2
fi

require_root
acquire_lock
backup_path="$2"
[[ "$backup_path" == /* ]] || die "backup path must be absolute"
[[ -f "$backup_path" ]] || die "backup does not exist: $backup_path"

for docker_name in \
  "$STUDIO_APP_IMAGE" \
  "$STUDIO_APP_CONTAINER" \
  "$STUDIO_SCHEDULER_CONTAINER" \
  "$STUDIO_DATA_VOLUME" \
  "$STUDIO_BACKUPS_VOLUME"; do
  [[ "$docker_name" =~ ^[A-Za-z0-9][A-Za-z0-9_.-]*$ ]] ||
    die "unsafe Docker object name in root-owned restore configuration: $docker_name"
done

docker image inspect "$STUDIO_APP_IMAGE" >/dev/null 2>&1 ||
  die "required local image does not exist: $STUDIO_APP_IMAGE"
for container in "$STUDIO_APP_CONTAINER" "$STUDIO_SCHEDULER_CONTAINER"; do
  docker container inspect "$container" >/dev/null 2>&1 ||
    die "required production container does not exist: $container"
  [[ "$(docker inspect --format '{{.State.Running}}' "$container")" != "true" ]] ||
    die "refusing database restore while writer is running: $container"
done

resolved_backup="$(readlink -f "$backup_path")"
log WARNING "database-only restore starting; application writers are stopped"
docker run --rm \
  --network none \
  --read-only \
  --cap-drop ALL \
  --security-opt no-new-privileges \
  --tmpfs /tmp:rw,nosuid,nodev,noexec,size=16m \
  --env STUDIO_CONFIG=/app/config/config.example.toml \
  --env STUDIO_MODE=local \
  --env STUDIO_DATA_DIR=/var/lib/studio/data \
  --env STUDIO_UPLOADS_DIR=/tmp/uploads \
  --env STUDIO_BACKUPS_DIR=/var/lib/studio/backups \
  --env STUDIO_LOGS_DIR=/tmp/logs \
  --volume "$STUDIO_DATA_VOLUME:/var/lib/studio/data" \
  --volume "$STUDIO_BACKUPS_VOLUME:/var/lib/studio/backups" \
  --volume "$resolved_backup:/restore/input.sqlite3:ro" \
  "$STUDIO_APP_IMAGE" \
  studio db-restore /restore/input.sqlite3 \
  --confirm-database /var/lib/studio/data/studio.sqlite3

log NOTICE "database restore completed and migrated; keep writers stopped until matching uploads are restored and verified"
