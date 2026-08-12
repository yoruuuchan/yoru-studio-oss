#!/usr/bin/env bash
# Local-side orchestration, run from WSL in the repo root:
#   bash scripts/deploy-from-local.sh [ssh-host] [remote-dir]
# Builds the frontend locally (server never builds it), writes a source/asset
# provenance manifest, stages only committed files plus that bundle, syncs the
# staged tree, then runs the server-side deploy script
# with the current commit. Set SKIP_FRONTEND_BUILD=1 only after the Windows-side
# build wrapper has produced a manifest-bound frontend/dist:
#   SKIP_FRONTEND_BUILD=1 bash scripts/deploy-from-local.sh [ssh-host] [remote-dir]
#
# The defaults below are placeholders — set your own SSH alias in ~/.ssh/config
# and pass it explicitly (or overwrite the defaults) before first use.
set -euo pipefail
umask 027

ssh_host="${1:-your-server}"
remote_dir="${2:-/opt/yoru-studio}"

repo_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$repo_root"
manifest_tool="$repo_root/scripts/frontend-bundle-manifest.py"
manifest_python="${STUDIO_MANIFEST_PYTHON:-python3}"

remote_probe="/${remote_dir#/}/"
if [[ ! "$ssh_host" =~ ^[A-Za-z0-9][A-Za-z0-9._@-]*$ ]]; then
  echo "BLOCKED: SSH host must be a plain host, address, or user@host" >&2
  exit 2
fi
if [[ ! "$remote_dir" =~ ^/[A-Za-z0-9._/-]+$ \
      || "$remote_dir" == "/" \
      || "$remote_dir" == */ \
      || "$remote_dir" == *"//"* \
      || "$remote_probe" == *"/../"* \
      || "$remote_probe" == *"/./"* ]]; then
  echo "BLOCKED: remote directory must be a canonical absolute non-root path" >&2
  exit 2
fi
for command in git mktemp rsync ssh tar "$manifest_python"; do
  command -v "$command" >/dev/null 2>&1 || {
    echo "BLOCKED: required local deployment command is unavailable: $command" >&2
    exit 2
  }
done
[[ -f "$manifest_tool" ]] || {
  echo "BLOCKED: frontend manifest tool is missing: $manifest_tool" >&2
  exit 2
}

# Content-level dirty check: plain `git status` misreports when Windows and
# WSL git share one repo (cross-OS stat cache), so compare against HEAD.
git update-index -q --refresh || true
if ! git diff-index --quiet HEAD -- || [[ -n "$(git ls-files --others --exclude-standard)" ]]; then
  echo "BLOCKED: working tree is dirty; commit before deploying" >&2
  exit 2
fi
commit="$(git rev-parse HEAD)"

# Refuse tracked secrets/runtime outputs and ignored files hiding inside the
# Docker-admitted source trees before doing any build or network operation.
"$manifest_python" "$manifest_tool" guard-repository --repo-root "$repo_root"

echo "==> Building frontend locally"
# WSL's system npm exists but its Node is too old for the vite/rolldown
# toolchain (it needs node:util's styleText, added after Node 18), while the
# Windows-side Node is new enough. `command -v npm` cannot tell those apart, so
# the operator states the intent: build on Windows, then set this to ship the
# artifacts. There is deliberately no automatic fallback — a build that fails
# must fail the deploy, not quietly ship a stale bundle.
if [[ "${SKIP_FRONTEND_BUILD:-}" == "1" ]]; then
  echo "==> SKIP_FRONTEND_BUILD=1: verifying the existing commit-bound bundle"
  "$manifest_python" "$manifest_tool" verify \
    --repo-root "$repo_root" \
    --dist "$repo_root/frontend/dist" \
    --expected-commit "$commit"
elif command -v npm >/dev/null 2>&1; then
  (cd frontend && npm ci --no-audit --no-fund && npm run build)
  git update-index -q --refresh || true
  if ! git diff-index --quiet HEAD -- || [[ -n "$(git ls-files --others --exclude-standard)" ]]; then
    echo "BLOCKED: frontend build changed repository inputs; review and commit them before deploying" >&2
    exit 2
  fi
  "$manifest_python" "$manifest_tool" guard-repository --repo-root "$repo_root"
  "$manifest_python" "$manifest_tool" create \
    --repo-root "$repo_root" \
    --dist "$repo_root/frontend/dist" \
    --expected-commit "$commit"
  "$manifest_python" "$manifest_tool" verify \
    --repo-root "$repo_root" \
    --dist "$repo_root/frontend/dist" \
    --expected-commit "$commit"
