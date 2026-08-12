from __future__ import annotations

import importlib.util
import subprocess
import sys
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]
TOOL_PATH = ROOT / "scripts" / "frontend-bundle-manifest.py"
SPEC = importlib.util.spec_from_file_location("frontend_bundle_manifest", TOOL_PATH)
assert SPEC is not None and SPEC.loader is not None
manifest_tool = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = manifest_tool
SPEC.loader.exec_module(manifest_tool)


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-C", str(repo), *args],
        check=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )


def _repo(tmp_path: Path) -> tuple[Path, Path, str]:
    repo = tmp_path / "repo"
    frontend = repo / "frontend"
    dist = frontend / "dist"
    (frontend / "src").mkdir(parents=True)
    (dist / "assets").mkdir(parents=True)
    (frontend / ".gitignore").write_text("dist/\nnode_modules/\n")
    (frontend / "package-lock.json").write_text('{"lockfileVersion": 3}\n')
    (frontend / "package.json").write_text('{"scripts":{"build":"vite build"}}\n')
    (frontend / "src" / "main.ts").write_text("export const version = 1;\n")
    (dist / "index.html").write_text("<script src=/assets/app.js></script>\n")
    (dist / "assets" / "app.js").write_text("console.log('ok');\n")
    (dist / "assets" / "app.css").write_text("body { color: black; }\n")
    _git(repo, "init")
    _git(repo, "config", "user.email", "tests@example.invalid")
    _git(repo, "config", "user.name", "Deployment Tests")
    _git(repo, "add", "frontend")
    _git(repo, "commit", "-m", "fixture")
    commit = subprocess.check_output(
        ["git", "-C", str(repo), "rev-parse", "HEAD"], text=True
    ).strip()
    return repo, dist, commit


def test_manifest_binds_commit_source_lock_and_bundle(tmp_path: Path) -> None:
    repo, dist, commit = _repo(tmp_path)
    created = manifest_tool.create_manifest(repo, dist, commit)

    assert created["commit"] == commit
    assert created["package_lock"]["path"] == "frontend/package-lock.json"
    assert {item["path"] for item in created["bundle"]} == {
        "assets/app.css",
        "assets/app.js",
        "index.html",
    }
    verified = manifest_tool.verify_repository_bundle(repo, dist, commit)
    assert verified["status"] == "ok"


def test_verify_rejects_asset_or_source_drift(tmp_path: Path) -> None:
    repo, dist, commit = _repo(tmp_path)
    manifest_tool.create_manifest(repo, dist, commit)

    (dist / "assets" / "app.js").write_text("console.log('tampered');\n")
    with pytest.raises(manifest_tool.ManifestError, match="bundle file hashes"):
        manifest_tool.verify_bundle(dist, commit)

    (dist / "assets" / "app.js").write_text("console.log('ok');\n")
    (repo / "frontend" / "src" / "main.ts").write_text(
        "export const version = 2;\n"
    )
    with pytest.raises(manifest_tool.ManifestError, match="frontend source hashes"):
        manifest_tool.verify_repository_bundle(repo, dist, commit)


def test_create_rejects_source_that_does_not_match_commit(tmp_path: Path) -> None:
    repo, dist, commit = _repo(tmp_path)
    (repo / "frontend" / "src" / "main.ts").write_text(
        "export const version = 2;\n"
    )

    with pytest.raises(manifest_tool.ManifestError, match="expected commit"):
        manifest_tool.create_manifest(repo, dist, commit)


def test_create_rejects_untracked_or_ignored_frontend_input(tmp_path: Path) -> None:
    repo, dist, commit = _repo(tmp_path)
    (repo / "frontend" / ".gitignore").write_text(
        "dist/\nnode_modules/\n.env.local\n"
    )
    _git(repo, "add", "frontend/.gitignore")
    _git(repo, "commit", "-m", "ignore local environment")
    commit = subprocess.check_output(
        ["git", "-C", str(repo), "rev-parse", "HEAD"], text=True
    ).strip()
    (repo / "frontend" / ".env.local").write_text("SECRET=must-not-bind\n")

    with pytest.raises(manifest_tool.ManifestError, match="file set differs from Git"):
        manifest_tool.create_manifest(repo, dist, commit)


