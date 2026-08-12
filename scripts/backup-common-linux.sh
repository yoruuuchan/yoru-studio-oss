#!/usr/bin/env bash
# Shared setup for the restic backup jobs (spec 1C 7.2b-1). Sourced, not run.
#
# Repository address and password come from restic's own environment
# interface, so a job can be pointed at a throwaway repository for testing
# without a second code path. Under systemd the environment is empty, so the
# defaults below are what production actually uses.
#
# Red line 1: the repository password must never appear in a command line, a
# log line or this file. Only --password-file / RESTIC_PASSWORD_FILE.

unset RESTIC_PASSWORD RESTIC_PASSWORD_COMMAND

export RESTIC_REPOSITORY="${RESTIC_REPOSITORY:-sftp:your-backup-host:/home/studio-backup/repo}"
export RESTIC_PASSWORD_FILE="${RESTIC_PASSWORD_FILE:-/etc/studio-backup/restic-password}"

# The root-owned backup job must not read Compose or dotenv files from the
# deploy tree.  The deploy user owns that tree; treating it as root input would
# turn any write there into host-root code execution through Docker.  Keep the
# runtime object names here, in the root-owned installed copy instead.
STUDIO_APP_IMAGE="${STUDIO_APP_IMAGE:-yoru-studio-app}"
STUDIO_APP_CONTAINER="${STUDIO_APP_CONTAINER:-yoru-studio-app-1}"
STUDIO_SCHEDULER_CONTAINER="${STUDIO_SCHEDULER_CONTAINER:-yoru-studio-scheduler-1}"
STUDIO_DATA_VOLUME="${STUDIO_DATA_VOLUME:-yoru-studio_studio_data}"
STUDIO_BACKUPS_VOLUME="${STUDIO_BACKUPS_VOLUME:-yoru-studio_studio_backups}"

# The two backed-up paths are the docker named volumes' real locations on the
# host. The identically named directories under /opt/yoru-studio are NOT
# mounted into any container and are always empty — backing those up returns
# success and produces an empty snapshot (spec 1C 7.2b-1 §0).
STUDIO_DB_BACKUP_DIR="${STUDIO_DB_BACKUP_DIR:-/var/lib/docker/volumes/yoru-studio_studio_backups/_data/database}"
STUDIO_UPLOADS_DIR="${STUDIO_UPLOADS_DIR:-/var/lib/docker/volumes/yoru-studio_studio_uploads/_data}"

# Machine-readable job state for unit 7.2b-2 to read.
STUDIO_BACKUP_STATE_DIR="${STUDIO_BACKUP_STATE_DIR:-/var/lib/studio-backup}"

# One root-protected lock for every backup, deploy and restore operation. This
# prevents a timer from stopping writers during deploy/migration and also keeps
# repository jobs from colliding with one another.
STUDIO_BACKUP_LOCK="${STUDIO_BACKUP_LOCK:-/run/lock/studio-backup/operation.lock}"
STUDIO_BACKUP_LOCK_WAIT_SECONDS="${STUDIO_BACKUP_LOCK_WAIT_SECONDS:-7200}"

JOB_NAME="$(basename "$0" .sh)"

log() {
  local level="$1"
  shift
  # systemd reads a <N> syslog priority prefix off stderr, which is what makes
  # `journalctl -u ... -p warning` show exactly the threshold breaches. Only
  # emitted when systemd is actually consuming our stderr.
  local prefix=""
  if [[ -n "${JOURNAL_STREAM:-}" ]]; then
    case "$level" in
      ERROR) prefix='<3>' ;;
      WARNING) prefix='<4>' ;;
      NOTICE) prefix='<5>' ;;
      *) prefix='<6>' ;;
    esac
  fi
  printf '%s%s [%s] %s: %s\n' \
    "$prefix" "$(date -u '+%Y-%m-%dT%H:%M:%SZ')" "$level" "$JOB_NAME" "$*" >&2
}

die() {
  log ERROR "$*"
  exit 1
}

require_root() {
  [[ "$(id -u)" -eq 0 ]] ||
    die "must run as root (needs docker and /var/lib/docker/volumes)"
}

require_password_file() {
  [[ -s "$RESTIC_PASSWORD_FILE" ]] ||
    die "repository password file is missing or empty: $RESTIC_PASSWORD_FILE"
}

# Held for the lifetime of the process on fd 9; the kernel drops the advisory
# lock when the process dies. The root-owned lock inode remains deliberately so
# the unprivileged deploy user can open that same non-replaceable inode later.
# A Restic repository lock left by a killed job is a separate mechanism and is
# cleared with `restic unlock` — see the runbook comment in backup-linux.sh.
acquire_lock() {
  local lock_dir
  lock_dir="$(dirname "$STUDIO_BACKUP_LOCK")"
  [[ "$STUDIO_BACKUP_LOCK_WAIT_SECONDS" =~ ^[0-9]+$ ]] ||
    die "invalid lock wait duration: $STUDIO_BACKUP_LOCK_WAIT_SECONDS"
  [[ -d "$lock_dir" && ! -L "$lock_dir" \
        && "$(stat -c '%u' "$lock_dir")" -eq 0 \
        && -z "$(find "$lock_dir" -maxdepth 0 -perm /022 -print -quit)" ]] ||
    die "operation lock directory is not a root-owned non-writable directory: $lock_dir"
  [[ -f "$STUDIO_BACKUP_LOCK" && ! -L "$STUDIO_BACKUP_LOCK" \
        && "$(stat -c '%u' "$STUDIO_BACKUP_LOCK")" -eq 0 \
        && -z "$(find "$STUDIO_BACKUP_LOCK" -maxdepth 0 -perm /002 -print -quit)" ]] ||
    die "operation lock is missing or unsafe; reinstall backup automation: $STUDIO_BACKUP_LOCK"
  exec 9>>"$STUDIO_BACKUP_LOCK"
  flock -w "$STUDIO_BACKUP_LOCK_WAIT_SECONDS" 9 ||
    die "timed out waiting for another Studio backup/deploy/restore operation to release $STUDIO_BACKUP_LOCK"
}