else
  echo "BLOCKED: npm is unavailable; run scripts/build-frontend.ps1 on Windows, then deploy with SKIP_FRONTEND_BUILD=1" >&2
  exit 2
fi
deploy_stage="$(mktemp -d /tmp/studio-deploy-stage.XXXXXXXX)"
cleanup_deploy_stage() {
  if [[ -n "${deploy_stage:-}" \
        && -d "$deploy_stage" \
        && ! -L "$deploy_stage" \
        && "$deploy_stage" == /tmp/studio-deploy-stage.* ]]; then
    rm -rf -- "$deploy_stage"
  elif [[ -n "${deploy_stage:-}" ]]; then
    echo "WARNING: refusing to clean unexpected deploy staging path: $deploy_stage" >&2
  fi
}
remote_stage=""
cleanup_remote_stage() {
  [[ -n "${remote_stage:-}" ]] || return 0
  if ! ssh "$ssh_host" 'bash -s' -- "$remote_stage" <<'REMOTE'
set -euo pipefail
stage="$1"
[[ "$stage" =~ ^/tmp/yoru-studio-deploy\.[A-Za-z0-9]{8}$ ]] || exit 1
if [[ -e "$stage" ]]; then
  [[ -d "$stage" && ! -L "$stage" \
        && "$(readlink -f -- "$stage")" == "$stage" \
        && "$(stat -c '%u' "$stage")" -eq "$(id -u)" ]] || exit 1
  lock_dir=/run/lock/studio-backup
  lock_file=$lock_dir/operation.lock
  if [[ -e "$lock_dir" || -e "$lock_file" ]]; then
    [[ -d "$lock_dir" && ! -L "$lock_dir" \
          && "$(stat -c '%u' "$lock_dir")" -eq 0 \
          && -z "$(find "$lock_dir" -maxdepth 0 -perm /022 -print -quit)" \
          && -f "$lock_file" && ! -L "$lock_file" \
          && "$(stat -c '%u' "$lock_file")" -eq 0 \
          && -z "$(find "$lock_file" -maxdepth 0 -perm /002 -print -quit)" \
          && -w "$lock_file" ]] || exit 0
    exec 9>>"$lock_file"
    # An active remote deploy owns its staging cleanup. Never remove its
    # source tree merely because the controlling SSH connection was lost.
    flock -w 5 9 || exit 0
  fi
  rm -rf -- "$stage"
fi
REMOTE
  then
    echo "WARNING: could not clean remote deploy staging path: $remote_stage" >&2
  fi
}
cleanup_all() {
  cleanup_remote_stage
  cleanup_deploy_stage
}
trap cleanup_all EXIT

# The network source is a fresh archive of the exact commit, not the checkout.
# This deny-by-construction boundary means ignored local files can never ride
# along merely because a future filename was missing from the rsync excludes.
git archive --format=tar "$commit" | tar -xf - -C "$deploy_stage"
mkdir -p "$deploy_stage/src/studio/web/static/app"
cp -a frontend/dist/. "$deploy_stage/src/studio/web/static/app/"
"$manifest_python" "$manifest_tool" verify-bundle \
  --dist "$deploy_stage/src/studio/web/static/app" \
  --expected-commit "$commit"
deploy_filter="$deploy_stage/scripts/deploy-rsync-filter.txt"
[[ -f "$deploy_filter" && ! -L "$deploy_filter" ]] || {
  echo "BLOCKED: deploy rsync filter is missing from the committed release tree" >&2
  exit 2
}

echo "==> Preparing an isolated remote release staging directory"
remote_stage="$(ssh "$ssh_host" 'bash -s' -- "$remote_dir" <<'REMOTE'
set -euo pipefail
remote_dir="$1"
remote_probe="/${remote_dir#/}/"
if [[ ! "$remote_dir" =~ ^/[A-Za-z0-9._/-]+$ \
      || "$remote_dir" == "/" \
      || "$remote_dir" == */ \
      || "$remote_dir" == *"//"* \
      || "$remote_probe" == *"/../"* \
      || "$remote_probe" == *"/./"* ]]; then
  echo "BLOCKED: remote directory must be a canonical absolute non-root path" >&2
  exit 2
fi
if [[ -L "$remote_dir" || "$(readlink -m -- "$remote_dir")" != "$remote_dir" ]]; then
  echo "BLOCKED: remote project directory must be a non-symlink literal path" >&2
  exit 2