def test_verify_rejects_old_commit_and_forbidden_bundle_output(tmp_path: Path) -> None:
    repo, dist, commit = _repo(tmp_path)
    manifest_tool.create_manifest(repo, dist, commit)

    with pytest.raises(manifest_tool.ManifestError, match="manifest commit mismatch"):
        manifest_tool.verify_bundle(dist, "0" * 40)

    (dist / "review.zip").write_bytes(b"not a deployable asset")
    with pytest.raises(manifest_tool.ManifestError, match="forbidden"):
        manifest_tool.create_manifest(repo, dist, commit)


def test_repository_guard_rejects_ignored_secret_in_docker_source(
    tmp_path: Path,
) -> None:
    repo, _, _ = _repo(tmp_path)
    (repo / ".gitignore").write_text(".env.*\n")
    hidden = repo / "src" / "studio" / ".env.production"
    hidden.parent.mkdir(parents=True)
    hidden.write_text("SECRET=must-not-travel\n")

    with pytest.raises(manifest_tool.ManifestError, match="secret environment file"):
        manifest_tool.guard_repository(repo)


def test_env_prefix_is_always_forbidden() -> None:
    assert (
        manifest_tool._forbidden_reason("src/studio/.env")
        == "secret environment file"
    )
    assert (
        manifest_tool._forbidden_reason("src/studio/.env.production")
        == "secret environment file"
    )
    assert (
        manifest_tool._forbidden_reason("src/studio/.envrc")
        == "secret environment file"
    )


@pytest.mark.parametrize(
    ("relative", "message"),
    [
        ("src/studio/backups/copy.bin", "runtime directory"),
        ("src/studio/uploads/originals/1.jpg", "runtime directory"),
        ("config/studio.sqlite3", "SQLite runtime file"),
        ("config/STUDIO.SQLITE3-WAL", "SQLite runtime file"),
        ("config/studio.sqlite-journal", "SQLite runtime file"),
        ("config/studio.db-wal", "SQLite runtime file"),
    ],
)
def test_repository_guard_rejects_ignored_runtime_in_docker_source(
    tmp_path: Path, relative: str, message: str
) -> None:
    repo, _, _ = _repo(tmp_path)
    hidden = repo / relative
    hidden.parent.mkdir(parents=True, exist_ok=True)
    hidden.write_bytes(b"must not enter image context")

    with pytest.raises(manifest_tool.ManifestError, match=message):
        manifest_tool.guard_repository(repo)


def test_deploy_sync_uses_commit_only_staging_tree() -> None:
    script = (ROOT / "scripts" / "deploy-from-local.sh").read_text(
        encoding="utf-8"
    )
    deploy_filter = (
        ROOT / "scripts" / "deploy-rsync-filter.txt"
    ).read_text(encoding="utf-8")

    assert 'git archive --format=tar "$commit"' in script
    assert (
        'cp -a frontend/dist/. "$deploy_stage/src/studio/web/static/app/"'
        in script
    )
    assert '"$deploy_stage/" "$ssh_host:$remote_stage/"' in script
    assert '"$deploy_stage/" "$ssh_host:$remote_dir/"' not in script
    assert "./ \"$ssh_host:$remote_dir/\"" not in script
    assert "--no-links" in script
    assert "/.env*" in deploy_filter
    assert "**/backups/" in deploy_filter
    assert "**/uploads/" in deploy_filter
    assert "**/*.sqlite3*" in deploy_filter
    assert "**/*.sqlite*" in deploy_filter


