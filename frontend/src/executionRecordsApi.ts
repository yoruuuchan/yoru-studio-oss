// Typed wrappers over the execution-record endpoints (PRD 8.3 / 6.3 / 6.4).
// The single source of truth for these shapes is
// src/studio/web/execution_record_routes.py + src/studio/execution_records.py;
// same pattern as projectsApi.ts — shapes here, fetch/CSRF plumbing in api.ts.

import { apiGet, apiPatch, apiPost } from './api';
import type { LinkedEvent } from './platformVersionsApi';

// DDL CHECK locks the four outcomes. record_type stays free TEXT on purpose
// (PRD 8.3) — the suggested values are a frontend concern only.
export type ExecutionResult = 'completed' | 'partial' | 'failed' | 'cancelled';

// Exactly one of mother/sub per record (XOR enforced server-side), and the
// owner comes from the URL path, never the body.
export interface ExecutionRecordOwner {
  kind: 'mother' | 'sub';
  id: number;
}

// execution_records._linked_events serializes the same event summary columns
// as the platform-version unit, so the two share one type.
export type { LinkedEvent };

// One serialized execution_records row (_record_fields + linked_events).
// There is no list-vs-detail split: the list endpoint returns full details.
export interface ExecutionRecord {
  id: number;
  mother_project_id: number | null;
  sub_project_id: number | null;
  record_type: string;
  title: string | null;
  planned_note: string | null;
  actual_at: string | null;
  actual_note: string | null;
  location: string | null;
  weather: string | null;
  network: string | null;
  equipment: string | null;
  tools: string | null;
  people: string | null;
  props: string | null;
  preparation: string | null;
  result: ExecutionResult | null;
  problems_next: string | null;
  revision: number;
  created_at: string;
  updated_at: string;
  linked_events: LinkedEvent[];
}

export interface ExecutionRecordListResponse {
  items: ExecutionRecord[];
}

export interface ExecutionRecordCreatePayload {
  record_type: string;
  title?: string;
  planned_note?: string;
}

// Empty string clears a text field (or actual_at / result) back to NULL, same
// convention as the project and platform-version PATCHes. record_type must
// stay non-empty. actual_at is UTC "YYYY-MM-DDTHH:MM:SSZ".
export interface ExecutionRecordPatchPayload {
  revision: number;
  record_type?: string;
  title?: string;
  planned_note?: string;
  actual_at?: string;
  actual_note?: string;
  location?: string;
  weather?: string;
  network?: string;
  equipment?: string;
  tools?: string;
  people?: string;
  props?: string;
  preparation?: string;
  result?: string;
  problems_next?: string;
}

export interface LinkedEventsResponse {
  linked_events: LinkedEvent[];
}

/* ---------------- calls ---------------- */

function ownerPath(owner: ExecutionRecordOwner): string {
  return owner.kind === 'mother'
    ? `/api/projects/${owner.id}/execution-records`
    : `/api/sub-projects/${owner.id}/execution-records`;
}

export function listExecutionRecords(
  owner: ExecutionRecordOwner,
): Promise<ExecutionRecordListResponse> {
  return apiGet<ExecutionRecordListResponse>(ownerPath(owner));
}

export function createExecutionRecord(
  owner: ExecutionRecordOwner,
  payload: ExecutionRecordCreatePayload,
): Promise<ExecutionRecord> {
  return apiPost<ExecutionRecord>(ownerPath(owner), payload);
}

export function getExecutionRecord(id: number): Promise<ExecutionRecord> {
  return apiGet<ExecutionRecord>(`/api/execution-records/${id}`);
}

export function patchExecutionRecord(
  id: number,
  payload: ExecutionRecordPatchPayload,
): Promise<ExecutionRecord> {
  return apiPatch<ExecutionRecord>(`/api/execution-records/${id}`, payload);
}

// Hard DELETE — execution_records has no deleted_at column, so there is no
// recycle view to restore from.
export function deleteExecutionRecord(
  id: number,
  revision: number,
): Promise<{ ok: boolean }> {
  return apiPost<{ ok: boolean }>(`/api/execution-records/${id}/delete`, {
    revision,
  });
}

// Idempotent both ways: linking twice answers 200 instead of 201, unlinking a
// missing association is a no-op. Neither bumps the record's revision.
export function linkRecordEvent(
  id: number,
  eventId: number,
): Promise<LinkedEventsResponse> {
  return apiPost<LinkedEventsResponse>(
    `/api/execution-records/${id}/link-event`,
    { event_id: eventId },
  );
}

export function unlinkRecordEvent(
  id: number,
  eventId: number,
): Promise<LinkedEventsResponse> {
  return apiPost<LinkedEventsResponse>(
    `/api/execution-records/${id}/unlink-event`,
    { event_id: eventId },
  );
}
