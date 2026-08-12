#!/usr/bin/env python3
"""Create and verify the provenance manifest for the built Studio SPA.

The manifest binds a frontend bundle to one Git commit, the tracked frontend
source files (including package-lock.json), and every emitted file.  It is
created only after a real frontend build.  Reusing an old ``frontend/dist`` is
therefore safe only when this verifier proves that all four layers still
match.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
from importlib.resources import files
from pathlib import Path, PurePosixPath
from typing import Any, Iterable


MANIFEST_NAME = "build-manifest.json"
SCHEMA_VERSION = 1
COMMIT_RE = re.compile(r"^[0-9a-f]{40}$")
REQUIRED_ASSET_SUFFIXES = (".js", ".css")
FORBIDDEN_DIRECTORY_NAMES = {
    "backups",
    "data",
    "logs",
    "node_modules",
    "uploads",
}
FORBIDDEN_ARCHIVE_SUFFIXES = (
    ".7z",
    ".rar",
    ".tar",
    ".tar.gz",
    ".tgz",
    ".zip",
)
FORBIDDEN_RUNTIME_SUFFIXES = (
    ".bak",
    ".log",
    ".pid",
    ".sqlite",
    ".tmp",
)


class ManifestError(RuntimeError):
    pass


def _run_git(repo_root: Path, *args: str) -> bytes:
    try:
        return subprocess.check_output(
            ["git", "-C", str(repo_root), *args], stderr=subprocess.STDOUT
        )
    except (OSError, subprocess.CalledProcessError) as exc:
        output = getattr(exc, "output", b"").decode("utf-8", errors="replace")
        raise ManifestError(f"git {' '.join(args)} failed: {output.strip()}") from exc


def _git_commit(repo_root: Path) -> str:
    commit = _run_git(repo_root, "rev-parse", "HEAD").decode("ascii").strip()
    _require_commit(commit, "repository HEAD")
    return commit


def _require_commit(value: str, label: str) -> None:
    if COMMIT_RE.fullmatch(value) is None:
        raise ManifestError(f"{label} must be an exact lower-case 40-character commit")


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _entry(root: Path, path: Path) -> dict[str, Any]:
    if path.is_symlink():
        raise ManifestError(
            f"symbolic links are forbidden in deployment inputs: {path}"
        )
    if not path.is_file():
        raise ManifestError(f"manifest input is not a regular file: {path}")
    return {
        "path": path.relative_to(root).as_posix(),
        "sha256": _sha256(path),
        "size": path.stat().st_size,
    }


def _tracked_frontend_paths(repo_root: Path) -> list[Path]:
    raw = _run_git(repo_root, "ls-files", "-z", "--", "frontend")
    paths = [
        repo_root / item.decode("utf-8", errors="surrogateescape")
        for item in raw.split(b"\0")
        if item
    ]
    if not paths:
        raise ManifestError("git returned no tracked frontend source files")
    missing = [str(path) for path in paths if not path.is_file()]
    if missing:
        raise ManifestError("tracked frontend files are missing: " + ", ".join(missing))
    return sorted(paths, key=lambda path: path.relative_to(repo_root).as_posix())


def _frontend_filesystem_names(repo_root: Path) -> set[str]:
    actual: set[str] = set()
    frontend_root = repo_root / "frontend"
    for path in frontend_root.rglob("*"):
        if path.is_dir() and not path.is_symlink():
            continue
        relative = path.relative_to(repo_root)
        if "node_modules" in relative.parts or relative.parts[:2] == (
            "frontend",
            "dist",
        ):
            continue
        actual.add(relative.as_posix())
    return actual


def _source_entries(repo_root: Path) -> list[dict[str, Any]]:
    paths = _tracked_frontend_paths(repo_root)
    tracked_names = {path.relative_to(repo_root).as_posix() for path in paths}
    actual_names = _frontend_filesystem_names(repo_root)
    if actual_names != tracked_names:
        missing = sorted(tracked_names - actual_names)
        unexpected = sorted(actual_names - tracked_names)
        raise ManifestError(
            "frontend source file set differs from Git"
            + (f"; missing: {', '.join(missing)}" if missing else "")
            + (f"; unexpected: {', '.join(unexpected)}" if unexpected else "")
        )
    changed = _run_git(repo_root, "diff", "--name-only", "HEAD", "--", "frontend")
    if changed.strip():
        names = changed.decode("utf-8", errors="replace").splitlines()
        raise ManifestError(
            "frontend source differs from the expected commit: " + ", ".join(names)
        )
    return [_entry(repo_root, path) for path in paths]


def _verified_source_entries_from_manifest(
    repo_root: Path, manifest: dict[str, Any]
) -> list[dict[str, Any]]:
    recorded = manifest.get("frontend_source")
    if not isinstance(recorded, list) or not recorded:
        raise ManifestError("manifest has no frontend source file list")
    paths: list[Path] = []
    recorded_names: set[str] = set()
    for item in recorded:
        if not isinstance(item, dict) or not isinstance(item.get("path"), str):
            raise ManifestError("manifest frontend source entry is malformed")
        relative = PurePosixPath(item["path"])
        if relative.is_absolute() or ".." in relative.parts:
            raise ManifestError("manifest frontend source path escapes the repository")
        if not relative.parts or relative.parts[0] != "frontend":
            raise ManifestError("manifest source path is outside frontend/")
        name = relative.as_posix()
        if name in recorded_names:
            raise ManifestError(f"duplicate manifest source path: {name}")
        recorded_names.add(name)
        paths.append(repo_root.joinpath(*relative.parts))

    actual_names = _frontend_filesystem_names(repo_root)
    if actual_names != recorded_names:
        missing = sorted(recorded_names - actual_names)
        unexpected = sorted(actual_names - recorded_names)
        raise ManifestError(
            "frontend source file set mismatch"
            + (f"; missing: {', '.join(missing)}" if missing else "")
            + (f"; unexpected: {', '.join(unexpected)}" if unexpected else "")
        )
    return [_entry(repo_root, path) for path in paths]


def _tree_digest(entries: Iterable[dict[str, Any]]) -> str:
    digest = hashlib.sha256()
    for item in entries:
        encoded_path = item["path"].encode("utf-8")
        digest.update(len(encoded_path).to_bytes(8, "big"))
        digest.update(encoded_path)
        digest.update(bytes.fromhex(item["sha256"]))
        digest.update(int(item["size"]).to_bytes(8, "big"))
    return digest.hexdigest()


def _bundle_paths(dist: Path) -> list[Path]:
    if not (dist / "index.html").is_file():
        raise ManifestError(f"frontend bundle has no index.html: {dist}")
    paths = sorted(
        (
            path
            for path in dist.rglob("*")
            if path.name != MANIFEST_NAME and (path.is_file() or path.is_symlink())
        ),
        key=lambda path: path.relative_to(dist).as_posix(),
    )
    rejected = [
        f"{relative} ({reason})"
        for path in paths
        if (relative := path.relative_to(dist).as_posix())
        if (reason := _forbidden_reason(relative)) is not None
    ]
    if rejected:
        raise ManifestError(
            "frontend bundle contains forbidden deployment outputs: "
            + ", ".join(rejected)
        )
    for suffix in REQUIRED_ASSET_SUFFIXES:
        if not any(
            path.relative_to(dist).as_posix().startswith("assets/")
            and path.suffix == suffix
            for path in paths
        ):
            raise ManifestError(f"frontend bundle has no assets/*{suffix}")
    return paths


def _bundle_entries(dist: Path) -> list[dict[str, Any]]:
    return [_entry(dist, path) for path in _bundle_paths(dist)]


def _forbidden_reason(relative: str) -> str | None:
    path = PurePosixPath(relative)
    lowered_parts = [part.casefold() for part in path.parts]
    name = path.name.casefold()
    if any(part in FORBIDDEN_DIRECTORY_NAMES for part in lowered_parts[:-1]):
        return "runtime directory"
    if name.startswith(".env"):
        return "secret environment file"
    if ".sqlite" in name or ".db3" in name or name.endswith(
        (".db", ".db3", ".db-journal", ".db-wal", ".db-shm")
    ):
        return "SQLite runtime file"
    if name.endswith(FORBIDDEN_ARCHIVE_SUFFIXES):
        return "archive output"
    if name.endswith(FORBIDDEN_RUNTIME_SUFFIXES):
        return "runtime output"
    return None


def guard_repository(repo_root: Path) -> dict[str, Any]:
    """Reject tracked deploy inputs that must never travel to a server."""

    raw = _run_git(repo_root, "ls-files", "-z")
    tracked = [
        item.decode("utf-8", errors="surrogateescape")
        for item in raw.split(b"\0")
        if item
    ]
    rejected = [
        f"{path} ({reason})"
        for path in tracked
        if (reason := _forbidden_reason(path)) is not None
    ]
    symlink_rows = _run_git(repo_root, "ls-files", "-s", "-z").split(b"\0")
    for row in symlink_rows:
        if not row:
            continue
        metadata, _, encoded_path = row.partition(b"\t")
        if metadata.startswith(b"120000 "):
            rejected.append(
                encoded_path.decode("utf-8", errors="replace") + " (symbolic link)"
            )
    if rejected:
        raise ManifestError(
            "tracked deployment inputs contain forbidden paths: " + ", ".join(rejected)
        )

    # Docker explicitly admits these source trees. Ignored files inside them
    # would bypass the Git dirty check, so inspect the real filesystem too.
    admitted_roots = (repo_root / "src", repo_root / "config")
    tracked_set = set(tracked)
    unexpected: list[str] = []
    for root in admitted_roots:
        if not root.exists():
            continue
        for path in root.rglob("*"):
            if path.is_dir() and not path.is_symlink():
                continue
            relative = path.relative_to(repo_root).as_posix()
            if relative.startswith("src/studio/web/static/app/"):
                continue
            if "__pycache__" in path.parts or path.suffix in {".pyc", ".pyo"}:
                continue
            reason = _forbidden_reason(relative)
            if path.is_symlink():
                unexpected.append(f"{relative} (symbolic link)")
            elif reason is not None:
                unexpected.append(f"{relative} ({reason})")
            elif relative not in tracked_set:
                unexpected.append(f"{relative} (untracked Docker input)")
    if unexpected:
        raise ManifestError(
            "filesystem deployment inputs failed the hard gate: "
            + ", ".join(unexpected)
        )
    return {"status": "ok", "tracked_files": len(tracked)}


def create_manifest(
    repo_root: Path, dist: Path, expected_commit: str
) -> dict[str, Any]:
    _require_commit(expected_commit, "expected commit")
    actual_commit = _git_commit(repo_root)
    if actual_commit != expected_commit:
        raise ManifestError(
            f"expected commit {expected_commit} does not match HEAD {actual_commit}"
        )
    source = _source_entries(repo_root)
    bundle = _bundle_entries(dist)
    package_lock = repo_root / "frontend" / "package-lock.json"
    manifest = {
        "schema": SCHEMA_VERSION,
        "commit": expected_commit,
        "frontend_source_sha256": _tree_digest(source),
        "frontend_source": source,
        "package_lock": _entry(repo_root, package_lock),
        "bundle_sha256": _tree_digest(bundle),
        "bundle": bundle,
    }
    output = dist / MANIFEST_NAME
    output.write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    return manifest


def _load_manifest(dist: Path) -> dict[str, Any]:
    path = dist / MANIFEST_NAME
    if not path.is_file():
        raise ManifestError(
            f"frontend bundle manifest is missing: {path}; rebuild the frontend"
        )
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ManifestError(f"frontend bundle manifest is unreadable: {path}") from exc
    if not isinstance(value, dict):
        raise ManifestError("frontend bundle manifest root must be an object")
    return value


def _expect_equal(actual: Any, expected: Any, label: str) -> None:
    if actual != expected:
        raise ManifestError(f"{label} mismatch")


def verify_bundle(dist: Path, expected_commit: str) -> dict[str, Any]:
    _require_commit(expected_commit, "expected commit")
    manifest = _load_manifest(dist)
    _expect_equal(manifest.get("schema"), SCHEMA_VERSION, "manifest schema")
    _expect_equal(manifest.get("commit"), expected_commit, "manifest commit")
    bundle = _bundle_entries(dist)
    _expect_equal(manifest.get("bundle"), bundle, "bundle file hashes")
    _expect_equal(manifest.get("bundle_sha256"), _tree_digest(bundle), "bundle digest")
    return {
        "status": "ok",
        "commit": expected_commit,
        "bundle_files": len(bundle),
        "bundle_sha256": manifest["bundle_sha256"],
    }


def verify_repository_bundle(
    repo_root: Path, dist: Path, expected_commit: str
) -> dict[str, Any]:
    result = verify_bundle(dist, expected_commit)
    manifest = _load_manifest(dist)
    # Verification also runs on the server, where .git is deliberately never
    # synchronized. The manifest's path list is therefore the allow-list; the
    # verifier checks both its hashes and that no extra frontend input appeared.
    source = _verified_source_entries_from_manifest(repo_root, manifest)
    _expect_equal(manifest.get("frontend_source"), source, "frontend source hashes")
    _expect_equal(
        manifest.get("frontend_source_sha256"),
        _tree_digest(source),
        "frontend source digest",
    )
    package_lock = _entry(repo_root, repo_root / "frontend" / "package-lock.json")
    _expect_equal(manifest.get("package_lock"), package_lock, "package-lock hash")
    result["frontend_source_sha256"] = manifest["frontend_source_sha256"]
    result["package_lock_sha256"] = package_lock["sha256"]
    return result


def verify_installed(expected_commit: str) -> dict[str, Any]:
    image_commit = os.environ.get("STUDIO_PRODUCTION_COMMIT", "")
    _expect_equal(image_commit, expected_commit, "installed backend commit")
    dist = Path(str(files("studio") / "web" / "static" / "app"))
    result = verify_bundle(dist, expected_commit)
    result["installed_bundle"] = str(dist)
    return result


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser()
    subparsers = parser.add_subparsers(dest="command", required=True)

    guard = subparsers.add_parser("guard-repository")
    guard.add_argument("--repo-root", type=Path, required=True)

    create = subparsers.add_parser("create")
    create.add_argument("--repo-root", type=Path, required=True)
    create.add_argument("--dist", type=Path, required=True)
    create.add_argument("--expected-commit", required=True)

    verify = subparsers.add_parser("verify")
    verify.add_argument("--repo-root", type=Path, required=True)
    verify.add_argument("--dist", type=Path, required=True)
    verify.add_argument("--expected-commit", required=True)

    bundle = subparsers.add_parser("verify-bundle")
    bundle.add_argument("--dist", type=Path, required=True)
    bundle.add_argument("--expected-commit", required=True)

    installed = subparsers.add_parser("verify-installed")
    installed.add_argument("--expected-commit", required=True)
    return parser


def main() -> int:
    args = _parser().parse_args()
    try:
        if args.command == "guard-repository":
            result = guard_repository(args.repo_root.resolve())
        elif args.command == "create":
            manifest = create_manifest(
                args.repo_root.resolve(), args.dist.resolve(), args.expected_commit
            )
            result = {
                "status": "created",
                "commit": manifest["commit"],
                "frontend_source_sha256": manifest["frontend_source_sha256"],
                "package_lock_sha256": manifest["package_lock"]["sha256"],
                "bundle_files": len(manifest["bundle"]),
                "bundle_sha256": manifest["bundle_sha256"],
            }
        elif args.command == "verify":
            result = verify_repository_bundle(
                args.repo_root.resolve(), args.dist.resolve(), args.expected_commit
            )
        elif args.command == "verify-bundle":
            result = verify_bundle(args.dist.resolve(), args.expected_commit)
        else:
            result = verify_installed(args.expected_commit)
    except ManifestError as exc:
        print(f"BLOCKED: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
