# Deployment guide

A single-host Docker Compose deployment for a self-hosted, single-user instance. The reference stack fits in a 2 GiB VM.

The instructions below use `<your-server>` as the SSH alias of your box, `<your-project-dir>` (e.g. `/opt/yoru-studio`) as the on-server project root, and `studio.example.com` as the public hostname. Substitute your own values throughout.

## Architecture

```
browser  →  your reverse proxy / tunnel  (studio.example.com)
         →  app container            http://app:8000 (FastAPI + SPA static bundle)
scheduler container                   ticks every 60s (daily backup / reminders /
                                       inbox & security-log retention / thumbnail
                                       generation / attachment recycle purge)
```

Memory limits used in the reference `docker-compose.yml`: app 512 M / scheduler 256 M / reverse-proxy sidecar 128 M. Container logs are capped globally via `/etc/docker/daemon.json` (rotate 10m × 3).

**Reverse proxy / TLS is your call.** The reference compose file uses Cloudflare Tunnel because that's what the author runs, but the app does not care. Reasonable alternatives:

- **Cloudflare Tunnel** — the reference `cloudflared` service, provisioned by `scripts/provision-cloudflare-tunnel.py` (needs your `CLOUDFLARE_API_TOKEN`).
- **Caddy / Nginx** as a host-level reverse proxy — remove the `cloudflared` service from compose, forward `127.0.0.1:${STUDIO_HOST_PORT}` from your proxy, and set `STUDIO_TRUSTED_PROXY_IPS` to your proxy's IP.
- **Tailscale Funnel** for a private-first setup.
- **SSH `-L 8000` port forward** if you only want it on your own laptop.

## First-time deploy

1. **Provision the tunnel (optional — skip if you use another reverse proxy).**

   The bundled `scripts/provision-cloudflare-tunnel.py` creates or updates a Cloudflare Tunnel and writes its connector token. It needs `CLOUDFLARE_API_TOKEN` in your local shell and your Cloudflare account/zone IDs:

   ```bash
   python3 scripts/provision-cloudflare-tunnel.py \
     --account-id <your-cloudflare-account-id> \
     --zone-id <your-cloudflare-zone-id> \
     --tunnel-name yoru-studio \
     --hostname studio.example.com \
     --origin http://app:8000 \
     --token-output /tmp/studio-tunnel-token
   ```

   The script is idempotent: an existing tunnel is reused, ingress config and DNS are updated. The token is never printed to the terminal.

2. **Prepare `.env.production` on the server**. Copy `deploy/env.production.example` to `<your-project-dir>/.env.production` (mode `600`), then fill:

   - `STUDIO_SESSION_SECRET` — ≥32 random characters. Unique to this installation.
   - `STUDIO_AUTH_PASSWORD_HASH` — generate locally with `uv run studio hash-password` (or in a throwaway container: `docker run --rm -it <image> studio hash-password`).
   - `TUNNEL_TOKEN` — the output from step 1 if you use Cloudflare Tunnel; omit / unset otherwise.
   - `STUDIO_ALLOWED_HOSTS` — the exact public hostname(s) you'll access the app on.
   - `STUDIO_TRUSTED_PROXY_IPS` — the IP your reverse proxy uses when talking to the app.
   - `STUDIO_RADAR_TOKEN_HASH` and/or `STUDIO_MCP_TOKEN_HASH` — only if you enable those channels; see the README for how to generate them.

3. **Build the frontend locally.** The server never builds the frontend (this is a hard invariant — deploy scripts refuse to run without a valid manifest).

   ```powershell
   # Windows PowerShell:
   powershell -ExecutionPolicy Bypass -File scripts/build-frontend.ps1
   ```

   Or, on any UNIX-y host with Node 20+:

   ```bash
   cd frontend && npm ci && npm run build
   ```

   The wrapper enforces a clean working tree, runs `npm ci` against `package-lock.json` for a reproducible install, executes the real Vite build, and writes `frontend/dist/build-manifest.json` binding the current 40-character git commit, every version-controlled frontend source file, `package-lock.json`, and the SHA-256 of every built file. Deploy scripts only accept a manifest that this wrapper produced.

