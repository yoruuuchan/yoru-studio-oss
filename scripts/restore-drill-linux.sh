#!/usr/bin/env bash
# Isolated DB+uploads recovery drill for one Restic snapshot (spec 1C 7.2c).
#
# Run the root-owned installed copy, never a deploy-user-writable checkout:
#   /opt/studio-backup/restore-drill-linux.sh --latest
#   /opt/studio-backup/restore-drill-linux.sh --snapshot <restic-id>
#
# The selected snapshot is restored only below a new root-only temporary
# directory. Production containers, named volumes and host upload paths are
# never mounted or changed. Successful drills clean sensitive restored data by
# default; failed drills preserve their evidence directory and report it.
set -Eeuo pipefail
umask 077

script_path="$(readlink -f "$0")"
script_dir="$(dirname "$script_path")"
common_script="$script_dir/backup-common-linux.sh"
# Reject a writable checkout before sourcing anything from it as root. The
# full trusted-file check below also covers the verifier and smoke probe.
for bootstrap_path in "$script_path" "$script_dir" "$common_script"; do
  [[ -e "$bootstrap_path" && ! -L "$bootstrap_path" ]] || {
    echo "BLOCKED: restore drill bootstrap input is missing or a symlink: $bootstrap_path" >&2
    exit 1
  }
  [[ "$(stat -c '%u' "$bootstrap_path")" -eq 0 \
        && -z "$(find "$bootstrap_path" -maxdepth 0 -perm /022 -print -quit)" ]] || {
    echo "BLOCKED: restore drill bootstrap inputs must be root-owned and not group/other-writable: $bootstrap_path" >&2
    exit 1
  }
done
# shellcheck source=./backup-common-linux.sh
source "$common_script"

usage() {
  cat >&2 <<'USAGE'
Usage:
  restore-drill-linux.sh --latest [--keep-evidence]
  restore-drill-linux.sh --snapshot <restic-id> [--keep-evidence]

--latest selects the newest snapshot tagged studio-daily.
--snapshot selects one explicit Restic snapshot id or unambiguous id prefix.
USAGE
}

snapshot_spec=""
select_latest=false
keep_evidence=false
while [[ $# -gt 0 ]]; do
  case "$1" in
    --latest)
      [[ "$select_latest" == false && -z "$snapshot_spec" ]] || {
        usage
        exit 2
      }
      select_latest=true
      shift
      ;;
    --snapshot)
      [[ "$select_latest" == false && -z "$snapshot_spec" && $# -ge 2 ]] || {
        usage
        exit 2
      }
      snapshot_spec="$2"
      shift 2
      ;;
    --keep-evidence)
      keep_evidence=true
      shift
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      usage
      exit 2
      ;;
  esac
done

[[ "$select_latest" == true || -n "$snapshot_spec" ]] || {
  usage
  exit 2
}
if [[ -n "$snapshot_spec" ]]; then
  [[ "$snapshot_spec" =~ ^[0-9A-Fa-f]{8,64}$ ]] ||
    die "snapshot id must be an 8-64 character hexadecimal Restic id or prefix"
fi

require_root
require_password_file
acquire_lock

for command in chown restic docker jq find install mktemp readlink stat; do
  command -v "$command" >/dev/null 2>&1 || die "required command is missing: $command"
done
[[ "$STUDIO_APP_IMAGE" =~ ^[A-Za-z0-9][A-Za-z0-9_.-]*$ ]] ||
  die "unsafe Docker image name in root-owned restore configuration: $STUDIO_APP_IMAGE"
docker image inspect "$STUDIO_APP_IMAGE" >/dev/null 2>&1 ||
  die "required local image does not exist: $STUDIO_APP_IMAGE"
image_uid="$(docker run --rm --network none --read-only --cap-drop ALL \
  --security-opt no-new-privileges "$STUDIO_APP_IMAGE" id -u)"
image_gid="$(docker run --rm --network none --read-only --cap-drop ALL \
  --security-opt no-new-privileges "$STUDIO_APP_IMAGE" id -g)"
