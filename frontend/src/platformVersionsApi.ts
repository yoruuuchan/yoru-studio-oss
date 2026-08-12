// Typed wrappers over the platform-version endpoints. The single source of
// truth for these shapes is src/studio/web/platform_version_routes.py +
// src/studio/platform_versions.py; same pattern as projectsApi.ts — shapes
// here, fetch/CSRF plumbing in api.ts.

import { apiGet, apiPatch, apiPost } from './api';
import type { PublishIntent, ReviewStatus, SubType } from './projectsApi';
import type { EventStatus, EventType, FuzzyType, TimeMode } from './scheduleApi';

// DDL CHECK locks the four states; platform itself stays free text.
export type PvStatus = 'draft' | 'scheduled' | 'published' | 'cancelled';

// Derived, never stored (platform_versions._derive_progress).
export type PublishProgress =
  | 'none'
  | 'unpublished'
  | 'scheduled'
  | 'partial_published'
  | 'all_published';

// Summary shape inside get_sub_project's platform_versions[] (_pv_summary).
export interface PlatformVersionSummary {
  id: number;
  platform: string;
  status: PvStatus;
  title: string | null;
  publish_at: string | null;
  link: string | null;
  revision: number;
  updated_at: string;
}

// A linked schedule event as serialized by _linked_events — a time summary,
// not a full ScheduleEvent (no is_overdue / is_hard / revision).
export interface LinkedEvent {
  id: number;
  title: string;
  event_type: EventType;
  status: EventStatus;
  time_mode: TimeMode;
  starts_at: string | null;
  local_date: string | null;
  timezone: string;
  fuzzy_type: FuzzyType | null;
  fuzzy_anchor: string | null;
}

export interface PlatformVersionDetail {
  id: number;
  sub_project_id: number;
  platform: string;
  status: PvStatus;
  title: string | null;
  description: string | null;
  tags: string | null;
  publish_at: string | null;
  link: string | null;
  publish_note: string | null;
  diff_note: string | null;
  metrics_note: string | null;
  cover_attachment_id: number | null;
  revision: number;
  created_at: string;
  updated_at: string;
  sub: {
    id: number;
    name: string;
    sub_type: SubType;
    publish_intent: PublishIntent;
    review_status: ReviewStatus;
    mother_id: number;
    mother_name: string;
  };
  linked_events: LinkedEvent[];
  // Present on status-change responses only — drives the non-mandatory
  // post-publish review nudge (PRD 8.4).
  sub_review_status?: ReviewStatus;
}

export interface PlatformVersionCreatePayload {
  platform: string;
  title?: string;
  description?: string;
  tags?: string;
  publish_at?: string;
  diff_note?: string;
}

export function createPlatformVersion(
  subId: number,
  payload: PlatformVersionCreatePayload,
): Promise<PlatformVersionDetail> {
  return apiPost<PlatformVersionDetail>(
    `/api/sub-projects/${subId}/platform-versions`,
    payload,
  );
}

export function getPlatformVersion(pvId: number): Promise<PlatformVersionDetail> {
  return apiGet<PlatformVersionDetail>(`/api/platform-versions/${pvId}`);
}

// Empty string clears a text field (or publish_at) back to NULL, same
// convention as the project PATCHes. platform must stay non-empty.
// cover_attachment_id: explicit null clears the cover; a number must be a
// live uploaded attachment on the pv's own sub-project (validated server-side).
export interface PlatformVersionPatchPayload {
  revision: number;
  platform?: string;
  title?: string;
  description?: string;
  tags?: string;
  publish_at?: string;
  link?: string;
  publish_note?: string;
  diff_note?: string;
  metrics_note?: string;
  cover_attachment_id?: number | null;
}

export function patchPlatformVersion(
  pvId: number,
  payload: PlatformVersionPatchPayload,
): Promise<PlatformVersionDetail> {
  return apiPatch<PlatformVersionDetail>(`/api/platform-versions/${pvId}`, payload);
}

// PRD 7.4 rules live server-side: published requires link OR publish_note
// (stored values count), scheduled requires publish_at (stored counts).
export function changePlatformVersionStatus(
  pvId: number,
  payload: {
    revision: number;
    status: PvStatus;
    link?: string;
    publish_note?: string;
    publish_at?: string;
  },
): Promise<PlatformVersionDetail> {
  return apiPost<PlatformVersionDetail>(
    `/api/platform-versions/${pvId}/status`,
    payload,
  );
}

/* ---------------- shared publish events (PRD 2.4 / 5.2) ---------------- */

export interface LinkedEventsResponse {
  linked_events: LinkedEvent[];
}

export function linkPvEvent(
  pvId: number,
  eventId: number,
): Promise<LinkedEventsResponse> {
  return apiPost<LinkedEventsResponse>(`/api/platform-versions/${pvId}/link-event`, {
    event_id: eventId,
  });
}

export function unlinkPvEvent(
  pvId: number,
  eventId: number,
): Promise<LinkedEventsResponse> {
  return apiPost<LinkedEventsResponse>(
    `/api/platform-versions/${pvId}/unlink-event`,
    { event_id: eventId },
  );
}