fi
stage="$(mktemp -d /tmp/yoru-studio-deploy.XXXXXXXX)"
chmod 0700 "$stage"
printf '%s\n' "$stage"
REMOTE
)"
remote_stage="${remote_stage//$'\r'/}"
[[ "$remote_stage" =~ ^/tmp/yoru-studio-deploy\.[A-Za-z0-9]{8}$ ]] || {
  echo "BLOCKED: remote host returned an unsafe deploy staging path: $remote_stage" >&2
  exit 2
}

echo "==> Syncing immutable release inputs to ${ssh_host}:${remote_stage}"
rsync -az --delete-delay --no-links \
  --chmod=Du=rwx,Dgo=rx,Fu=rw,Fgo=r \
  --exclude-from="$deploy_filter" \
  "$deploy_stage/" "$ssh_host:$remote_stage/"

echo "==> Running server-side deploy (commit $commit)"
ssh "$ssh_host" 'bash -s' -- "$remote_dir" "$commit" "$remote_stage" <<'REMOTE'
set -euo pipefail
remote_dir="$1"
commit="$2"
stage="$3"
remote_probe="/${remote_dir#/}/"
lock_dir=/run/lock/studio-backup
lock_file=$lock_dir/operation.lock

if [[ ! "$remote_dir" =~ ^/[A-Za-z0-9._/-]+$ \
      || "$remote_dir" == "/" \
      || "$remote_dir" == */ \
      || "$remote_dir" == *"//"* \
      || "$remote_probe" == *"/../"* \
      || "$remote_probe" == *"/./"* \
      || -L "$remote_dir" \
      || "$(readlink -m -- "$remote_dir")" != "$remote_dir" ]]; then
  echo "BLOCKED: remote project directory is unsafe: $remote_dir" >&2
  exit 2
fi
[[ "$stage" =~ ^/tmp/yoru-studio-deploy\.[A-Za-z0-9]{8}$ \
      && -d "$stage" \
      && ! -L "$stage" \
      && "$(readlink -f -- "$stage")" == "$stage" \
      && "$(stat -c '%u' "$stage")" -eq "$(id -u)" ]] || {
  echo "BLOCKED: remote release staging directory is unsafe: $stage" >&2
  exit 2
}
cleanup_stage() {
  if [[ "${bootstrap_used:-false}" == true \
        && "${automation_refreshed:-false}" != true ]]; then
    echo "ERROR: legacy backup timers were stopped for lock bootstrap but the root-owned automation refresh did not finish; keep them stopped and rerun the reviewed installer before recovery" >&2
  fi
  case "$stage" in
    /tmp/yoru-studio-deploy.????????) rm -rf -- "$stage" ;;
    *) echo "WARNING: refusing unsafe remote staging cleanup: $stage" >&2 ;;
  esac
}
trap cleanup_stage EXIT

lock_ready() {
  [[ -d "$lock_dir" && ! -L "$lock_dir" \
        && "$(stat -c '%u' "$lock_dir")" -eq 0 \
        && -z "$(find "$lock_dir" -maxdepth 0 -perm /022 -print -quit)" \
        && -f "$lock_file" && ! -L "$lock_file" \
        && "$(stat -c '%u' "$lock_file")" -eq 0 \
        && -z "$(find "$lock_file" -maxdepth 0 -perm /002 -print -quit)" \
        && -w "$lock_file" ]]
}