[[ "$image_uid" =~ ^[0-9]+$ && "$image_gid" =~ ^[0-9]+$ \
      && "$image_uid" -ne 0 ]] ||
  die "application image must declare a resolvable non-root runtime user"

validate_snapshot_path() {
  local value="$1"
  [[ "$value" == /* && "$value" != "/" && "$value" != *$'\n'* ]] ||
    die "unsafe absolute path in root-owned restore configuration: $value"
  case "/${value#/}/" in
    */../*|*/./*) die "path traversal in root-owned restore configuration: $value" ;;
  esac
}
validate_snapshot_path "$STUDIO_DB_BACKUP_DIR"
validate_snapshot_path "$STUDIO_UPLOADS_DIR"

verifier="$script_dir/restore-drill-verify.py"
[[ -f "$verifier" && ! -L "$verifier" ]] ||
  die "root-owned restore verifier is missing or is a symlink: $verifier"
smoke_probe="$script_dir/restore-drill-smoke.py"
[[ -f "$smoke_probe" && ! -L "$smoke_probe" ]] ||
  die "root-owned application smoke probe is missing or is a symlink: $smoke_probe"
for trusted_path in \
  "$script_dir" \
  "$script_dir/backup-common-linux.sh" \
  "$verifier" \
  "$smoke_probe"; do
  [[ "$(stat -c '%u' "$trusted_path")" -eq 0 ]] ||
    die "restore drill trusts only root-owned installed files: $trusted_path"
  [[ -z "$(find "$trusted_path" -maxdepth 0 -perm /022 -print -quit)" ]] ||
    die "restore drill refuses group/other-writable trusted input: $trusted_path"
done

drill_root="${STUDIO_RESTORE_DRILL_ROOT:-$STUDIO_BACKUP_STATE_DIR/restore-drills}"
[[ "$drill_root" == /* ]] || die "restore drill root must be absolute"
# State dir is 755 (capacity.json in it is read from the app container, see
# backup-capacity-linux.sh); the drill tree itself stays 700 — it holds real
# database and upload copies and is root's business only.
install -d -m 755 -o root -g root "$STUDIO_BACKUP_STATE_DIR"
install -d -m 700 -o root -g root "$drill_root"
drill_root="$(readlink -f "$drill_root")"
[[ "$drill_root" != "/" ]] || die "restore drill root cannot be /"

work_dir="$(mktemp -d "$drill_root/.restore-drill-$(date -u '+%Y%m%dT%H%M%SZ')-XXXXXX")"
early_exit() {
  local rc=$?
  trap - EXIT
  if [[ "$rc" -ne 0 ]]; then
    log ERROR "restore drill failed during isolated workspace setup; evidence retained: $work_dir"
  fi
  exit "$rc"
}
trap early_exit EXIT
chmod 700 "$work_dir"
restore_tree="$work_dir/restored"
runtime_data="$work_dir/runtime/data"
runtime_backups="$work_dir/runtime/backups"
mkdir -p "$restore_tree" "$runtime_data" "$runtime_backups"
chmod 700 "$restore_tree" "$work_dir/runtime" "$runtime_data" "$runtime_backups"
verifier_copy="$work_dir/verify.py"
smoke_copy="$work_dir/smoke.py"
install -m 0444 -o root -g root "$verifier" "$verifier_copy"
install -m 0444 -o root -g root "$smoke_probe" "$smoke_copy"

stage="select_snapshot"
selected_snapshot=""
success=false

safe_cleanup() {
  case "$work_dir" in
    "$drill_root"/.restore-drill-*) rm -rf -- "$work_dir" ;;
    *)
      log ERROR "refusing cleanup outside generated restore-drill path: $work_dir"
      return 1
      ;;
  esac
}

write_state() {
  local status="$1"
  local rc="$2"
  local evidence_path="$3"
  local live="$4"
  local verified="$5"
  local state_tmp="$STUDIO_BACKUP_STATE_DIR/.restore-drill-latest.json.$$"
  jq -n \
    --arg status "$status" \
    --arg snapshot "$selected_snapshot" \
    --arg stage "$stage" \
    --arg evidence_path "$evidence_path" \
    --arg finished_at "$(date -u '+%Y-%m-%dT%H:%M:%SZ')" \
    --argjson exit_code "$rc" \
    --argjson live_uploaded_attachments "$live" \
    --argjson verified_originals "$verified" \
    '{
      status: $status,
      snapshot: $snapshot,
      stage: $stage,
      exit_code: $exit_code,
      finished_at: $finished_at,
      live_uploaded_attachments: $live_uploaded_attachments,
      verified_originals: $verified_originals,
      evidence_path: (if $evidence_path == "" then null else $evidence_path end)
    }' >"$state_tmp" || return 1
  chmod 600 "$state_tmp"
  mv -f "$state_tmp" "$STUDIO_BACKUP_STATE_DIR/restore-drill-latest.json"
}

on_exit() {
  local rc=$?
  local status="failed"
  local evidence_path="$work_dir"
  local live=0
  local verified=0
  trap - EXIT
  set +e
  if [[ -f "$work_dir/verification.json" ]]; then
    verified="$(jq -r '.verified_originals // 0' "$work_dir/verification.json" 2>/dev/null || printf '0')"
    live="$(jq -r '.live_uploaded_attachments // 0' "$work_dir/verification.json" 2>/dev/null || printf '0')"
  fi
  [[ "$verified" =~ ^[0-9]+$ ]] || verified=0
  [[ "$live" =~ ^[0-9]+$ ]] || live=0
  if [[ "$success" == true && "$rc" -eq 0 ]]; then
    status="success"
    if [[ "$keep_evidence" == true ]]; then
      log NOTICE "restore drill passed; evidence retained by request: $work_dir"
    elif safe_cleanup; then
      evidence_path=""
      log NOTICE "restore drill passed; sensitive temporary restore cleaned"
    else
      status="failed"
      rc=1
      log ERROR "verification passed but temporary restore cleanup failed; evidence remains: $work_dir"
    fi
  else
    log ERROR "restore drill failed during $stage; evidence retained: $work_dir"
  fi
  write_state "$status" "$rc" "$evidence_path" "$live" "$verified" || {
    log ERROR "could not write restore drill state to $STUDIO_BACKUP_STATE_DIR"
    rc=1
  }
  exit "$rc"
}
trap on_exit EXIT

if [[ "$select_latest" == true ]]; then
  snapshot_json="$(restic snapshots --tag studio-daily --latest 1 --json)"
else
  snapshot_json="$(restic snapshots "$snapshot_spec" --json)"
fi
printf '%s\n' "$snapshot_json" >"$work_dir/snapshot.json"
[[ "$(jq 'length' "$work_dir/snapshot.json")" -eq 1 ]] ||
  die "snapshot selection did not resolve to exactly one snapshot"
selected_snapshot="$(jq -r '.[0].id' "$work_dir/snapshot.json")"
[[ "$selected_snapshot" =~ ^[0-9A-Fa-f]{64}$ ]] ||
  die "Restic returned an invalid full snapshot id"
log INFO "selected Restic snapshot: $selected_snapshot"

stage="restic_restore"
log INFO "restoring snapshot only below isolated target: $restore_tree"
restic restore "$selected_snapshot" --target "$restore_tree" \
  2>&1 | tee "$work_dir/restic-restore.log"

stage="locate_artifacts"
restored_db_dir="$restore_tree$STUDIO_DB_BACKUP_DIR"
restored_uploads="$restore_tree$STUDIO_UPLOADS_DIR"
[[ -d "$restored_db_dir" ]] ||
  die "snapshot contains no database backup directory at $STUDIO_DB_BACKUP_DIR"
[[ -d "$restored_uploads" ]] ||
  die "snapshot contains no uploads tree at $STUDIO_UPLOADS_DIR"
[[ ! -L "$restored_db_dir" && ! -L "$restored_uploads" ]] ||
  die "snapshot restored a configured root as a symlink; refusing Docker bind mounts"
for restored_root in "$restored_db_dir" "$restored_uploads"; do
  case "$(readlink -f "$restored_root")/" in
    "$restore_tree"/*) ;;
    *) die "restored path escapes the isolated restore target: $restored_root" ;;
  esac
done
mapfile -d '' -t database_candidates < <(
  find "$restored_db_dir" -maxdepth 1 -type f -name '*.sqlite3' -print0
)
[[ "${#database_candidates[@]}" -eq 1 ]] ||
  die "snapshot must contain exactly one SQLite artifact in $STUDIO_DB_BACKUP_DIR; found ${#database_candidates[@]}"
install -m 600 "${database_candidates[0]}" "$runtime_data/studio.sqlite3"
chown -R "$image_uid:$image_gid" "$runtime_data" "$runtime_backups"
chmod 0750 "$runtime_data" "$runtime_backups"

docker_base=(
  docker run --rm
  --network none
  --read-only
  --cap-drop ALL
  --security-opt no-new-privileges
  --pids-limit 128
  --memory 512m
  --tmpfs /tmp:rw,nosuid,nodev,noexec,size=64m
)

stage="migrate_database"
log INFO "migrating the restored copy in an isolated container"
"${docker_base[@]}" \
  --env STUDIO_CONFIG=/app/config/config.example.toml \
  --env STUDIO_MODE=local \
  --env STUDIO_DATA_DIR=/var/lib/studio/data \
  --env STUDIO_UPLOADS_DIR=/tmp/uploads \
  --env STUDIO_BACKUPS_DIR=/var/lib/studio/backups \
  --env STUDIO_LOGS_DIR=/tmp/logs \
  --volume "$runtime_data:/var/lib/studio/data" \
  --volume "$runtime_backups:/var/lib/studio/backups" \
  "$STUDIO_APP_IMAGE" \
  studio init-db 2>&1 | tee "$work_dir/migration.log"

stage="verify_database_and_uploads"
log INFO "checking SQLite integrity, foreign keys and every live uploaded original"
"${docker_base[@]}" \
  --volume "$runtime_data:/drill/data:ro" \
  --volume "$restored_uploads:/drill/uploads:ro" \
  --volume "$verifier_copy:/drill/verify.py:ro" \
  "$STUDIO_APP_IMAGE" \
  python /drill/verify.py \
    --database /drill/data/studio.sqlite3 \
    --uploads /drill/uploads \
  2>&1 | tee "$work_dir/verification.json"

stage="application_smoke"
# tmp is intentionally excluded from Restic. Ensure the four expected
# directory entries exist before mounting uploads read-only; no restored
# original is changed.
for upload_subdir in originals thumbs recycle tmp; do
  upload_path="$restored_uploads/$upload_subdir"
  if [[ ! -e "$upload_path" ]]; then
    install -d -m 0750 -o "$image_uid" -g "$image_gid" "$upload_path"
  fi
  [[ -d "$upload_path" && ! -L "$upload_path" ]] ||
    die "restored upload path is not a real directory: $upload_path"
done
log INFO "creating the application from the restored DB+uploads and probing /health"
"${docker_base[@]}" \
  --env STUDIO_CONFIG=/app/config/config.example.toml \
  --env STUDIO_MODE=local \
  --env STUDIO_DATA_DIR=/var/lib/studio/data \
  --env STUDIO_UPLOADS_DIR=/var/lib/studio/uploads \
  --env STUDIO_BACKUPS_DIR=/var/lib/studio/backups \
  --env STUDIO_LOGS_DIR=/tmp/logs \
  --volume "$runtime_data:/var/lib/studio/data" \
  --volume "$restored_uploads:/var/lib/studio/uploads:ro" \
  --volume "$runtime_backups:/var/lib/studio/backups" \
  --volume "$smoke_copy:/drill/smoke.py:ro" \
  "$STUDIO_APP_IMAGE" \
  python /drill/smoke.py \
  2>&1 | tee "$work_dir/application-smoke.json"

stage="complete"
success=true
verified_count="$(jq -r '.verified_originals' "$work_dir/verification.json")"
log NOTICE "restore drill passed for snapshot $selected_snapshot; verified $verified_count live upload original(s)"
