// Shared date/time helpers used across units (schedule, execution records,
// platform versions, fast track): datetime-local ↔ UTC "Z" conversion, fuzzy
// period math (mirrors schedule.py) and the client-side D-label used where
// the backend does not send one (event detail, nearest_hard banner).
// Moved verbatim out of scheduleLabels.ts — these are site-wide date utils,
// not schedule labels.

import type { FuzzyType, ScheduleEvent } from './scheduleApi';

/* ---------------- date helpers ---------------- */

function pad(n: number): string {
  return String(n).padStart(2, '0');
}

// Local calendar date of a Date as "YYYY-MM-DD". The browser's local zone is
// her zone (Asia/Shanghai) — the backend default for event timezones.
export function localDateStr(d: Date): string {
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
}

// Date → UTC "YYYY-MM-DDTHH:MM:SSZ" (the only instant format the API takes).
export function toUtcZ(d: Date): string {
  return d.toISOString().replace(/\.\d{3}Z$/, 'Z');
}

// datetime-local input value ("2026-08-12T14:30") → UTC Z, or null if empty
// or unparseable.
export function localInputToUtcZ(value: string): string | null {
  if (!value) return null;
  const d = new Date(value);
  if (Number.isNaN(d.getTime())) return null;
  return toUtcZ(d);
}

// UTC Z → datetime-local input value in the browser's zone.
export function utcZToLocalInput(iso: string): string {
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return '';
  return `${localDateStr(d)}T${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

function parseDateStr(value: string): Date {
  const [y, m, d] = value.split('-').map(Number);
  return new Date(y, m - 1, d);
}

function addDays(d: Date, days: number): Date {
  const next = new Date(d);
  next.setDate(next.getDate() + days);
  return next;
}

// Fuzzy period [start, end] from the normalized anchor — mirrors
// schedule.py _fuzzy_period (anchor is already Monday / Saturday / 1st).
export function fuzzyPeriod(fuzzyType: FuzzyType, anchor: string): [Date, Date] {
  const start = parseDateStr(anchor);
  if (fuzzyType === 'week') return [start, addDays(start, 6)];
  if (fuzzyType === 'weekend') return [start, addDays(start, 1)];
  const end = new Date(start.getFullYear(), start.getMonth() + 1, 0);
  return [start, end];
}

// The event's effective local calendar date (mirrors _effective_date; for
// datetime we use the browser zone, which matches the event zone in
// practice — single-user, Asia/Shanghai).
export function effectiveDateStr(ev: ScheduleEvent): string | null {
  if (ev.time_mode === 'datetime' && ev.starts_at) {
    return localDateStr(new Date(ev.starts_at));
  }
  if (ev.time_mode === 'all_day' && ev.local_date) return ev.local_date;
  if (ev.time_mode === 'fuzzy' && ev.fuzzy_anchor) return ev.fuzzy_anchor;
  return null;
}

// Client-side D-label for places the backend does not label (event detail,
// nearest_hard). Fuzzy → null: no precise countdown, ever (PRD 5.2).
export function dLabelOf(ev: ScheduleEvent, now: Date = new Date()): string | null {
  if (ev.time_mode === 'fuzzy') return null;
  const eff = effectiveDateStr(ev);
  if (!eff) return null;
  const diffMs = parseDateStr(eff).getTime() - parseDateStr(localDateStr(now)).getTime();
  const delta = Math.round(diffMs / 86_400_000);
  if (delta === 0) return '今天';
  return delta > 0 ? `D-${delta}` : `D+${-delta}`;
}

/* ---------------- humanized time strings ---------------- */

const WEEKDAY_LABELS = ['周日', '周一', '周二', '周三', '周四', '周五', '周六'];

function dateLabel(d: Date, now: Date): string {
  const md = `${d.getMonth() + 1}月${d.getDate()}日`;
  return d.getFullYear() === now.getFullYear()
    ? md
    : `${d.getFullYear()}年${md}`;
}

// Fuzzy time in her words: 8月第2周 某周 / 8月 某月 / 8月15日起 周末.
export function fuzzyTimeLabel(
  fuzzyType: FuzzyType,
  anchor: string,
  now: Date = new Date(),
): string {
  const start = parseDateStr(anchor);
  const yearPrefix =
    start.getFullYear() === now.getFullYear() ? '' : `${start.getFullYear()}年`;
  if (fuzzyType === 'month') {
    return `${yearPrefix}${start.getMonth() + 1}月 某月`;
  }
  if (fuzzyType === 'weekend') {
    return `${yearPrefix}${start.getMonth() + 1}月${start.getDate()}日起 周末`;
  }
  // week: anchor is the Monday; N = which 7-day slice of its month it is in.
  const weekIndex = Math.floor((start.getDate() - 1) / 7) + 1;
  return `${yearPrefix}${start.getMonth() + 1}月第${weekIndex}周 某周`;
}

// Full human time for detail rows: 精确 → 8月12日 (周三) 14:30；全天 →
// 8月12日 全天；模糊 → fuzzyTimeLabel. Years appear only when not this year.
// Structural subset param so linked-event summaries (platform-version unit)
// can share the label without carrying a full ScheduleEvent.
export function eventTimeLabel(
  ev: Pick<
    ScheduleEvent,
    'time_mode' | 'starts_at' | 'local_date' | 'fuzzy_type' | 'fuzzy_anchor'
  >,
  now: Date = new Date(),
): string {
  if (ev.time_mode === 'datetime' && ev.starts_at) {
    const d = new Date(ev.starts_at);
    return `${dateLabel(d, now)} (${WEEKDAY_LABELS[d.getDay()]}) ${pad(d.getHours())}:${pad(d.getMinutes())}`;
  }
  if (ev.time_mode === 'all_day' && ev.local_date) {
    return `${dateLabel(parseDateStr(ev.local_date), now)} 全天`;
  }
  if (ev.time_mode === 'fuzzy' && ev.fuzzy_type && ev.fuzzy_anchor) {
    return fuzzyTimeLabel(ev.fuzzy_type, ev.fuzzy_anchor, now);
  }
  return '';
}

// Short local timestamp for reminders / notifications: 8月12日 09:00.
export function shortDateTime(iso: string, now: Date = new Date()): string {
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return `${dateLabel(d, now)} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
}