bootstrap_used=false
automation_refreshed=false
bootstrap_operation_lock() {
  lock_ready && return 0
  docker_socket=/var/run/docker.sock
  [[ -S "$docker_socket" && -r "$docker_socket" && -w "$docker_socket" ]] || {
    echo "BLOCKED: deploy user cannot access the system Docker socket" >&2
    exit 2
  }
  lock_group="$(stat -c '%G' "$docker_socket")"
  [[ "$lock_group" =~ ^[A-Za-z_][A-Za-z0-9_.-]*$ ]] || {
    echo "BLOCKED: Docker socket has an unusable group: $lock_group" >&2
    exit 2
  }
  [[ ! -e "$lock_dir" || ( -d "$lock_dir" && ! -L "$lock_dir" \
        && "$(stat -c '%u' "$lock_dir")" -eq 0 ) ]] || {
    echo "BLOCKED: existing operation lock directory is unsafe" >&2
    exit 2
  }
  [[ ! -e "$lock_file" || ( -f "$lock_file" && ! -L "$lock_file" \
        && "$(stat -c '%u' "$lock_file")" -eq 0 ) ]] || {
    echo "BLOCKED: existing operation lock file is unsafe" >&2
    exit 2
  }
  legacy_lock=/run/lock/studio-backup.lock
  if [[ -e "$legacy_lock" ]]; then
    [[ -f "$legacy_lock" && ! -L "$legacy_lock" \
          && "$(stat -c '%u' "$legacy_lock")" -eq 0 ]] || {
      echo "BLOCKED: legacy backup lock is unsafe: $legacy_lock" >&2
      exit 2
    }
  fi
  timer_units=(
    studio-backup-daily.timer
    studio-backup-retention.timer
    studio-backup-check.timer
    studio-backup-capacity.timer
  )
  service_units=(
    studio-backup-daily.service
    studio-backup-retention.service
    studio-backup-check.service
    studio-backup-capacity.service
  )
  bootstrap_used=true
  echo "==> One-time operation-lock bootstrap: quiescing legacy backup timers"
  for unit in "${timer_units[@]}"; do
    if systemctl cat "$unit" >/dev/null 2>&1; then
      sudo systemctl stop "$unit"
    fi
  done
  deadline=$((SECONDS + 7200))
  for unit in "${service_units[@]}"; do
    while systemctl is-active --quiet "$unit"; do
      (( SECONDS < deadline )) || {
        echo "BLOCKED: timed out waiting for legacy backup service: $unit" >&2
        exit 1
      }
      sleep 2
    done
  done

  if [[ -e "$legacy_lock" ]]; then
    sudo flock -w 7200 "$legacy_lock" true || {
      echo "BLOCKED: timed out waiting for the legacy backup lock" >&2
      exit 1
    }
  fi

  sudo install -d -m 0750 -o root -g "$lock_group" "$lock_dir"
  sudo touch -- "$lock_file"
  sudo chown root:"$lock_group" "$lock_file"
  sudo chmod 0660 "$lock_file"
  lock_ready || {
    echo "BLOCKED: one-time operation lock bootstrap did not produce a safe lock" >&2
    exit 2
  }
}

bootstrap_operation_lock
exec 8>>"$lock_file"
flock -w 7200 8 || {
  echo "BLOCKED: timed out waiting for the active backup/restore/deploy operation" >&2
  exit 1
}

# Creation, ownership/mode repair and every content mutation happen only after
# the shared lock. A second deploy may upload its unique stage concurrently,
# but cannot change this live build context until the first deploy exits.
sudo install -d -m 0750 -o "$(id -un)" -g "$(id -gn)" "$remote_dir"
mode="$(stat -c '%a' "$remote_dir")"
if (( (8#$mode & 8#022) != 0 )); then
  echo "BLOCKED: remote project directory remains group/other writable: $remote_dir ($mode)" >&2
  exit 2
fi
unsafe_link="$(find "$remote_dir" -xdev -type l -print -quit)"
[[ -z "$unsafe_link" ]] || {
  echo "BLOCKED: refusing to rsync through a destination symlink: $unsafe_link" >&2
  exit 2
}
# Repair the legacy 0777 tree only after old timers are quiescent and this
# deploy owns the new lock. Any path the deploy user cannot tighten blocks.
chmod 0750 "$remote_dir"
find "$remote_dir" -xdev -type d -exec chmod 0750 {} +
find "$remote_dir" -xdev -type f -exec chmod 0640 {} +
if [[ -f "$remote_dir/.env.production" ]]; then
  chmod 0600 "$remote_dir/.env.production"
fi
unsafe_mode="$(find "$remote_dir" -xdev -perm /022 -print -quit)"
[[ -z "$unsafe_mode" ]] || {
  echo "BLOCKED: refusing to rsync into a group/other-writable path: $unsafe_mode" >&2
  exit 2
}
filter="$stage/scripts/deploy-rsync-filter.txt"
[[ -f "$filter" && ! -L "$filter" ]] || {
  echo "BLOCKED: staged deploy rsync filter is missing or unsafe" >&2
  exit 2
}
rsync -a --delete-delay --no-links \
  --chmod=Du=rwx,Dgo=rx,Fu=rw,Fgo=r \
  --exclude-from="$filter" \
  "$stage/" "$remote_dir/"

# Refresh root-owned scripts and tmpfiles while the synchronized tree is
# stable under the lock. This also re-enables any timers stopped by bootstrap.
[[ -f "$remote_dir/scripts/install-backup-automation-linux.sh" \
      && ! -L "$remote_dir/scripts/install-backup-automation-linux.sh" ]] || {
  echo "BLOCKED: synchronized backup automation installer is missing or unsafe" >&2
  exit 2
}
sudo bash "$remote_dir/scripts/install-backup-automation-linux.sh"
automation_refreshed=true
export STUDIO_OPERATION_LOCK_FD=8
cd "$remote_dir"
bash scripts/deploy-linux.sh "$remote_dir" "$commit"
REMOTE
remote_stage=""