4. **Deploy from local.**

   ```bash
   SKIP_FRONTEND_BUILD=1 bash scripts/deploy-from-local.sh <your-server> <your-project-dir>
   ```

   `SKIP_FRONTEND_BUILD=1` is not "reuse whatever is there": the commit, source files, lockfile, and every built asset are hash-checked before anything goes over the wire.

   The deploy script generates a release tree containing only version-controlled files from the current commit, puts the verified frontend `dist` in `src/studio/web/static/app`, rsyncs to a unique per-run staging directory on the server (with sensitive paths excluded), takes the shared operation lock, then syncs the staging tree into the live project tree. The server-side `deploy-linux.sh` then tightens permissions, re-verifies the manifest, takes a pre-deploy database backup, does a frozen-lock image build, **stops old writers before starting new ones** (two versions must never touch the same SQLite file), runs migrations, brings up the app, health-checks it, verifies the running image's commit label and installed frontend manifest, and only then updates `.deployed-commit`.

## Discipline the deployment enforces

- **Server never builds the frontend** — no Node on production hosts; `deploy-linux.sh` refuses to run without a valid frontend bundle.
- **rsync and Docker context both reject** `.env*`, runtime data directories, SQLite files, archives, logs, and temporary output. `.env.production` and the previous `.deployed-commit` stay on the server; local edits cannot overwrite or accidentally delete them at the start of a failed deploy.
- **Remote project tree, compose file, and `.env.production` disallow group/other write.** The project directory must be a canonical absolute path (no path traversal, no symlinks); the script tightens then asserts.
- **Deploy, scheduled backups, and restore drills share `/run/lock/studio-backup/operation.lock`** — a root-owned lock file (mode `0660`, group = Docker socket group) inside a root-owned `0750` directory. The deploy user cannot replace the inode, only take the lock. `install-backup-automation-linux.sh` installs a tmpfiles rule so the lock survives reboots. First time you install the automation on an existing project tree, the local wrapper runs a one-time bootstrap: stops the legacy backup timers, waits for services to drain, installs the new root-owned lock, then only after that syncs the release and refreshes the root-owned scripts and timers from the new tree.
- **Python base image is pinned to an exact patch + Debian release + digest**; app dependencies come only from `uv.lock` with `uv sync --frozen`. Updates are deliberate maintenance changes.
- The `cloudflare/cloudflared` sidecar image is unpinned by default (`latest`). If you use it in production, pin it to a specific digest you've verified for your architecture — do not trust an unverified digest from a web search.
- **Migration failure = app refuses to start**, human intervention required. Never run half-migrated.
- **Old container stops before new container starts** — two versions must never write the same SQLite file.
- `restore-linux.sh` is a **production-database single-item restore** that only runs when writers are stopped. It is not a restore drill and does not restore attachments. Do not use it as a substitute for the drill runner.

## Restic full restore drill

If you use the bundled restic backup scripts, run the drill through the root-owned installed copy (never straight from the deploy-user-writable project tree):

```bash
# The most recent studio-daily snapshot
sudo /opt/studio-backup/restore-drill-linux.sh --latest

# A specific snapshot — accepts any unambiguous ≥8-char hex prefix
sudo /opt/studio-backup/restore-drill-linux.sh --snapshot <snapshot-id>
```

The drill restores the chosen snapshot into a fresh root-only temporary directory under `/var/lib/studio-backup/restore-drills/`. It does **not** stop live containers and does **not** touch the production named volume. It takes the SQLite artifact and the same-snapshot uploads out of the snapshot, copies the database into an isolated runtime, runs the current image's migrations, executes `integrity_check` and `foreign_key_check`, then verifies every non-soft-deleted uploaded attachment (`originals` file, size, SHA-256). Finally it starts `studio serve` as the image's declared non-root user and hits `/health` through the container's own loopback — not by calling the route function directly.

A successful drill returns `0`, cleans up sensitive temporary data by default, and writes a summary to `/var/lib/studio-backup/restore-drill-latest.json`. Failure returns non-zero and preserves the evidence directory (which contains a full database and attachments — treat as sensitive production data until cleaned).

Investigating a passing drill? Add `--keep-evidence` — but again, the retained directory is production-grade sensitive.
