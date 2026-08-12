#!/usr/bin/env bash
# Install/refresh the restic backup automation on the app host.
# Run as root from wherever this scripts/ directory is:
#
#   sudo bash /opt/yoru-studio/scripts/install-backup-automation-linux.sh
#
# Idempotent: re-run it after editing any of the scripts or units.
#
# Why the executables are copied to /opt/studio-backup instead of being run
# straight out of /opt/yoru-studio/scripts: the guarded deploy process must be
# able to replace release files as its unprivileged owner. A root timer must
# never execute that deploy-user-controlled input. The installed copy is
# root-owned and 0700, next to the existing /etc/studio-backup.
set -euo pipefail

[[ "$(id -u)" -eq 0 ]] || {
  echo "must run as root" >&2
  exit 2
}

src="$(cd "$(dirname "$(readlink -f "$0")")" && pwd)"

docker_socket=/var/run/docker.sock
[[ -S "$docker_socket" ]] || {
  echo "Docker socket is missing: $docker_socket" >&2
  exit 2
}
lock_group="$(stat -c '%G' "$docker_socket")"
[[ "$lock_group" =~ ^[A-Za-z_][A-Za-z0-9_.-]*$ ]] || {
  echo "Docker socket has an unusable group name: $lock_group" >&2
  exit 2
}
getent group "$lock_group" >/dev/null || {
  echo "Docker socket group does not exist: $lock_group" >&2
  exit 2
}

# Deploy runs as the unprivileged Docker operator while timer jobs run as
# root. A root-owned 0750 directory plus a 0660 file owned by the Docker group
# lets both sides flock the same inode without letting the deploy user replace
# it. tmpfiles recreates the runtime path safely after every reboot.
lock_dir=/run/lock/studio-backup
lock_file=$lock_dir/operation.lock
[[ ! -e "$lock_dir" || ( -d "$lock_dir" && ! -L "$lock_dir" ) ]] || {
  echo "Unsafe Studio operation lock directory: $lock_dir" >&2
  exit 2
}
install -d -m 0750 -o root -g "$lock_group" "$lock_dir"
[[ ! -e "$lock_file" || ( -f "$lock_file" && ! -L "$lock_file" ) ]] || {
  echo "Unsafe Studio operation lock file: $lock_file" >&2
  exit 2
}
if [[ ! -e "$lock_file" ]]; then
  install -m 0660 -o root -g "$lock_group" /dev/null "$lock_file"
else
  chown root:"$lock_group" "$lock_file"
  chmod 0660 "$lock_file"
fi

tmpfiles_config=/etc/tmpfiles.d/studio-backup.conf
tmpfiles_temporary="$(mktemp /etc/tmpfiles.d/.studio-backup.conf.XXXXXX)"
printf 'd /run/lock/studio-backup 0750 root %s -\n' "$lock_group" \
  >"$tmpfiles_temporary"
printf 'f /run/lock/studio-backup/operation.lock 0660 root %s -\n' \
  "$lock_group" >>"$tmpfiles_temporary"
chmod 0644 "$tmpfiles_temporary"
chown root:root "$tmpfiles_temporary"
mv -f "$tmpfiles_temporary" "$tmpfiles_config"
systemd-tmpfiles --create "$tmpfiles_config"

install -d -m 700 -o root -g root /opt/studio-backup
# 755: the app container reads capacity.json out of this directory as a
# non-root user (7.2b-2 status panel); sensitive entries inside keep 700/600.
install -d -m 755 -o root -g root /var/lib/studio-backup

install -m 700 -o root -g root \
  "$src/backup-common-linux.sh" \
  "$src/backup-linux.sh" \
  "$src/backup-retention-linux.sh" \
  "$src/backup-check-linux.sh" \
  "$src/backup-capacity-linux.sh" \
  "$src/restore-linux.sh" \
  "$src/restore-drill-linux.sh" \
  "$src/restore-drill-verify.py" \
  "$src/restore-drill-smoke.py" \
  /opt/studio-backup/

install -m 644 -o root -g root \
  "$src"/systemd/studio-backup-*.service \
  "$src"/systemd/studio-backup-*.timer \
  /etc/systemd/system/

systemctl daemon-reload
systemctl enable --now \
  studio-backup-daily.timer \
  studio-backup-retention.timer \
  studio-backup-check.timer \
  studio-backup-capacity.timer

echo
systemctl list-timers --all 'studio-backup-*'
