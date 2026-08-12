#!/usr/bin/env bash
# Daily restic backup of Yoru Studio, run on the app host as root.
# Installed by install-backup-automation-linux.sh to /opt/studio-backup/ and
# fired by studio-backup-daily.timer.
#
# Consistency rule: one restic invocation is not a filesystem snapshot.  All
# writers stay stopped from before the SQLite artifact is produced until
# restic has committed the matching uploads tree.  This is a short daily
# maintenance window, but it makes the recovery point real rather than merely
# putting two independently-changing paths under one snapshot id.
#
# Stuck lock runbook: this script's own flock dies with the process. A restic
# repository lock left by a killed run does not — `restic unlock` removes
# stale ones, and `restic list locks` shows them first. Never delete files
# under the repository by hand.
set -euo pipefail

# shellcheck source=./backup-common-linux.sh
source "$(dirname "$(readlink -f "$0")")/backup-common-linux.sh"

require_root
require_password_file
acquire_lock

for docker_name in \
  "$STUDIO_APP_IMAGE" \
  "$STUDIO_APP_CONTAINER" \
  "$STUDIO_SCHEDULER_CONTAINER" \
  "$STUDIO_DATA_VOLUME" \
  "$STUDIO_BACKUPS_VOLUME"; do
  [[ "$docker_name" =~ ^[A-Za-z0-9][A-Za-z0-9_.-]*$ ]] ||
    die "unsafe Docker object name in root-owned backup configuration: $docker_name"
done

docker container inspect "$STUDIO_APP_CONTAINER" >/dev/null 2>&1 ||
  die "required app container does not exist: $STUDIO_APP_CONTAINER"
docker container inspect "$STUDIO_SCHEDULER_CONTAINER" >/dev/null 2>&1 ||
  die "required scheduler container does not exist: $STUDIO_SCHEDULER_CONTAINER"
backup_image="$(
  docker container inspect --format '{{.Image}}' "$STUDIO_APP_CONTAINER"
)"
[[ "$backup_image" =~ ^sha256:[0-9a-f]{64}$ ]] ||
  die "app container returned an invalid immutable image id: $backup_image"
docker image inspect "$backup_image" >/dev/null 2>&1 ||
  die "app container image is unavailable locally: $backup_image"

app_was_running=false
scheduler_was_running=false
writers_restored=false

container_is_running() {
  [[ "$(docker inspect --format '{{.State.Running}}' "$1")" == "true" ]]
}

restore_writers() {
  local failed=false
  if [[ "$app_was_running" == true ]]; then
    log INFO "restarting app writer: $STUDIO_APP_CONTAINER"
    docker start "$STUDIO_APP_CONTAINER" >/dev/null || failed=true
  fi
  if [[ "$scheduler_was_running" == true ]]; then
    log INFO "restarting scheduler writer: $STUDIO_SCHEDULER_CONTAINER"
    docker start "$STUDIO_SCHEDULER_CONTAINER" >/dev/null || failed=true
  fi
  if [[ "$failed" == false ]]; then
    writers_restored=true
    return 0
  fi
  return 1
}

on_exit() {
  local rc=$?
  trap - EXIT
  if [[ "$writers_restored" != true ]]; then
    restore_writers || {
      log ERROR "backup failed and one or more application writers could not be restarted"
      rc=1
    }
  fi
  exit "$rc"
}
trap on_exit EXIT

log INFO "step 1/5: stopping application writers for a consistent recovery point"
if container_is_running "$STUDIO_SCHEDULER_CONTAINER"; then
  scheduler_was_running=true
  docker stop --time 30 "$STUDIO_SCHEDULER_CONTAINER" >/dev/null
fi
if container_is_running "$STUDIO_APP_CONTAINER"; then
  app_was_running=true
  docker stop --time 30 "$STUDIO_APP_CONTAINER" >/dev/null
fi

log INFO "step 2/5: creating a fresh SQLite backup artifact with the app container image $backup_image"
db_backup_output="$(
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
    "$backup_image" \
    studio db-backup --reason restic_daily </dev/null
)"
# The CLI prints one indented JSON object; compose's own chatter goes to
# stderr, but slice the object out anyway rather than trusting that.
db_backup_json="$(printf '%s\n' "$db_backup_output" | sed -n '/^{/,/^}/p')"
[[ -n "$db_backup_json" ]] ||
  die "studio db-backup produced no JSON result: $db_backup_output"

container_path="$(jq -r '.path' <<<"$db_backup_json")"
expected_sha="$(jq -r '.sha256' <<<"$db_backup_json")"
artifact="$STUDIO_DB_BACKUP_DIR/$(basename "$container_path")"

# This is the B.4 consistency guarantee, checked every single run rather than
# assumed: the artifact the container just wrote must be the very file that
# sits inside the path this script is about to snapshot. If someone repoints
# STUDIO_BACKUPS_DIR or the volume mapping, the backup fails here instead of
# silently shipping yesterday's database next to today's uploads.
[[ -f "$artifact" ]] ||
  die "db-backup wrote $container_path in the container but $artifact does not exist on the host; the backups volume is not the path being snapshotted"
actual_sha="$(sha256sum "$artifact" | cut -d ' ' -f 1)"
[[ "$actual_sha" == "$expected_sha" ]] ||
  die "host artifact $artifact does not match the digest the container reported"
log INFO "artifact verified on host: $artifact (sha256 matches container output)"

log INFO "step 3/5: restic backup while every uploads writer remains stopped"
# Exclusions (Assessment line 105, "exclude temporary uploads and unfinished
# files"):
#   uploads/tmp  - in-flight uploads, written as upload-<hex>.tmp and renamed
#                  into originals/ only once complete. This is the rule 7.2a
#                  already used.
#   *.tmp        - DatabaseBackupManager writes studio-<ts>-<id>.sqlite3.tmp
#                  *next to* the finished artifacts and renames it into place;
#                  a run killed mid-copy leaves a half-written SQLite file in
#                  the snapshotted directory that looks like a real backup.
restic backup \
  --tag studio-daily \
  --exclude "$STUDIO_UPLOADS_DIR/tmp" \
  --exclude '*.tmp' \
  "$artifact" \
  "$STUDIO_UPLOADS_DIR"

log INFO "step 4/5: restarting application writers"
restore_writers || die "snapshot succeeded but one or more application writers could not be restarted"

log INFO "step 5/5: newest snapshot in the repository"
restic snapshots --tag studio-daily --latest 1

log INFO "backup finished"
