// Typed wrappers over the review-record endpoints (PRD 8.4 / 6.4). The single
// source of truth for these shapes is src/studio/web/review_record_routes.py +
// src/studio/review_records.py; same pattern as executionRecordsApi.ts —
// shapes here, fetch/CSRF plumbing in api.ts.

import { apiGet, apiPatch, apiPost } from './api';

// DDL CHECK locks the two kinds; 'light' is the column default. review_kind
// gates rendering, never storage — a light record still keeps whatever sits
// in the six full-only columns.
export type ReviewKind = 'light' | 'full';

// PRD 8.4 轻复盘: the five questions she answers every time.
export type ReviewLightField =
  | 'satisfaction'
  | 'intent_realized'
  | 'biggest_problem'
  | 'next_adjustment'
  | 'reusable_assets_note';

// PRD 8.4 完整复盘: the six extras layered on top of the light five.
export type ReviewFullField =
  | 'production_time_note'
  | 'publish_data_note'
  | 'platform_diff_note'
  | 'packaging_note'
  | 'workflow_issues'
  | 'derived_content_note';

export type ReviewTextField = ReviewLightField | ReviewFullField;

// One serialized review_records row (_review_fields). UNIQUE(sub_project_id)
// means a sub-project has at most one, so there is no list endpoint.
export interface Review {
  id: number;
  sub_project_id: number;
  review_kind: ReviewKind;
  satisfaction: string | null;
  intent_realized: string | null;
  biggest_problem: string | null;
  next_adjustment: string | null;
  reusable_assets_note: string | null;
  production_time_note: string | null;
  publish_data_note: string | null;
  platform_diff_note: string | null;
  packaging_note: string | null;
  workflow_issues: string | null;
  derived_content_note: string | null;
  revision: number;
  created_at: string;
  updated_at: string;
}

// Only the GET is wrapped, deliberately: it is the one call that has to tell
// "this sub-project has no review yet" (200 + null) from "this sub-project
// does not exist" (404). The other three always have a record to return.
export interface ReviewResponse {
  review: Review | null;
}

// Empty string clears a text field back to NULL, same convention as the
// project and execution-record PATCHes. review_kind is NOT NULL, so it never
// carries a clearing value.
export interface ReviewPatchPayload
  extends Partial<Record<ReviewTextField, string>> {
  revision: number;
  review_kind?: ReviewKind;
}

/* ---------------- calls ---------------- */

export function getSubReview(subId: number): Promise<ReviewResponse> {
  return apiGet<ReviewResponse>(`/api/sub-projects/${subId}/review`);
}

// The backend accepts an all-empty body and creates an all-NULL light record,
// so 「写复盘」 needs no form. The `{}` is not decorative: FastAPI still wants
// the JSON object itself, and an absent body would be a 422.
export function createSubReview(subId: number): Promise<Review> {
  return apiPost<Review>(`/api/sub-projects/${subId}/review`, {});
}

export function patchReview(
  id: number,
  payload: ReviewPatchPayload,
): Promise<Review> {
  return apiPatch<Review>(`/api/review-records/${id}`, payload);
}

// Hard DELETE — review_records has no deleted_at column, so there is no
// recycle view to restore from.
export function deleteReview(
  id: number,
  revision: number,
): Promise<{ ok: boolean }> {
  return apiPost<{ ok: boolean }>(`/api/review-records/${id}/delete`, {
    revision,
  });
}
