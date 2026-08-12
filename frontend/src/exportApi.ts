// Typed wrappers over the data-export endpoints (PRD 7.3). The single source
// of truth for these shapes is src/studio/web/export_routes.py +
// src/studio/exporting.py; same pattern as storyboardApi.ts — shapes here,
// fetch/CSRF plumbing in api.ts.

import { apiPost } from './api';

// One entry of the manifest's missing_files: an attachment row whose original
// was not on disk when the zip was built. The export still happened — naming
// what is absent beats refusing to export.
export interface MissingFile {
  attachment_id: number;
  storage_name: string;
}

// create_export()'s summary as the route reshapes it. There is deliberately
// no `path`: the route pops the server's absolute path and puts the bare
// `filename` in its place, so nothing here can be turned into a URL. The
// download route resolves 「newest」 on its own.
export interface ExportSummary {
  status: string;
  filename: string;
  // Size of the zip itself, distinct from file_bytes below.
  bytes: number;
  sha256: string;
  created_at: string;
  reason: string;
  // Row counts keyed by SQLite table name, read from the live schema — a
  // table added by a later migration shows up here without a code change.
  // settingsLabels.ts decides which of them are worth saying out loud.
  tables: Record<string, number>;
  // table name → why it was left out. Not rendered: the honest place for
  // that list is the manifest inside the archive.
  excluded_tables: Record<string, string>;
  // Original image files written into the zip, and their total size on disk.
  file_count: number;
  file_bytes: number;
  missing_files: MissingFile[];
  // Older archives deleted to keep only the newest three.
  pruned: string[];
}

// The server builds the entire zip inside this one request and reports
// nothing until it is finished, so this can take multiple seconds on a large
// library. There is no progress endpoint to poll.
export function createExport(): Promise<ExportSummary> {
  return apiPost<ExportSummary>('/api/export');
}

// Relative on purpose: same-origin, so the session cookie rides along for an
// <a href> with no fetch plumbing, and the backend's Content-Disposition
// names the file. Never fetch this into a blob — that would buffer a
// possibly-multi-gigabyte archive in memory for no gain.
export const EXPORT_DOWNLOAD_URL = '/api/export/latest/file';
