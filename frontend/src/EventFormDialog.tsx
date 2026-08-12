// Event create/edit dialog (PRD 5.1 / 8.2). Create sends the full payload
// including inline reminders; edit PATCHes fields + the whole time group
// (unless the event is overdue — then time is locked and postpone is the
// only path). Reminder management after creation lives in the detail
// dialog, not here (the API only accepts inline reminders on create).

import { useEffect, useState } from 'react';
import type { FormEvent } from 'react';
import { Plus, X } from 'lucide-react';
import Modal, { OptionRow } from './Modal';
import {
  conflictCurrent,
  describeError,
  isRevisionConflict,
} from './errors';
import { createEvent, patchEvent } from './scheduleApi';
import type {
  EventCreatePayload,
  EventPatchPayload,
  EventType,
  OffsetKind,
  ReminderSpec,
  ScheduleEventDetail,
} from './scheduleApi';
import { getProject, listProjects } from './projectsApi';
import type { ProjectListItem, SubSummary } from './projectsApi';
import { localInputToUtcZ, shortDateTime } from './dateUtils';
import {
  DEADLINE_TYPE_SUGGESTIONS,
  EVENT_TYPE_LABELS,
  EVENT_TYPE_OPTIONS,
  OFFSET_KIND_LABELS,
  PRESET_OFFSET_OPTIONS,
} from './scheduleLabels';
import { MOTHER_LIFECYCLE_LABELS } from './labels';
import { TimeFields, draftFromEvent, emptyTimeDraft, timePayloadFromDraft } from './EventTimeFields';
import type { TimeDraft } from './EventTimeFields';

// Detail pages pre-fill and lock the owner; the schedule page leaves it open.
export interface PresetOwner {
  kind: 'mother' | 'sub';
  motherId: number;
  motherName: string;
  subId?: number;
  subName?: string;
}

interface EventFormDialogProps {
  mode: 'create' | 'edit';
  initial?: ScheduleEventDetail;
  presetOwner?: PresetOwner;
  onClose: () => void;
  onDone: (detail: ScheduleEventDetail) => void;
  onConflict: (
    current: ScheduleEventDetail | null,
  ) => void | Promise<void>;
}

