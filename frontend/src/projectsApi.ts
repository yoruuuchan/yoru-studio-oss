// Typed wrappers over the project endpoints. The single source of truth for
// these shapes is src/studio/web/project_routes.py + src/studio/projects.py;
// same pattern as inboxApi.ts — shapes here, fetch/CSRF plumbing in api.ts.

import { apiGet, apiPatch, apiPost } from './api';
import type {
  PlatformVersionSummary,
  PublishProgress,
} from './platformVersionsApi';
import type { ScheduleEventDetail } from './scheduleApi';

export type MotherLifecycle = 'unsorted' | 'active' | 'paused' | 'ended' | 'archived';
export type Category = 'personal' | 'creation_spread' | 'business' | 'unclassified';
export type EndReason = 'completed' | 'abandoned' | 'discontinued' | 'other';
export type SubType = 'video' | 'xhs_post' | 'article' | 'asset_delivery' | 'other';
export type SubLifecycle =
  | 'candidate'
  | 'active'
  | 'completed'
  | 'paused'
  | 'abandoned'
  | 'archived';
export type PublishIntent = 'undecided' | 'planned' | 'not_planned';
export type ReviewStatus = 'none' | 'pending' | 'done' | 'skipped';

// The 13 optional free-text fields on a mother project (MOTHER_TEXT_FIELDS
// in projects.py). Empty string in a write payload means "clear to NULL".
export interface MotherTextFields {
  topic: string | null;
  creative_intent: string | null;
  core_view: string | null;
  target_audience: string | null;
  narrative_direction: string | null;
  default_column: string | null;
  source_info: string | null;
  test_environment: string | null;
  conclusions: string | null;
  risks: string | null;
  uncertainties: string | null;
  version_region: string | null;
  next_step: string | null;
}

export type MotherTextField = keyof MotherTextFields;

export interface SubCounts {
  total: number;
  active: number;
  candidate: number;
  completed: number;
}

export interface ProjectListItem {
  id: number;
  name: string;
  category: Category;
  lifecycle: MotherLifecycle;
  end_reason: EndReason | null;
  next_step: string | null;
  created_at: string;
  updated_at: string;
  revision: number;
  sub_counts: SubCounts;
}

export interface ProjectCounts {
  unsorted: number;
  active: number;
  paused: number;
  ended: number;
  archived: number;
  unclassified: number;
}

export interface ProjectListResponse {
  items: ProjectListItem[];
  counts: ProjectCounts;
  concurrency: { active_mothers: number; active_subs: number };
}

export interface SubSummary {
  id: number;
  name: string;
  sub_type: SubType;
  lifecycle: SubLifecycle;
  publish_intent: PublishIntent;
  content_column: string;
  next_step: string | null;
  review_status: ReviewStatus;
  sort_order: number;
  updated_at: string;
  revision: number;
}

export interface ProjectDetail extends MotherTextFields {
  id: number;
  name: string;
  category: Category;
  lifecycle: MotherLifecycle;
  end_reason: EndReason | null;
  end_note: string | null;
  pause_reason: string | null;
  next_check_at: string | null;
  revision: number;
  created_at: string;
  updated_at: string;
  subs: SubSummary[];
  // Present on lifecycle-change responses only (PRD 4.1 soft warning).
  active_subs?: number;
}

export interface ChecklistEntry {
  id: number;
  title: string;
  is_done: boolean;
  done_at: string | null;
  sort_order: number;
  revision: number;
}

export interface SubDetail {
  id: number;
  mother_project_id: number;
  name: string;
  sub_type: SubType;
  lifecycle: SubLifecycle;
  publish_intent: PublishIntent;
  content_column: string;
  goal: string | null;
  completion_criteria: string | null;
  target_reader: string | null;
  content_structure: string | null;
  next_step: string | null;
  review_status: ReviewStatus;
  pause_reason: string | null;
  next_check_at: string | null;
  abandon_reason: string | null;
  sort_order: number;
  revision: number;
  created_at: string;
  updated_at: string;
  checklist: ChecklistEntry[];
  mother: {
    id: number;
    name: string;
    lifecycle: MotherLifecycle;
    category: Category;
    default_column: string | null;
  };
  // Present on lifecycle-change responses only (mother auto-activation).
  mother_lifecycle?: MotherLifecycle;
  // Additive platform-version block (PRD 7.4) — served by GET
  // /api/sub-projects/{id} only; PATCH / lifecycle / create responses do
  // not carry it, hence optional.
  platform_versions?: PlatformVersionSummary[];
  publish_progress?: PublishProgress;
}

export interface FastTrackResponse {
  mother_project: ProjectDetail;
  sub_project: SubDetail;
  // Present since the schedule unit: the deadline event created in the same
  // transaction, or null when no deadline was attached (PRD 2.6 / 9.5).
  deadline_event: ScheduleEventDetail | null;
}

/* ---------------- mother projects ---------------- */

export function listProjects(filter?: {
  lifecycle?: MotherLifecycle;
  category?: Category;
}): Promise<ProjectListResponse> {
  const params = new URLSearchParams();
  if (filter?.lifecycle) params.set('lifecycle', filter.lifecycle);
  if (filter?.category) params.set('category', filter.category);
  const qs = params.toString();
  return apiGet<ProjectListResponse>(`/api/projects${qs ? `?${qs}` : ''}`);
}

export interface ProjectCreatePayload
  extends Partial<Record<MotherTextField, string>> {
  name: string;
  category: Category;
}

