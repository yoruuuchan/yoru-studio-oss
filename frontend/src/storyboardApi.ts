// Typed wrappers over the storyboard-shot endpoints (PRD 7.2 / 6.4). The
// single source of truth for these shapes is src/studio/web/storyboard_routes.py
// + src/studio/storyboard.py; same pattern as executionRecordsApi.ts — shapes
// here, fetch/CSRF plumbing in api.ts.

import { apiGet, apiPatch, apiPost } from './api';

// The DDL CHECK locks the five field marks (PRD 7.2). shot_status is NOT NULL
// and defaults to 'pending', so there is no "unset" value to model.
export type ShotStatus = 'pending' | 'done' | 'retake' | 'failed' | 'cancelled';

// One serialized storyboard_shots row (_shot_fields). There is no
// list-vs-detail split: the list endpoint already returns whole rows.
export interface Shot {
  id: number;
  sub_project_id: number;
  sort_order: number;
  description: string;
  shot_size: string | null;
  camera_position: string | null;
  movement: string | null;
  equipment: string | null;
  location: string | null;
  props: string | null;
  sound: string | null;
  field_note: string | null;
  shot_status: ShotStatus;
  // Read-only, computed per row by _SHOT_SELECT: how many live reference
  // images this shot has, and which one the 故事板 card view draws. They ride
  // on the list response so the card grid needs no per-card attachment fetch.
  // Never send them back in a PATCH — ShotPatchPayload has no room for them.
  image_count: number;
  cover_attachment_id: number | null;
  revision: number;
  created_at: string;
  updated_at: string;
}

export interface ShotListResponse {
  items: Shot[];
}

// Creating asks for the one required field and nothing else; the rest is
// filled in later, in the editor. sort_order is server-assigned — a
// client-supplied one is ignored — so it is deliberately absent here.
export interface ShotCreatePayload {
  description: string;
}

// Full-form PATCH: the editor sends every field on every save, and '' clears a
// nullable one back to NULL (the house convention). Everything but revision is
// optional in the type because the backend reads it with exclude_unset, but the
// editor always fills all of them. description is NOT NULL and must stay
// non-empty — '' answers 400, so the editor disables submit rather than send it.
export interface ShotPatchPayload {
  revision: number;
  description?: string;
  shot_size?: string;
  camera_position?: string;
  movement?: string;
  equipment?: string;
  location?: string;
  props?: string;
  sound?: string;
  field_note?: string;
  shot_status?: ShotStatus;
}

/* ---------------- calls ---------------- */

export function listShots(subId: number): Promise<ShotListResponse> {
  return apiGet<ShotListResponse>(`/api/sub-projects/${subId}/shots`);
}

export function createShot(
  subId: number,
  payload: ShotCreatePayload,
): Promise<Shot> {
  return apiPost<Shot>(`/api/sub-projects/${subId}/shots`, payload);
}

// expected_ordered_ids is the exact order rendered before the gesture. The
// server compares it transactionally before applying ordered_ids, so two
// devices reordering the same id set cannot silently overwrite each other.
export function reorderShots(
  subId: number,
  orderedIds: number[],
  expectedOrderedIds: number[],
): Promise<{ ok: boolean }> {
  return apiPost<{ ok: boolean }>(`/api/sub-projects/${subId}/shots/reorder`, {
    ordered_ids: orderedIds,
    expected_ordered_ids: expectedOrderedIds,
  });
}

export function getShot(id: number): Promise<Shot> {
  return apiGet<Shot>(`/api/shots/${id}`);
}

export function patchShot(
  id: number,
  payload: ShotPatchPayload,
): Promise<Shot> {
  return apiPatch<Shot>(`/api/shots/${id}`, payload);
}

// The copy lands at the end of the same storyboard, at status 'pending' and
// with no field note — the backend decides that, the caller sends no body.
export function copyShot(id: number): Promise<Shot> {
  return apiPost<Shot>(`/api/shots/${id}/copy`);
}

// Hard DELETE — storyboard_shots has no deleted_at column, so there is no
// recycle view to restore from.
export function deleteShot(
  id: number,
  revision: number,
): Promise<{ ok: boolean }> {
  return apiPost<{ ok: boolean }>(`/api/shots/${id}/delete`, { revision });
}

// Same-origin URL for the XLSX export (spec v0.8 §3). Relative on purpose —
// the session cookie rides along on an <a href> without any fetch plumbing,
// and the backend's Content-Disposition names the file. Never fetch this into
// a Blob: exportApi.ts:53 spells out why for the ZIP archive; the same rule
// applies here.
export function storyboardExportUrl(subId: number): string {
  return `/api/sub-projects/${subId}/storyboard/export.xlsx`;
}
