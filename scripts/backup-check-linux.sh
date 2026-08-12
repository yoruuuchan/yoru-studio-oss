#!/usr/bin/env bash
# Repository integrity check. Its own timer, lower frequency than retention.
set -euo pipefail

# shellcheck source=./backup-common-linux.sh
source "$(dirname "$(readlink -f "$0")")/backup-common-linux.sh"

# `restic check` on its own always verifies the structure: every index entry,
# every tree, every blob reference. What it does not do is read the pack files
# back to confirm the bytes are still the bytes. --read-data does, but it
# downloads the entire repository from the off-site host on every run, and the
# repository only ever grows. A random 10% subset costs a tenth of that,
# covers the whole repository in expectation over a bit under a year of
# monthly runs, and catches the failure this is actually guarding against —
# silent corruption of a pack file on the remote disk, which shows up in any
# sufficiently large sample long before a restore needs it.
READ_DATA_SUBSET="${READ_DATA_SUBSET:-10%}"

require_root
require_password_file
acquire_lock

log INFO "checking repository structure and re-reading $READ_DATA_SUBSET of the pack files"
restic check --read-data-subset="$READ_DATA_SUBSET"
log INFO "check finished"