export function createProject(payload: ProjectCreatePayload): Promise<ProjectDetail> {
  return apiPost<ProjectDetail>('/api/projects', payload);
}

export function getProject(id: number): Promise<ProjectDetail> {
  return apiGet<ProjectDetail>(`/api/projects/${id}`);
}

export interface ProjectPatchPayload
  extends Partial<Record<MotherTextField, string>> {
  revision: number;
  name?: string;
  category?: Category;
}

export function patchProject(
  id: number,
  payload: ProjectPatchPayload,
): Promise<ProjectDetail> {
  return apiPatch<ProjectDetail>(`/api/projects/${id}`, payload);
}

export function changeProjectLifecycle(
  id: number,
  payload: {
    revision: number;
    lifecycle: MotherLifecycle;
    end_reason?: EndReason;
    end_note?: string;
    pause_reason?: string;
    next_check_at?: string;
  },
): Promise<ProjectDetail> {
  return apiPost<ProjectDetail>(`/api/projects/${id}/lifecycle`, payload);
}

export function copyProject(id: number): Promise<ProjectDetail> {
  return apiPost<ProjectDetail>(`/api/projects/${id}/copy`);
}

export function deleteProject(id: number, revision: number): Promise<{ ok: boolean }> {
  return apiPost<{ ok: boolean }>(`/api/projects/${id}/delete`, { revision });
}

/* ---------------- sub-projects ---------------- */

export function createSubProject(
  projectId: number,
  payload: {
    name: string;
    sub_type: SubType;
    content_column?: string;
    goal?: string;
    completion_criteria?: string;
    target_reader?: string;
    content_structure?: string;
    next_step?: string;
  },
): Promise<SubDetail> {
  return apiPost<SubDetail>(`/api/projects/${projectId}/subs`, payload);
}

export function reorderSubProjects(
  projectId: number,
  orderedIds: number[],
  expectedOrderedIds: number[],
): Promise<{ ok: boolean }> {
  return apiPost<{ ok: boolean }>(`/api/projects/${projectId}/subs/reorder`, {
    ordered_ids: orderedIds,
    expected_ordered_ids: expectedOrderedIds,
  });
}

export function getSubProject(subId: number): Promise<SubDetail> {
  return apiGet<SubDetail>(`/api/sub-projects/${subId}`);
}

export interface SubPatchPayload {
  revision: number;
  name?: string;
  sub_type?: SubType;
  publish_intent?: PublishIntent;
  content_column?: string;
  review_status?: ReviewStatus;
  goal?: string;
  completion_criteria?: string;
  target_reader?: string;
  content_structure?: string;
  next_step?: string;
}

export function patchSubProject(
  subId: number,
  payload: SubPatchPayload,
): Promise<SubDetail> {
  return apiPatch<SubDetail>(`/api/sub-projects/${subId}`, payload);
}

export function changeSubLifecycle(
  subId: number,
  payload: {
    revision: number;
    lifecycle: SubLifecycle;
    pause_reason?: string;
    next_check_at?: string;
    abandon_reason?: string;
  },
): Promise<SubDetail> {
  return apiPost<SubDetail>(`/api/sub-projects/${subId}/lifecycle`, payload);
}

export function copySubProject(subId: number): Promise<SubDetail> {
  return apiPost<SubDetail>(`/api/sub-projects/${subId}/copy`);
}

/* ---------------- checklist ---------------- */

export function createChecklistItem(
  subId: number,
  title: string,
): Promise<ChecklistEntry> {
  return apiPost<ChecklistEntry>(`/api/sub-projects/${subId}/checklist`, { title });
}

export function updateChecklistItem(
  itemId: number,
  payload: { revision: number; title?: string; is_done?: boolean },
): Promise<ChecklistEntry> {
  return apiPatch<ChecklistEntry>(`/api/checklist/${itemId}`, payload);
}

export function deleteChecklistItem(
  itemId: number,
  revision: number,
): Promise<{ ok: boolean }> {
  return apiPost<{ ok: boolean }>(`/api/checklist/${itemId}/delete`, { revision });
}

export function reorderChecklist(
  subId: number,
  orderedIds: number[],
  expectedOrderedIds: number[],
): Promise<{ ok: boolean }> {
  return apiPost<{ ok: boolean }>(`/api/sub-projects/${subId}/checklist/reorder`, {
    ordered_ids: orderedIds,
    expected_ordered_ids: expectedOrderedIds,
  });
}

/* ---------------- inbox conversion + fast track ---------------- */

export function convertInboxItem(
  itemId: number,
  payload: { category: Category; name?: string },
): Promise<{ mother_project: ProjectDetail }> {
  return apiPost<{ mother_project: ProjectDetail }>(
    `/api/inbox/${itemId}/convert`,
    payload,
  );
}

export interface FastTrackDeadlinePayload {
  time_mode: 'all_day' | 'datetime';
  local_date?: string;
  starts_at?: string;
  is_hard?: boolean;
}

export interface FastTrackPayload {
  name: string;
  sub_type: SubType;
  mother_project_id?: number;
  lifecycle?: SubLifecycle;
  deadline?: FastTrackDeadlinePayload;
}

export function fastTrackInboxItem(
  itemId: number,
  payload: FastTrackPayload,
): Promise<FastTrackResponse> {
  return apiPost<FastTrackResponse>(`/api/inbox/${itemId}/fast-track`, payload);
}

export function fastTrackCreate(payload: FastTrackPayload): Promise<FastTrackResponse> {
  return apiPost<FastTrackResponse>('/api/fast-track', payload);
}
