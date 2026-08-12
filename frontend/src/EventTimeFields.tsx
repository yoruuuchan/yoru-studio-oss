// Shared tri-state time control (精确时间 / 全天 / 模糊) used by the event
// form, the postpone dialog and batch postpone. Holds raw input values in a
// TimeDraft; timePayloadFromDraft converts to the API's time group
// (datetime-local → UTC "Z"; dates pass through as "YYYY-MM-DD").

import type { FuzzyType, ScheduleEvent, TimeMode, TimePayload } from './scheduleApi';
import { localInputToUtcZ, utcZToLocalInput } from './dateUtils';
import { FUZZY_TYPE_LABELS, FUZZY_TYPE_OPTIONS, TIME_MODE_LABELS } from './scheduleLabels';

export interface TimeDraft {
  mode: TimeMode;
  datetimeLocal: string; // datetime-local input value
  localDate: string; // date input value
  fuzzyType: FuzzyType;
  fuzzyAnchor: string; // date input value (anchor; backend aligns to period start)
}

export function emptyTimeDraft(): TimeDraft {
  return {
    mode: 'datetime',
    datetimeLocal: '',
    localDate: '',
    fuzzyType: 'week',
    fuzzyAnchor: '',
  };
}

export function draftFromEvent(ev: ScheduleEvent): TimeDraft {
  return {
    mode: ev.time_mode,
    datetimeLocal: ev.starts_at ? utcZToLocalInput(ev.starts_at) : '',
    localDate: ev.local_date ?? '',
    fuzzyType: ev.fuzzy_type ?? 'week',
    fuzzyAnchor: ev.fuzzy_anchor ?? '',
  };
}

// null → the draft is incomplete (caller keeps the submit button disabled).
export function timePayloadFromDraft(
  draft: TimeDraft,
  timezone?: string,
): TimePayload | null {
  if (draft.mode === 'datetime') {
    const starts = localInputToUtcZ(draft.datetimeLocal);
    if (!starts) return null;
    return { time_mode: 'datetime', starts_at: starts, timezone };
  }
  if (draft.mode === 'all_day') {
    if (!draft.localDate) return null;
    return { time_mode: 'all_day', local_date: draft.localDate, timezone };
  }
  if (!draft.fuzzyAnchor) return null;
  return {
    time_mode: 'fuzzy',
    fuzzy_type: draft.fuzzyType,
    fuzzy_anchor: draft.fuzzyAnchor,
    timezone,
  };
}

interface TimeFieldsProps {
  idPrefix: string;
  draft: TimeDraft;
  onChange: (next: TimeDraft) => void;
  disabled?: boolean;
  // 表单编辑态：逾期事件禁用时间并提示走顺延。
  lockedHint?: string | null;
}

const MODES: TimeMode[] = ['datetime', 'all_day', 'fuzzy'];

export function TimeFields({ idPrefix, draft, onChange, disabled, lockedHint }: TimeFieldsProps) {
  const locked = Boolean(lockedHint);
  const off = disabled || locked;

  return (
    <div className="field">
      <span className="field-label">时间</span>
      <div className="chip-row" role="group" aria-label="时间模式">
        {MODES.map((mode) => (
          <button
            key={mode}
            type="button"
            className={`filter-chip${draft.mode === mode ? ' on' : ''}`}
            disabled={off}
            onClick={() => onChange({ ...draft, mode })}
          >
            {TIME_MODE_LABELS[mode]}
          </button>
        ))}
      </div>

      {draft.mode === 'datetime' && (
        <input
          id={`${idPrefix}-datetime`}
          type="datetime-local"
          className="input"
          aria-label="精确时间"
          value={draft.datetimeLocal}
          onChange={(e) => onChange({ ...draft, datetimeLocal: e.target.value })}
          disabled={off}
        />
      )}

      {draft.mode === 'all_day' && (
        <input
          id={`${idPrefix}-date`}
          type="date"
          className="input"
          aria-label="日期"
          value={draft.localDate}
          onChange={(e) => onChange({ ...draft, localDate: e.target.value })}
          disabled={off}
        />
      )}

      {draft.mode === 'fuzzy' && (
        <>
          <div className="select-pair">
            <select
              id={`${idPrefix}-fuzzy-type`}
              className="input"
              aria-label="模糊类型"
              value={draft.fuzzyType}
              onChange={(e) =>
                onChange({ ...draft, fuzzyType: e.target.value as FuzzyType })
              }
              disabled={off}
            >
              {FUZZY_TYPE_OPTIONS.map((t) => (
                <option key={t} value={t}>
                  {FUZZY_TYPE_LABELS[t]}
                </option>
              ))}
            </select>
            <input
              id={`${idPrefix}-fuzzy-anchor`}
              type="date"
              className="input"
              aria-label="锚点日期"
              value={draft.fuzzyAnchor}
              onChange={(e) => onChange({ ...draft, fuzzyAnchor: e.target.value })}
              disabled={off}
            />
          </div>
          <p className="field-hint">选周期内任意一天，会自动对齐到周期起点（周一 / 周六 / 月初）。</p>
        </>
      )}

      {lockedHint && <p className="field-hint">{lockedHint}</p>}
    </div>
  );
}
