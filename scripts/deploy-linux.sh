#!/usr/bin/env bash
# Server-side deploy for Yoru Studio. Runs on the app host in the project dir.
# Discipline: stop old containers BEFORE migrating/starting new ones — two
# app versions must never write the same SQLite file.
set -euo pipefail
umask 027

project_dir="${1:-/opt/yoru-studio}"
production_commit="${2:-${STUDIO_BUILD_COMMIT:-}}"
if [[ ! "$production_commit" =~ ^[0-9a-f]{40}$ ]]; then
  echo "BLOCKED: exact 40-character production commit is required" >&2
  exit 2
fi
export STUDIO_BUILD_COMMIT="$production_commit"

project_probe="/${project_dir#/}/"
if [[ ! "$project_dir" =~ ^/[A-Za-z0-9._/-]+$ \
      || "$project_dir" == "/" \
      || "$project_dir" == */ \
      || "$project_dir" == *"//"* \
      || "$project_probe" == *"/../"* \
      || "$project_probe" == *"/./"* ]]; then
  echo "BLOCKED: project directory must be a canonical absolute non-root path" >&2
  exit 2
fi
if [[ ! -d "$project_dir" \
      || -L "$project_dir" \
      || "$(readlink -f -- "$project_dir")" != "$project_dir" ]]; then
  echo "BLOCKED: project directory must be an existing non-symlink literal path" >&2
  exit 2
fi

cd "$project_dir"

if [[ ! -f .env.production || -L .env.production ]]; then
  echo "BLOCKED: $project_dir/.env.production must be a regular non-symlink file" >&2
  exit 2
fi

assert_project_has_no_symlinks() {
  local unsafe_link
  unsafe_link="$(find "$project_dir" -xdev -type l -print -quit)"
  if [[ -n "$unsafe_link" ]]; then
    echo "BLOCKED: deployment tree contains a symbolic link: $unsafe_link" >&2
    exit 2
  fi
}

tighten_project_permissions() {
  chmod 0750 "$project_dir"
  find "$project_dir" -xdev -type d -exec chmod 0750 {} +
  find "$project_dir" -xdev -type f -exec chmod 0640 {} +
  chmod 0600 "$project_dir/.env.production"
}

assert_project_permissions() {
  local critical mode unsafe
  assert_project_has_no_symlinks
  for critical in \
    "$project_dir" \
    "$project_dir/docker-compose.yml" \
    "$project_dir/.env.production"; do
    [[ -e "$critical" ]] || {
      echo "BLOCKED: required deployment path is missing: $critical" >&2
      exit 2
    }
    mode="$(stat -c '%a' "$critical")"
    if (( (8#$mode & 8#022) != 0 )); then
      echo "BLOCKED: deployment path is group/other writable: $critical ($mode)" >&2
      exit 2
    fi
  done
  unsafe="$(find "$project_dir" -xdev -perm /022 -print -quit)"
  if [[ -n "$unsafe" ]]; then
    echo "BLOCKED: project tree contains a group/other-writable path: $unsafe" >&2
    exit 2
  fi
}

acquire_operation_lock() {
  local lock_file=/run/lock/studio-backup/operation.lock
  local lock_dir=/run/lock/studio-backup
  command -v flock >/dev/null 2>&1 || {
    echo "BLOCKED: flock is required for safe deployment" >&2
    exit 2
  }
  [[ -d "$lock_dir" && ! -L "$lock_dir" \
        && "$(stat -c '%u' "$lock_dir")" -eq 0 \
        && -z "$(find "$lock_dir" -maxdepth 0 -perm /022 -print -quit)" ]] || {
    echo "BLOCKED: root-owned Studio operation lock directory is missing or unsafe; reinstall backup automation" >&2
    exit 2
  }
  [[ -f "$lock_file" && ! -L "$lock_file" \
        && "$(stat -c '%u' "$lock_file")" -eq 0 \
        && -z "$(find "$lock_file" -maxdepth 0 -perm /002 -print -quit)" \
        && -w "$lock_file" ]] || {
    echo "BLOCKED: Studio operation lock is unsafe or inaccessible to the deploy user; reinstall backup automation" >&2
    exit 2
  }
  if [[ "${STUDIO_OPERATION_LOCK_FD:-}" == "8" \
        && -e /proc/$$/fd/8 \
        && "$(readlink -f /proc/$$/fd/8)" == "$lock_file" ]]; then
    flock -n 8 || {
      echo "BLOCKED: inherited Studio operation lock is not held" >&2
      exit 2
    }
    return
  fi
  exec 8>>"$lock_file"
  flock -w 7200 8 || {
    echo "BLOCKED: timed out waiting for the active backup/restore/deploy operation" >&2
    exit 1
  }
}

# This root-owned, non-replaceable lock is shared with the timer jobs, restore
# tools and the local-side release handoff. Hold it through all project-tree
# checks, backup, image build, migration, health/provenance checks and marker
# update. When deploy-from-local.sh already owns fd 8, verify and reuse it.
acquire_operation_lock
assert_project_has_no_symlinks
tighten_project_permissions
assert_project_permissions

# Frontend bundle must arrive pre-built (no node on the server, ever).
if [[ ! -f src/studio/web/static/app/index.html ]]; then
  echo "BLOCKED: frontend bundle missing (src/studio/web/static/app)." >&2
  echo "Build locally with: cd frontend && npm run build, then sync dist." >&2
  exit 2
fi

manifest_tool="$project_dir/scripts/frontend-bundle-manifest.py"
if [[ ! -f "$manifest_tool" || ! -f src/studio/web/static/app/build-manifest.json ]]; then
  echo "BLOCKED: verified frontend build manifest is required" >&2
  exit 2
fi
python3 "$manifest_tool" verify \
  --repo-root "$project_dir" \
  --dist "$project_dir/src/studio/web/static/app" \
  --expected-commit "$production_commit"

chmod 600 .env.production
docker compose --env-file .env.production config >/dev/null

# Pre-deploy backup whenever an existing app container proves this is not a
# first deployment. Run the backup through that exact container rather than
# the mutable Compose image tag: a failed prior build may have retagged the
# service image while the live container correctly remains on the old release.
# If the app was deliberately stopped, start it only for the backup and restore
# its stopped state before any build or migration work begins.
existing_app_id="$(
  docker compose --env-file .env.production ps --all --quiet app
)"
if [[ -n "$existing_app_id" ]]; then
  existing_app_was_running="$(
    docker inspect --format '{{.State.Running}}' "$existing_app_id"
  )"
  [[ "$existing_app_was_running" == true || "$existing_app_was_running" == false ]] || {
    echo "BLOCKED: existing app container returned an invalid running state" >&2
    exit 2
  }

  started_for_backup=false
  if [[ "$existing_app_was_running" != true ]]; then
    docker start "$existing_app_id" >/dev/null
    started_for_backup=true
  fi

  backup_failed=false
  if ! docker exec -i "$existing_app_id" \
      studio db-backup --reason pre_deploy \
      </dev/null; then
    backup_failed=true
  fi

  if [[ "$started_for_backup" == true ]]; then
    docker stop --time 30 "$existing_app_id" >/dev/null || {
      echo "BLOCKED: could not restore the pre-deploy app stopped state" >&2
      exit 1
    }
  fi
  [[ "$backup_failed" == false ]] || {
    echo "BLOCKED: pre-deploy database backup failed" >&2
    exit 1
  }
fi

build_args=(--pull)
if [[ -n "${STUDIO_PIP_INDEX_URL:-}" ]]; then
  build_args+=(--build-arg "PIP_INDEX_URL=${STUDIO_PIP_INDEX_URL}")
fi
docker compose --env-file .env.production build "${build_args[@]}"

# Stop old writers, then migrate, then start the new version.
docker compose --env-file .env.production stop scheduler app

docker compose --env-file .env.production run --rm --no-deps app \
  studio init-db \
  </dev/null

docker compose --env-file .env.production up -d app

host_port="$(
  sed -n 's/^STUDIO_HOST_PORT=//p' .env.production | tail -n 1
)"
host_port="${host_port//$'\r'/}"
host_port="${host_port:-18800}"

