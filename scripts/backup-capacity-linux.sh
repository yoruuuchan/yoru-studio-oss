#!/usr/bin/env bash
# Repository disk-capacity monitor (thresholds 60/70/80%). Measures the
# filesystem the repository lives on — on the off-site backup host, not on
# the app host (which typically has its own plentiful local disk).
#
# There is no in-site notification channel yet (that is 7.2b-2), so the result
# goes two places: a machine-readable status file for 7.2b-2 to read, and the
# journal at a matching syslog priority so `journalctl -u studio-backup-capacity
# -p warning` lists exactly the breaches.
set -euo pipefail

# shellcheck source=./backup-common-linux.sh
source "$(dirname "$(readlink -f "$0")")/backup-common-linux.sh"

NOTICE_PERCENT=60
WARNING_PERCENT=70
CRITICAL_PERCENT=80

STATUS_FILE="$STUDIO_BACKUP_STATE_DIR/capacity.json"

require_root

# Derive the target from the repository address so there is one source of
# truth for where the repository lives.
[[ "$RESTIC_REPOSITORY" == sftp:* ]] ||
  die "capacity monitoring only understands sftp: repositories, got $RESTIC_REPOSITORY"
target="${RESTIC_REPOSITORY#sftp:}"
ssh_host="${target%%:*}"
repo_path="${target#*:}"

remote="$(
  ssh -n -o BatchMode=yes "$ssh_host" \
    "df -P --block-size=1 -- '$repo_path' && du -sb -- '$repo_path'"
)"

fs_line="$(sed -n '2p' <<<"$remote")"
du_line="$(sed -n '3p' <<<"$remote")"
[[ -n "$fs_line" && -n "$du_line" ]] ||
  die "unexpected output from $ssh_host: $remote"

read -r filesystem size_bytes used_bytes available_bytes capacity mounted_on \
  <<<"$fs_line"
used_percent="${capacity%\%}"
repo_bytes="${du_line%%[[:space:]]*}"

if [[ "$used_percent" -ge "$CRITICAL_PERCENT" ]]; then
  level=critical
elif [[ "$used_percent" -ge "$WARNING_PERCENT" ]]; then
  level=warning
elif [[ "$used_percent" -ge "$NOTICE_PERCENT" ]]; then
  level=notice
else
  level=ok
fi

# 755/644 rather than 700/600: the 7.2b-2 status panel reads capacity.json
# from inside the app container as the non-root `studio` user through a
# read-only bind mount. The file holds only disk-capacity numbers — nothing
# secret — while everything sensitive in this directory (restore-drills/,
# restore-drill-latest.json) keeps its own 700/600 modes.
install -d -m 755 -o root -g root "$STUDIO_BACKUP_STATE_DIR"
jq -n \
  --arg checked_at "$(date -u '+%Y-%m-%dT%H:%M:%SZ')" \
  --arg target "$ssh_host:$repo_path" \
  --arg filesystem "$filesystem" \
  --arg mounted_on "$mounted_on" \
  --arg level "$level" \
  --argjson size_bytes "$size_bytes" \
  --argjson used_bytes "$used_bytes" \
  --argjson available_bytes "$available_bytes" \
  --argjson used_percent "$used_percent" \
  --argjson repo_bytes "$repo_bytes" \
  --argjson notice "$NOTICE_PERCENT" \
  --argjson warning "$WARNING_PERCENT" \
  --argjson critical "$CRITICAL_PERCENT" \
  '{schema: 1, checked_at: $checked_at, target: $target,
    filesystem: $filesystem, mounted_on: $mounted_on,
    size_bytes: $size_bytes, used_bytes: $used_bytes,
    available_bytes: $available_bytes, used_percent: $used_percent,
    repo_bytes: $repo_bytes,
    thresholds: {notice: $notice, warning: $warning, critical: $critical},
    level: $level}' >"$STATUS_FILE.new"
mv -f "$STATUS_FILE.new" "$STATUS_FILE"
chmod 644 "$STATUS_FILE"

summary="$ssh_host:$repo_path on $filesystem is ${used_percent}% full ($(numfmt --to=iec "$available_bytes") free, repository $(numfmt --to=iec "$repo_bytes"))"

case "$level" in
  ok)
    log INFO "$summary"
    ;;
  notice)
    log NOTICE "$summary — over the ${NOTICE_PERCENT}% threshold"
    ;;
  warning)
    log WARNING "$summary — over the ${WARNING_PERCENT}% threshold"
    ;;
  critical)
    # Nothing reads the status file yet and nobody reads the journal daily, so
    # the loudest channel available today is a failed systemd unit. Above the
    # top threshold that is the correct amount of noise.
    log ERROR "$summary — over the ${CRITICAL_PERCENT}% threshold"
    exit 1
    ;;
esac