function EventFormDialog({
  mode,
  initial,
  presetOwner,
  onClose,
  onDone,
  onConflict,
}: EventFormDialogProps) {
  const editing = mode === 'edit' && initial !== undefined;

  const [eventType, setEventType] = useState<EventType>(initial?.event_type ?? 'execution');
  const [title, setTitle] = useState(initial?.title ?? '');
  const [note, setNote] = useState(initial?.note ?? '');
  const [time, setTime] = useState<TimeDraft>(() =>
    initial ? draftFromEvent(initial) : emptyTimeDraft(),
  );

  // Owner selection (create without preset only).
  const [mothers, setMothers] = useState<ProjectListItem[] | null>(null);
  const [motherId, setMotherId] = useState<number | ''>(presetOwner?.motherId ?? '');
  const [subs, setSubs] = useState<SubSummary[] | null>(null);
  const [subId, setSubId] = useState<number | ''>('');
  const [ownerError, setOwnerError] = useState<string | null>(null);

  // Deadline extras.
  const [isHard, setIsHard] = useState<boolean>(initial?.is_hard ?? false);
  const [deadlineType, setDeadlineType] = useState(initial?.deadline_type ?? '');
  const [deadlineReason, setDeadlineReason] = useState(initial?.deadline_reason ?? '');
  const [consequence, setConsequence] = useState(initial?.consequence_note ?? '');

  // Inline reminders (create only).
  const [presets, setPresets] = useState<Record<string, boolean>>({
    d7: false,
    d3: false,
    d1: false,
    day_of: false,
  });
  const [customs, setCustoms] = useState<string[]>([]);
  const [customDraft, setCustomDraft] = useState('');

  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [conflicted, setConflicted] = useState(false);

  const ownerLocked = presetOwner !== undefined || editing;

  useEffect(() => {
    if (ownerLocked) return;
    let cancelled = false;
    (async () => {
      try {
        const data = await listProjects();
        if (!cancelled) setMothers(data.items);
      } catch (err) {
        if (!cancelled) setOwnerError(describeError(err, '母项目读取失败'));
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [ownerLocked]);

  // Chosen mother → load its subs so the event can hang on one of them.
  useEffect(() => {
    if (ownerLocked || motherId === '') {
      setSubs(null);
      return;
    }
    let cancelled = false;
    setSubs(null);
    setSubId('');
    (async () => {
      try {
        const detail = await getProject(motherId);
        if (!cancelled) setSubs(detail.subs);
      } catch (err) {
        if (!cancelled) setOwnerError(describeError(err, '子项目读取失败'));
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [ownerLocked, motherId]);

  const timeLocked = editing && initial.is_overdue;
  const fuzzyMode = time.mode === 'fuzzy';
  const timeReady = timeLocked || timePayloadFromDraft(time) !== null;
  const canSubmit =
    !submitting &&
    title.trim().length > 0 &&
    timeReady &&
    (ownerLocked || motherId !== '');

  function selectHard(next: boolean) {
    setIsHard(next);
    // PRD 8.2 default suggestion: picking 硬截止 pre-checks d1 (she can
    // uncheck it). Create only — edit does not manage reminders.
    if (next && !editing && !fuzzyMode) {
      setPresets((prev) => ({ ...prev, d1: true }));
    }
  }

  function addCustomReminder() {
    if (!customDraft || customs.includes(customDraft)) return;
    setCustoms((prev) => [...prev, customDraft]);
    setCustomDraft('');
  }

  function buildReminders(): ReminderSpec[] {
    const specs: ReminderSpec[] = [];
    if (!fuzzyMode) {
      for (const kind of PRESET_OFFSET_OPTIONS) {
        if (presets[kind]) specs.push({ offset_kind: kind });
      }
    }
    for (const value of customs) {
      const remindAt = localInputToUtcZ(value);
      if (remindAt) specs.push({ offset_kind: 'custom', remind_at: remindAt });
    }
    return specs;
  }

  async function onSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!canSubmit) return;
    setSubmitting(true);
    setError(null);
    setConflicted(false);
    try {
      if (editing) {
        const payload: EventPatchPayload = {
          revision: initial.revision,
          title: title.trim(),
          note: note.trim(),
        };
        if (initial.event_type === 'deadline') {
          payload.is_hard = isHard;
          payload.deadline_type = deadlineType.trim();
          payload.deadline_reason = deadlineReason.trim();
          payload.consequence_note = consequence.trim();
        }
        if (!timeLocked) {
          const timePayload = timePayloadFromDraft(time, initial.timezone);
          if (timePayload) Object.assign(payload, timePayload);
        }
        onDone(await patchEvent(initial.id, payload));
      } else {
        const timePayload = timePayloadFromDraft(time);
        if (!timePayload) return;
        const payload: EventCreatePayload = {
          event_type: eventType,
          title: title.trim(),
          ...timePayload,
        };
        const owner =
          presetOwner !== undefined
            ? presetOwner
            : subId !== ''
              ? { kind: 'sub' as const, motherId: motherId as number, subId }
              : { kind: 'mother' as const, motherId: motherId as number };
        if (owner.kind === 'sub' && owner.subId !== undefined) {
          payload.sub_project_id = owner.subId;
        } else {
          payload.mother_project_id = owner.motherId;
        }
        const cleanedNote = note.trim();
        if (cleanedNote) payload.note = cleanedNote;
        if (eventType === 'deadline') {
          payload.is_hard = isHard;
          if (deadlineType.trim()) payload.deadline_type = deadlineType.trim();
          if (deadlineReason.trim()) payload.deadline_reason = deadlineReason.trim();
          if (consequence.trim()) payload.consequence_note = consequence.trim();
        }
        const reminders = buildReminders();
        if (reminders.length > 0) payload.reminders = reminders;
        onDone(await createEvent(payload));
      }
    } catch (err) {
      if (isRevisionConflict(err)) {
        try {
          await onConflict(conflictCurrent<ScheduleEventDetail>(err));
          setConflicted(true);
        } catch (refreshError) {
          setError(
            `${describeError(refreshError, '刷新服务器版本失败')}。` +
              '请关闭后重新打开事件再试。',
          );
        } finally {
          setSubmitting(false);
        }
        return;
      }
      setError(describeError(err, editing ? '保存失败' : '创建失败'));
      setSubmitting(false);
    }
  }

  function adoptServerVersion() {
    if (!initial) return;
    setEventType(initial.event_type);
    setTitle(initial.title);
    setNote(initial.note ?? '');
    setTime(draftFromEvent(initial));
    setIsHard(initial.is_hard ?? false);
    setDeadlineType(initial.deadline_type ?? '');
    setDeadlineReason(initial.deadline_reason ?? '');
    setConsequence(initial.consequence_note ?? '');
    setConflicted(false);
    setError(null);
  }

  const deadlineFields = eventType === 'deadline';

  return (
    <Modal title={editing ? '编辑事件' : '新建事件'} onClose={onClose}>
      <form className="dialog-form" onSubmit={onSubmit}>
        <div className="field">
          <span className="field-label">类型{editing ? '（创建后不可改）' : ''}</span>
          <div className="option-grid">
            {EVENT_TYPE_OPTIONS.map((t) => (
              <OptionRow
                key={t}
                selected={eventType === t}
                onSelect={() => setEventType(t)}
                label={EVENT_TYPE_LABELS[t]}
                disabled={submitting || editing}
              />
            ))}
          </div>
        </div>

        <div className="field">
          <label className="field-label" htmlFor="ef-title">
            标题
          </label>
          <input
            id="ef-title"
            type="text"
            className="input"
            placeholder="这个时间点要发生什么"
            value={title}
            onChange={(e) => setTitle(e.target.value)}
            maxLength={500}
            autoComplete="off"
            disabled={submitting}
          />
        </div>

        {editing ? (
          <div className="field">
            <span className="field-label">归属</span>
            <p className="field-static">
              {initial.owner.kind === 'mother'
                ? initial.owner.name
                : `${initial.owner.mother_name} / ${initial.owner.name}`}
            </p>
          </div>
        ) : presetOwner ? (
          <div className="field">
            <span className="field-label">归属</span>
            <p className="field-static">
              {presetOwner.kind === 'sub'
                ? `${presetOwner.motherName} / ${presetOwner.subName ?? ''}`
                : presetOwner.motherName}
            </p>
          </div>
        ) : (
          <>
            <div className="field">
              <label className="field-label" htmlFor="ef-mother">
                归属母项目
              </label>
              {ownerError ? (
                <p className="composer-error">{ownerError}</p>
              ) : (
                <select
                  id="ef-mother"
                  className="input"
                  value={motherId === '' ? '' : String(motherId)}
                  onChange={(e) =>
                    setMotherId(e.target.value === '' ? '' : Number(e.target.value))
                  }
                  disabled={submitting || mothers === null}
                >
                  <option value="" disabled>
                    {mothers === null ? '读取中' : '选择母项目'}
                  </option>
                  {(mothers ?? []).map((m) => (
                    <option key={m.id} value={m.id}>
                      {m.name}（{MOTHER_LIFECYCLE_LABELS[m.lifecycle]}）
                    </option>
                  ))}
                </select>
              )}
            </div>
            {motherId !== '' && (
              <div className="field">
                <label className="field-label" htmlFor="ef-sub">
                  子项目（可选）
                </label>
                <select
                  id="ef-sub"
                  className="input"
                  value={subId === '' ? '' : String(subId)}
                  onChange={(e) =>
                    setSubId(e.target.value === '' ? '' : Number(e.target.value))
                  }
                  disabled={submitting || subs === null}
                >
                  <option value="">
                    {subs === null ? '读取中' : '直接挂在母项目'}
                  </option>
                  {(subs ?? []).map((s) => (
                    <option key={s.id} value={s.id}>
                      {s.name}
                    </option>
                  ))}
                </select>
              </div>
            )}
          </>
        )}

        <TimeFields
          idPrefix="ef"
          draft={time}
          onChange={setTime}
          disabled={submitting}
          lockedHint={timeLocked ? '事件已逾期——时间不在这里改，请用顺延处理。' : null}
        />

        {deadlineFields && (
          <>
            <div className="field">
              <span className="field-label">截止性质</span>
              <div className="option-list">
                <OptionRow
                  selected={isHard}
                  onSelect={() => selectHard(true)}
                  label="硬截止"
                  hint="错过有实际后果"
                  disabled={submitting}
                />
                <OptionRow
                  selected={!isHard}
                  onSelect={() => selectHard(false)}
                  label="软截止"
                  hint="自己定的节奏"
                  disabled={submitting}
                />
              </div>
            </div>
            <div className="field">
              <label className="field-label" htmlFor="ef-dtype">
                截止类型（可留空）
              </label>
              <input
                id="ef-dtype"
                type="text"
                className="input"
                list="ef-dtype-suggest"
                placeholder="如：外部机会窗口"
                value={deadlineType}
                onChange={(e) => setDeadlineType(e.target.value)}
                autoComplete="off"
                disabled={submitting}
              />
              <datalist id="ef-dtype-suggest">
                {DEADLINE_TYPE_SUGGESTIONS.map((s) => (
                  <option key={s} value={s} />
                ))}
              </datalist>
            </div>
            <div className="field">
              <label className="field-label" htmlFor="ef-dreason">
                截止原因（可留空）
              </label>
              <input
                id="ef-dreason"
                type="text"
                className="input"
                value={deadlineReason}
                onChange={(e) => setDeadlineReason(e.target.value)}
                autoComplete="off"
                disabled={submitting}
              />
            </div>
            <div className="field">
              <label className="field-label" htmlFor="ef-dconseq">
                错过后果（可留空）
              </label>
              <input
                id="ef-dconseq"
                type="text"
                className="input"
                value={consequence}
                onChange={(e) => setConsequence(e.target.value)}
                autoComplete="off"
                disabled={submitting}
              />
            </div>
          </>
        )}

        <div className="field">
          <label className="field-label" htmlFor="ef-note">
            备注（可留空）
          </label>
          <textarea
            id="ef-note"
            className="input textarea"
            rows={2}
            value={note}
            onChange={(e) => setNote(e.target.value)}
            disabled={submitting}
          />
        </div>

        {!editing && (
          <div className="field">
            <span className="field-label">提醒</span>
            <div className="preset-checks">
              {PRESET_OFFSET_OPTIONS.map((kind) => (
                <label
                  key={kind}
                  className={`check-inline${fuzzyMode ? ' muted-check' : ''}`}
                >
                  <input
                    type="checkbox"
                    checked={!fuzzyMode && presets[kind]}
                    onChange={(e) =>
                      setPresets((prev) => ({ ...prev, [kind]: e.target.checked }))
                    }
                    disabled={submitting || fuzzyMode}
                  />
                  <span>{OFFSET_KIND_LABELS[kind as OffsetKind]}</span>
                </label>
              ))}
            </div>
            {fuzzyMode && (
              <p className="field-hint">模糊时间没有确定时刻，预设提醒不可用；可加自定义时间。</p>
            )}
            {customs.length > 0 && (
              <ul className="custom-reminder-list">
                {customs.map((value) => (
                  <li key={value} className="custom-reminder-row">
                    <span>{shortDateTime(new Date(value).toISOString())}</span>
                    <button
                      type="button"
                      className="icon-btn compact"
                      aria-label="移除该提醒"
                      onClick={() => setCustoms((prev) => prev.filter((v) => v !== value))}
                      disabled={submitting}
                    >
                      <X aria-hidden="true" />
                    </button>
                  </li>
                ))}
              </ul>
            )}
            <div className="check-add">
              <input
                type="datetime-local"
                className="input"
                aria-label="自定义提醒时间"
                value={customDraft}
                onChange={(e) => setCustomDraft(e.target.value)}
                disabled={submitting}
              />
              <button
                type="button"
                className="btn ghost sm"
                onClick={addCustomReminder}
                disabled={submitting || !customDraft}
              >
                <Plus aria-hidden="true" />
                添加
              </button>
            </div>
          </div>
        )}

        {conflicted && (
          <div className="detail-notice" role="alert">
            <p>服务器版本已刷新，本地表单仍保留。</p>
            <button type="button" className="btn ghost sm" onClick={adoptServerVersion}>
              采用服务器版本
            </button>
          </div>
        )}
        {error && <p className="composer-error">{error}</p>}

        <div className="modal-actions">
          <button type="button" className="btn ghost" onClick={onClose} disabled={submitting}>
            取消
          </button>
          <button type="submit" className="btn" disabled={!canSubmit}>
            {submitting
              ? editing
                ? '保存中'
                : '创建中'
              : editing && conflicted
                ? '保留本地草稿并重试'
                : editing
                  ? '保存'
                  : '创建'}
          </button>
        </div>
      </form>
    </Modal>
  );
}

export default EventFormDialog;