healthy=false
for _ in $(seq 1 30); do
  if curl --fail --silent --show-error \
    "http://127.0.0.1:${host_port}/health" >/dev/null; then
    healthy=true
    break
  fi
  sleep 2
done

if [[ "$healthy" != true ]]; then
  docker compose --env-file .env.production ps
  docker compose --env-file .env.production logs --tail 100 app
  echo "Deployment health check failed" >&2
  exit 1
fi

verify_service_identity() {
  local service="$1" container_id image_commit
  container_id="$(
    docker compose --env-file .env.production ps --status running --quiet "$service"
  )"
  if [[ -z "$container_id" ]]; then
    echo "BLOCKED: $service has no running container" >&2
    exit 1
  fi
  image_commit="$(
    docker inspect --format '{{ index .Config.Labels "org.opencontainers.image.revision" }}' \
      "$container_id"
  )"
  if [[ "$image_commit" != "$production_commit" ]]; then
    echo "BLOCKED: $service image revision is $image_commit, expected $production_commit" >&2
    exit 1
  fi
  docker compose --env-file .env.production exec -T "$service" \
    python /usr/local/lib/studio/frontend-bundle-manifest.py verify-installed \
      --expected-commit "$production_commit"
}

# A passing HTTP health check is not provenance. Confirm both the immutable
# image label/backend environment and every installed frontend file before the
# deployment marker can move.
verify_service_identity app

docker compose --env-file .env.production up -d scheduler cloudflared
for _ in $(seq 1 15); do
  scheduler_id="$(
    docker compose --env-file .env.production ps --status running --quiet scheduler
  )"
  tunnel_id="$(
    docker compose --env-file .env.production ps --status running --quiet cloudflared
  )"
  if [[ -n "$scheduler_id" && -n "$tunnel_id" ]]; then
    break
  fi
  sleep 2
done
[[ -n "${scheduler_id:-}" && -n "${tunnel_id:-}" ]] || {
  docker compose --env-file .env.production ps
  echo "BLOCKED: scheduler or cloudflared did not reach running state" >&2
  exit 1
}
verify_service_identity scheduler
assert_project_permissions
docker compose --env-file .env.production ps
commit_tmp=".deployed-commit.tmp.$$"
printf '%s\n' "$production_commit" >"$commit_tmp"
chmod 0640 "$commit_tmp"
mv -f "$commit_tmp" .deployed-commit