def test_concurrent_deploy_cannot_mutate_project_before_shared_lock() -> None:
    local_deploy = (ROOT / "scripts" / "deploy-from-local.sh").read_text(
        encoding="utf-8"
    )
    remote_deploy = (ROOT / "scripts" / "deploy-linux.sh").read_text(
        encoding="utf-8"
    )

    assert "mktemp -d /tmp/yoru-studio-deploy.XXXXXXXX" in local_deploy
    lock_index = local_deploy.index("flock -w 7200 8")
    destination_check_index = local_deploy.index(
        "refusing to rsync through a destination symlink"
    )
    project_sync_index = local_deploy.index('"$stage/" "$remote_dir/"')
    deploy_index = local_deploy.index(
        'bash scripts/deploy-linux.sh "$remote_dir" "$commit"'
    )
    assert lock_index < destination_check_index < project_sync_index < deploy_index
    assert "export STUDIO_OPERATION_LOCK_FD=8" in local_deploy
    assert '"${STUDIO_OPERATION_LOCK_FD:-}" == "8"' in remote_deploy
    assert '"$(readlink -f /proc/$$/fd/8)" == "$lock_file"' in remote_deploy


def test_first_lock_rollout_quiesces_legacy_jobs_and_repairs_under_lock() -> None:
    script = (ROOT / "scripts" / "deploy-from-local.sh").read_text(
        encoding="utf-8"
    )

    trap_index = script.index("trap cleanup_stage EXIT")
    bootstrap_call_index = script.index("bootstrap_operation_lock\n")
    docker_validation_index = script.index(
        "deploy user cannot access the system Docker socket"
    )
    unsafe_lock_validation_index = script.index(
        "existing operation lock directory is unsafe"
    )
    timer_stop_index = script.index('sudo systemctl stop "$unit"')
    legacy_lock_wait_index = script.index(
        'sudo flock -w 7200 "$legacy_lock" true'
    )
    lock_create_index = script.index(
        'sudo install -d -m 0750 -o root -g "$lock_group" "$lock_dir"'
    )
    acquire_index = script.index('exec 8>>"$lock_file"')
    directory_tighten_index = script.index('chmod 0750 "$remote_dir"')
    repair_index = script.index(
        'find "$remote_dir" -xdev -type d -exec chmod 0750 {} +'
    )
    file_repair_index = script.index(
        'find "$remote_dir" -xdev -type f -exec chmod 0640 {} +'
    )
    safe_mode_check_index = script.index(
        'unsafe_mode="$(find "$remote_dir" -xdev -perm /022 -print -quit)"'
    )
    project_sync_index = script.index('"$stage/" "$remote_dir/"')
    installer_index = script.index(
        'sudo bash "$remote_dir/scripts/install-backup-automation-linux.sh"'
    )

    assert "studio-backup-daily.timer" in script
    assert "studio-backup-capacity.service" in script
    assert "legacy_lock=/run/lock/studio-backup.lock" in script
    assert 'sudo touch -- "$lock_file"' in script
    assert (
        trap_index
        < docker_validation_index
        < unsafe_lock_validation_index
        < timer_stop_index
        < legacy_lock_wait_index
        < lock_create_index
        < bootstrap_call_index
        < acquire_index
        < directory_tighten_index
        < repair_index
        < file_repair_index
        < safe_mode_check_index
        < project_sync_index
        < installer_index
    )


def test_final_ssh_failure_keeps_safe_remote_stage_cleanup_armed() -> None:
    script = (ROOT / "scripts" / "deploy-from-local.sh").read_text(
        encoding="utf-8"
    )
    cleanup_start = script.index("cleanup_remote_stage()")
    cleanup_end = script.index("cleanup_all()")
    cleanup = script[cleanup_start:cleanup_end]
    trap_index = script.index("trap cleanup_all EXIT")
    stage_create_index = script.index(
        'remote_stage="$(ssh "$ssh_host" \'bash -s\' -- "$remote_dir"'
    )
    final_ssh_index = script.index(
        'ssh "$ssh_host" \'bash -s\' -- "$remote_dir" "$commit" "$remote_stage"'
    )
    disarm_index = script.rindex('remote_stage=""')

    assert "cleanup_remote_stage_enabled=false" not in script
    assert 'ssh "$ssh_host" \'bash -s\' -- "$remote_stage"' in cleanup
    assert "could not clean remote deploy staging path" in cleanup
    assert 'flock -w 5 9 || exit 0' in cleanup
    assert cleanup.index("flock -w 5 9") < cleanup.index('rm -rf -- "$stage"')
    assert trap_index < stage_create_index < final_ssh_index < disarm_index


