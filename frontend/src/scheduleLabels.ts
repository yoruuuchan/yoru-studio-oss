// Locked Chinese label maps for the schedule unit (from the schedule PRD),
// event-type dot colors and owner display helpers. The shared date/time
// helpers live in dateUtils.ts — they serve the whole site, not just here.

import type {
  EventOwner,
  EventStatus,
  EventType,
  FuzzyType,
  OffsetKind,
  TimeMode,
} from './scheduleApi';

export const EVENT_TYPE_LABELS: Record<EventType, string> = {
  execution: '执行',
  deadline: '截止',
  publish: '发布',
  review: '复盘',
};

export const EVENT_STATUS_LABELS: Record<EventStatus, string> = {
  planned: '计划中',
  done: '已完成',
  cancelled: '已取消',
  missed: '已错过',
  superseded: '已顺延',
};

export const TIME_MODE_LABELS: Record<TimeMode, string> = {
  datetime: '精确时间',
  all_day: '全天',
  fuzzy: '模糊',
};

export const FUZZY_TYPE_LABELS: Record<FuzzyType, string> = {
  week: '某周',
  month: '某月',
  weekend: '周末',
};

export const OFFSET_KIND_LABELS: Record<OffsetKind, string> = {
  d7: '提前7天',
  d3: '提前3天',
  d1: '提前1天',
  day_of: '当天',
  custom: '自定义',
};

export const EVENT_TYPE_OPTIONS: EventType[] = [
  'execution',
  'deadline',
  'publish',
  'review',
];

export const FUZZY_TYPE_OPTIONS: FuzzyType[] = ['week', 'month', 'weekend'];

export const PRESET_OFFSET_OPTIONS: Exclude<OffsetKind, 'custom'>[] = [
  'd7',
  'd3',
  'd1',
  'day_of',
];

// Free-text deadline_type suggestions (PRD's common values).
export const DEADLINE_TYPE_SUGGESTIONS = [
  '外部机会窗口',
  '发布',
  '执行',
  '交付审核',
  '复盘',
];

// Event-type dot colors — semantic tokens only, four hues with enough
// separation in both themes: execution=primary (the doing color),
// publish=success (shipping), review=frost (reflective), deadline=warning.
// Hard deadlines escalate to ember; overdue escalates to error at the
// call sites — those two overrides always win over the type color.
export const EVENT_TYPE_DOT_VARS: Record<EventType, string> = {
  execution: 'var(--primary-500)',
  deadline: 'var(--warning-500)',
  publish: 'var(--success-500)',
  review: 'var(--frost-500)',
};

export function eventDotColor(ev: {
  event_type: EventType;
  is_hard: boolean | null;
  is_overdue: boolean;
}): string {
  if (ev.is_overdue) return 'var(--error-500)';
  if (ev.event_type === 'deadline' && ev.is_hard) return 'var(--ember-500)';
  return EVENT_TYPE_DOT_VARS[ev.event_type];
}

/* ---------------- owner display ---------------- */

export function ownerLabel(owner: EventOwner): string {
  return owner.kind === 'mother'
    ? owner.name
    : `${owner.mother_name} / ${owner.name}`;
}

export function ownerHash(owner: EventOwner): string {
  return owner.kind === 'mother'
    ? `#/projects/${owner.id}`
    : `#/projects/${owner.mother_id}/subs/${owner.id}`;
}
