// Typed wrappers over the schedule endpoints. The single source of truth is
// src/studio/web/schedule_routes.py + src/studio/schedule.py; same pattern
// as projectsApi.ts — shapes here, fetch/CSRF plumbing in api.ts.

import { apiGet, apiPatch, apiPost } from './api';

export type EventType = 'execution' | 'deadline' | 'publish' | 'review';
export type TimeMode = 'datetime' | 'all_day' | 'fuzzy';
export type FuzzyType = 'week' | 'month' | 'weekend';
export type EventStatus = 'planned' | 'done' | 'cancelled' | 'missed' | 'superseded';
export type OffsetKind = 'd7' | 'd3' | 'd1' | 'day_of' | 'custom';

// One serialized schedule_events row (schedule.py _event_fields). is_overdue
// is computed server-side, never stored.
export interface ScheduleEvent {
  id: number;
  event_type: EventType;
  title: string;
  mother_project_id: number | null;
  sub_project_id: number | null;
  time_mode: TimeMode;
  starts_at: string | null;
  local_date: string | null;
  timezone: string;
  fuzzy_type: FuzzyType | null;
  fuzzy_anchor: string | null;
  status: EventStatus;
  is_hard: boolean | null;
  deadline_type: string | null;
  deadline_reason: string | null;
  consequence_note: string | null;
  missed_reason: string | null;
  supersedes_id: number | null;
  note: string | null;
  revision: number;
  created_at: string;
  updated_at: string;
  is_overdue: boolean;
}

export type EventOwner =
  | { kind: 'mother'; id: number; name: string }
  | { kind: 'sub'; id: number; name: string; mother_id: number; mother_name: string };

// Calendar / upcoming / overview entries carry the owner; d_label appears on
// upcoming + overview rows (null for fuzzy — no precise countdown ever).
export interface ScheduleEventEntry extends ScheduleEvent {
  owner: EventOwner;
  d_label?: string | null;
}

export interface Reminder {
  id: number;
  event_id: number;
  offset_kind: OffsetKind;
  remind_at: string;
  channel: string;
  enabled: boolean;
  generated_at: string | null;
  failure_reason: string | null;
  created_at: string;
  updated_at: string;
}

export interface ScheduleEventDetail extends ScheduleEvent {
  owner: EventOwner;
  reminders: Reminder[];
  superseded_by_id: number | null;
}

// GET /api/events?mother_project_id=X aggregates the nearest planned hard
// deadline across the mother and its active subs (PRD 5.2).
export interface NearestHard extends ScheduleEvent {
  source: 'direct' | 'sub';
  sub_name: string | null;
}

export interface EventListResponse {
  items: ScheduleEvent[];
  nearest_hard?: NearestHard | null;
}

// One complete tri-state time group — the backend replaces the whole group
// whenever any key is present (B.3).
export interface TimePayload {
  time_mode: TimeMode;
  starts_at?: string | null;
  local_date?: string | null;
  timezone?: string | null;
  fuzzy_type?: FuzzyType | null;
  fuzzy_anchor?: string | null;
}

export interface ReminderSpec {
  offset_kind: OffsetKind;
  remind_at?: string;
}

export interface EventCreatePayload extends TimePayload {
  event_type: EventType;
  title: string;
  mother_project_id?: number;
  sub_project_id?: number;
  note?: string;
  is_hard?: boolean;
  deadline_type?: string;
  deadline_reason?: string;
  consequence_note?: string;
  reminders?: ReminderSpec[];
}

export interface EventPatchPayload extends Partial<TimePayload> {
  revision: number;
  title?: string;
  note?: string;
  is_hard?: boolean;
  deadline_type?: string;
  deadline_reason?: string;
  consequence_note?: string;
  missed_reason?: string;
}

export interface PostponeResponse {
  event: ScheduleEventDetail;
  superseded: ScheduleEventDetail;
}

export interface BatchItem {
  id: number;
  revision: number;
}

export interface BatchResult {
  ok: number[];
  failed: { id: number | null; status_code: number; detail: string }[];
}

export interface ScheduleRangeResponse {
  events: ScheduleEventEntry[];
}

export interface UpcomingResponse {
  overdue: ScheduleEventEntry[];
  upcoming: ScheduleEventEntry[];
  fuzzy: ScheduleEventEntry[];
}

export interface SubRef {
  sub_id: number;
  name: string;
  mother_id: number;
  mother_name: string;
}

export interface PausedCheckRef {
  kind: 'mother' | 'sub';
  id: number;
  name: string;
  next_check_at: string;
}

export interface OverviewResponse {
  hard_deadlines_7d: ScheduleEventEntry[];
  inbox_pending: number;
  attention: { unscheduled: SubRef[]; no_next_step: SubRef[] };
  paused_check_due: PausedCheckRef[];
  today_near: ScheduleEventEntry[];
  review_pending: SubRef[];
  concurrency: { active_mothers: number; active_subs: number };
}