def test_docker_context_is_allow_listed_then_re_denies_runtime_data() -> None:
    lines = [
        line.strip()
        for line in (ROOT / ".dockerignore")
        .read_text(encoding="utf-8")
        .splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    ]

    assert lines[0] == "**"
    last_allow = max(
        index for index, line in enumerate(lines) if line.startswith("!")
    )
    for pattern in (
        "**/.env*",
        "**/backups/",
        "**/uploads/",
        "**/*.sqlite",
        "**/*.sqlite*",
        "**/*.sqlite3*",
        "**/*.db",
    ):
        assert lines.index(pattern) > last_allow


def test_root_backup_does_not_trust_deploy_compose_or_dotenv() -> None:
    common = (ROOT / "scripts" / "backup-common-linux.sh").read_text(
        encoding="utf-8"
    )
    backup = (ROOT / "scripts" / "backup-linux.sh").read_text(
        encoding="utf-8"
    )
    installer = (
        ROOT / "scripts" / "install-backup-automation-linux.sh"
    ).read_text(encoding="utf-8")

    assert "docker compose" not in common + backup
    assert ".env.production" not in common + backup
    assert "STUDIO_APP_CONTAINER" in common
    assert "STUDIO_DATA_VOLUME" in common
    assert "docker container inspect --format '{{.Image}}'" in backup
    assert '"$backup_image" \\' in backup
    assert "/opt/studio-backup/" in installer
    assert 'install -m 700 -o root -g root' in installer
    assert "/run/lock/studio-backup/operation.lock" in common
    assert "/etc/tmpfiles.d/studio-backup.conf" in installer
    assert "0660 root %s" in installer


def test_image_build_and_migration_backup_use_persistent_locked_inputs() -> None:
    dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    compose = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    deploy = (ROOT / "scripts" / "deploy-linux.sh").read_text(
        encoding="utf-8"
    )
    local_deploy = (ROOT / "scripts" / "deploy-from-local.sh").read_text(
        encoding="utf-8"
    )
    windows_build = (ROOT / "scripts" / "build-frontend.ps1").read_text(
        encoding="utf-8"
    )

    assert "npm ci --no-audit --no-fund" in local_deploy
    assert "npm ci --no-audit --no-fund" in windows_build
    assert dockerfile.count("uv sync --frozen") >= 2
    assert "uv lock --check" in dockerfile
    config_copy_index = dockerfile.index("COPY config ./config")
    config_dir_mode_index = dockerfile.index("chmod 0755 ./config")
    config_file_mode_index = dockerfile.index(
        "chmod 0444 ./config/config.example.toml"
    )
    runtime_user_index = dockerfile.index("USER studio")
    runtime_read_check_index = dockerfile.index(
        "RUN test -r /app/config/config.example.toml"
    )
    assert (
        config_copy_index
        < config_dir_mode_index
        < config_file_mode_index
        < runtime_user_index
        < runtime_read_check_index
    )
    assert "/var/lib/studio/backups" in dockerfile
    assert "studio_backups:/var/lib/studio/backups" in compose
    assert "studio db-backup --reason pre_deploy" in deploy
    assert "ps --all --quiet app" in deploy
    assert "existing_app_was_running" in deploy
    assert "docker inspect --format '{{.State.Running}}'" in deploy
    assert 'docker exec -i "$existing_app_id"' in deploy
    assert 'docker start "$existing_app_id"' in deploy
    assert 'docker stop --time 30 "$existing_app_id"' in deploy
    assert "studio init-db" in deploy
    backup_index = deploy.index("studio db-backup --reason pre_deploy")
    image_build_index = deploy.index(
        'docker compose --env-file .env.production build "${build_args[@]}"'
    )
    assert backup_index < image_build_index < deploy.index("studio init-db")
    assert "assert_project_has_no_symlinks" in deploy
    assert "deployment tree contains a symbolic link" in deploy
    assert "acquire_operation_lock" in deploy
    assert "/run/lock/studio-backup/operation.lock" in deploy
    assert deploy.index("acquire_operation_lock\n") < deploy.index(
        "studio db-backup --reason pre_deploy"
    )
