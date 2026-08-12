#!/usr/bin/env bash
# Retention + prune for the studio restic repository (spec 1C 7.2b-1 §2.2).
# Deliberately a separate job on its own low-frequency timer, not a tail end
# of the daily backup (1A brief: "independent short-lived task"): forget/prune
# is the only thing here that can destroy data, and it must be possible to
# stop it without stopping backups.
set -euo pipefail

# shellcheck source=./backup-common-linux.sh
source "$(dirname "$(readlink -f "$0")")/backup-common-linux.sh"

# Recovery window, not a disk-space budget: restic stores unique data, so the
# only thing these numbers cost is the historical copies of files that were
# later changed or deleted. See the 7.2b-1 report for the arithmetic.
KEEP_DAILY=14
KEEP_WEEKLY=8
KEEP_MONTHLY=12

# Hard safety rule. A repository whose newest snapshot is already this old has
# a broken backup chain, and applying a retention policy to a broken chain is
# how backup systems quietly delete themselves over the following month.
MAX_SNAPSHOT_AGE_HOURS=48

require_root
require_password_file
acquire_lock

latest_json="$(restic snapshots --tag studio-daily --latest 1 --json)"
if [[ "$(jq 'length' <<<"$latest_json")" -eq 0 ]]; then
  die "no studio-daily snapshot exists in $RESTIC_REPOSITORY; the backup chain has not started or has been lost, refusing to forget/prune"
fi

latest_time="$(jq -r '.[0].time' <<<"$latest_json")"
latest_id="$(jq -r '.[0].short_id' <<<"$latest_json")"
age_minutes="$(( ( $(date -u '+%s') - $(date -u -d "$latest_time" '+%s') ) / 60 ))"

if [[ "$age_minutes" -ge "$(( MAX_SNAPSHOT_AGE_HOURS * 60 ))" ]]; then
  die "newest studio-daily snapshot $latest_id is $(( age_minutes / 60 ))h old (limit ${MAX_SNAPSHOT_AGE_HOURS}h); the daily backup is not running, refusing to forget/prune"
fi

log INFO "newest studio-daily snapshot $latest_id is $(( age_minutes / 60 ))h old, under the ${MAX_SNAPSHOT_AGE_HOURS}h limit"
log INFO "applying retention: daily=$KEEP_DAILY weekly=$KEEP_WEEKLY monthly=$KEEP_MONTHLY"

# --tag studio-daily keeps the policy off snapshots taken by hand (the 7.2a
# first-light snapshot among them); those are removed deliberately or not at
# all. --prune still reclaims space across the whole repository.
restic forget \
  --tag studio-daily \
  --keep-daily "$KEEP_DAILY" \
  --keep-weekly "$KEEP_WEEKLY" \
  --keep-monthly "$KEEP_MONTHLY" \
  --prune

log INFO "retention finished"
restic snapshots --compact