export interface Notification {
  id: number;
  event_id: number | null;
  event_reminder_id: number | null;
  title: string;
  body: string;
  scheduled_for: string;
  generated_at: string;
  read_at: string | null;
}

export interface NotificationListResponse {
  items: Notification[];
  unread_count: number;
}

/* ---------------- events ---------------- */

export function createEvent(payload: EventCreatePayload): Promise<ScheduleEventDetail> {
  return apiPost<ScheduleEventDetail>('/api/events', payload);
}

export function listEvents(filter: {
  mother_project_id?: number;
  sub_project_id?: number;
  status?: EventStatus;
}): Promise<EventListResponse> {
  const params = new URLSearchParams();
  if (filter.mother_project_id !== undefined) {
    params.set('mother_project_id', String(filter.mother_project_id));
  }
  if (filter.sub_project_id !== undefined) {
    params.set('sub_project_id', String(filter.sub_project_id));
  }
  if (filter.status) params.set('status', filter.status);
  const qs = params.toString();
  return apiGet<EventListResponse>(`/api/events${qs ? `?${qs}` : ''}`);
}

export function getEvent(id: number): Promise<ScheduleEventDetail> {
  return apiGet<ScheduleEventDetail>(`/api/events/${id}`);
}

export function patchEvent(
  id: number,
  payload: EventPatchPayload,
): Promise<ScheduleEventDetail> {
  return apiPatch<ScheduleEventDetail>(`/api/events/${id}`, payload);
}

export function changeEventStatus(
  id: number,
  payload: { revision: number; status: EventStatus; missed_reason?: string },
): Promise<ScheduleEventDetail> {
  return apiPost<ScheduleEventDetail>(`/api/events/${id}/status`, payload);
}

export function postponeEvent(
  id: number,
  payload: TimePayload & { revision: number },
): Promise<PostponeResponse> {
  return apiPost<PostponeResponse>(`/api/events/${id}/postpone`, payload);
}

export function batchStatus(payload: {
  items: BatchItem[];
  status: 'cancelled' | 'missed';
  missed_reason?: string;
}): Promise<BatchResult> {
  return apiPost<BatchResult>('/api/events/batch-status', payload);
}

export function batchPostpone(
  payload: TimePayload & { items: BatchItem[] },
): Promise<BatchResult> {
  return apiPost<BatchResult>('/api/events/batch-postpone', payload);
}

/* ---------------- reminders ---------------- */

export function createReminder(
  eventId: number,
  spec: ReminderSpec,
): Promise<Reminder> {
  return apiPost<Reminder>(`/api/events/${eventId}/reminders`, spec);
}

export function deleteReminder(reminderId: number): Promise<{ ok: boolean }> {
  return apiPost<{ ok: boolean }>(`/api/reminders/${reminderId}/delete`);
}

export function toggleReminder(
  reminderId: number,
  enabled: boolean,
): Promise<Reminder> {
  return apiPost<Reminder>(`/api/reminders/${reminderId}/toggle`, { enabled });
}

/* ---------------- calendar, upcoming, overview ---------------- */

export function fetchSchedule(filter: {
  from: string;
  to: string;
  mother_project_id?: number;
  event_type?: EventType;
}): Promise<ScheduleRangeResponse> {
  const params = new URLSearchParams();
  params.set('from', filter.from);
  params.set('to', filter.to);
  if (filter.mother_project_id !== undefined) {
    params.set('mother_project_id', String(filter.mother_project_id));
  }
  if (filter.event_type) params.set('event_type', filter.event_type);
  return apiGet<ScheduleRangeResponse>(`/api/schedule?${params.toString()}`);
}

export function fetchUpcoming(days: 14 | 30): Promise<UpcomingResponse> {
  return apiGet<UpcomingResponse>(`/api/schedule/upcoming?days=${days}`);
}

export function fetchOverview(): Promise<OverviewResponse> {
  return apiGet<OverviewResponse>('/api/overview');
}

/* ---------------- notifications ---------------- */

export function listNotifications(filter?: {
  unread?: boolean;
  limit?: number;
}): Promise<NotificationListResponse> {
  const params = new URLSearchParams();
  if (filter?.unread) params.set('unread', '1');
  if (filter?.limit !== undefined) params.set('limit', String(filter.limit));
  const qs = params.toString();
  return apiGet<NotificationListResponse>(`/api/notifications${qs ? `?${qs}` : ''}`);
}

export function markNotificationRead(id: number): Promise<Notification> {
  return apiPost<Notification>(`/api/notifications/${id}/read`);
}

export function markAllNotificationsRead(): Promise<{ marked: number }> {
  return apiPost<{ marked: number }>('/api/notifications/read-all');
}
