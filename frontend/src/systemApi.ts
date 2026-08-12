// Typed wrapper over GET /api/system/backup-status (7.2b-2 read-only panel).
// Source of truth for these shapes: src/studio/web/system_routes.py +
// studio/backups.py — same pattern as exportApi.ts, plumbing in api.ts.

import { apiGet } from './api';

// Latest database_backups row, or "unknown" when the table is empty.
// `reason` is a stable code settingsLabels maps to Chinese; `detail` is the
// English specifics for debugging and is not rendered.
export interface DatabaseBackupStatus {
  status: 'ok' | 'failed' | 'unknown';
  reason: string | null;
  detail: string | null;
  created_at: string | null;
  integrity_check: string | null;
  byte_size: number | null;
  backup_reason: string | null;
}

// The host's capacity.json passed through, or "unknown" with a reason when
// the file is absent/unreadable/unrecognized — which is the norm in local
// dev, where the host backup jobs do not exist.
export interface RepositoryCapacityStatus {
  status: 'ok' | 'unknown';
  reason: string | null;
  detail: string | null;
  checked_at: string | null;
  used_percent: number | null;
  // Computed by the backup script against its own 60/70/80 thresholds; the
  // panel reddens on 'critical' rather than re-deriving the math.
  level: 'ok' | 'notice' | 'warning' | 'critical' | null;
  thresholds: Record<string, number> | null;
}

export interface BackupStatus {
  database_backup: DatabaseBackupStatus;
  repository_capacity: RepositoryCapacityStatus;
}

export function fetchBackupStatus(): Promise<BackupStatus> {
  return apiGet<BackupStatus>('/api/system/backup-status');
}
