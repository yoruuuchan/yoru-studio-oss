// Event detail dialog: full field display, status transitions, the
// postpone path (supersede + new event, PRD 5.1) and reminder management.
// Opened from the calendar, the upcoming list, project detail blocks and
// the overview. Mutations refresh the in-dialog detail and notify the host
// via onChanged so lists refetch.

import { useCallback, useEffect, useState } from 'react';
import type { FormEvent } from 'react';
import { ArrowRight, Pencil, Plus, X } from 'lucide-react';
import Modal from './Modal';
import { CONFLICT_NOTICE, describeError, isConflict } from './errors';
import LoadErrorRetry from './LoadErrorRetry';
import { navigate } from './router';
import {
  changeEventStatus,
  createReminder,
  deleteReminder,
  getEvent,
  postponeEvent,
  toggleReminder,
} from './scheduleApi';
import type {
  EventStatus,
  OffsetKind,
  Reminder,
  ScheduleEventDetail,
} from './scheduleApi';
import { dLabelOf, eventTimeLabel, localInputToUtcZ, shortDateTime } from './dateUtils';
import {
  EVENT_STATUS_LABELS,
  EVENT_TYPE_LABELS,
  OFFSET_KIND_LABELS,
  PRESET_OFFSET_OPTIONS,
  eventDotColor,
  ownerHash,
  ownerLabel,
} from './scheduleLabels';
import { TimeFields, emptyTimeDraft, timePayloadFromDraft } from './EventTimeFields';
import type { TimeDraft } from './EventTimeFields';
import EventFormDialog from './EventFormDialog';

type View = 'main' | 'missed' | 'postpone';

interface EventDetailDialogProps {
  eventId: number;
  onClose: () => void;
  // Fires after any successful mutation so the host refreshes its lists.
  onChanged: () => void;
}

function EventDetailDialog({ eventId, onClose, onChanged }: EventDetailDialogProps) {
  // The dialog can walk the supersede chain without closing.
  const [currentId, setCurrentId] = useState(eventId);
  const [detail, setDetail] = useState<ScheduleEventDetail | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [view, setView] = useState<View>('main');
  const [editing, setEditing] = useState(false);
  const [busy, setBusy] = useState(false);

  const reload = useCallback(async () => {
    try {
      const data = await getEvent(currentId);
      setDetail(data);
      setLoadError(null);
      return true;
    } catch (err) {
      setLoadError(describeError(err, '读取失败'));
      return false;
    }
  }, [currentId]);

  // Notice is deliberately NOT reset here: the postpone flow switches
  // currentId to the successor and its "已顺延" line must survive the swap.
  useEffect(() => {
    setDetail(null);
    setView('main');
    void reload();
  }, [reload]);

  const onMutationError = useCallback(
    (err: unknown, fallback: string) => {
      if (isConflict(err)) {
        setNotice(CONFLICT_NOTICE);
        void reload();
      } else {
        setNotice(describeError(err, fallback));
      }
    },
    [reload],
  );

  async function applyStatus(status: EventStatus, missedReason?: string) {
    if (!detail || busy) return;
    setBusy(true);
    try {
      const next = await changeEventStatus(detail.id, {
        revision: detail.revision,
        status,
        missed_reason: missedReason || undefined,
      });
      setDetail(next);
      setView('main');
      setNotice(null);
      onChanged();
    } catch (err) {
      onMutationError(err, '状态更新失败');
    } finally {
      setBusy(false);
    }
  }

  async function applyPostpone(draft: TimeDraft) {
    if (!detail || busy) return;
    const timePayload = timePayloadFromDraft(draft, detail.timezone);
    if (!timePayload) return;
    setBusy(true);
    try {
      const result = await postponeEvent(detail.id, {
        revision: detail.revision,
        ...timePayload,
      });
      // Land on the successor so she sees where it went.
      setNotice(`已顺延——原事件 #${detail.id} 记为已顺延，这是新事件。`);
      setCurrentId(result.event.id);
      onChanged();
    } catch (err) {
      onMutationError(err, '顺延失败');
    } finally {
      setBusy(false);
    }
  }

  /* -------- reminders -------- */

  async function addReminder(kind: OffsetKind, remindAt?: string) {
    if (!detail || busy) return;
    setBusy(true);
    try {
      await createReminder(detail.id, {
        offset_kind: kind,
        remind_at: remindAt,
      });
      setNotice(null);
      await reload();
      onChanged();
    } catch (err) {
      onMutationError(err, '提醒添加失败');
    } finally {
      setBusy(false);
    }
  }

  async function onToggleReminder(reminder: Reminder) {
    if (busy) return;
    setBusy(true);
    try {
      await toggleReminder(reminder.id, !reminder.enabled);
      await reload();
      onChanged();
    } catch (err) {
      onMutationError(err, '提醒更新失败');
    } finally {
      setBusy(false);
    }
  }

  async function onDeleteReminder(reminder: Reminder) {
    if (busy) return;
    setBusy(true);
    try {
      await deleteReminder(reminder.id);
      await reload();
      onChanged();
    } catch (err) {
      onMutationError(err, '提醒删除失败');
    } finally {
      setBusy(false);
    }
  }

  function openOwner() {
    if (!detail) return;
    onClose();
    navigate(ownerHash(detail.owner));
  }

  if (detail === null) {
    return (
      <Modal title="事件详情" onClose={onClose}>
        {loadError ? (
          <LoadErrorRetry message={loadError} onRetry={() => void reload()} />
        ) : (
          <p className="block-loading">读取中</p>
        )}
      </Modal>
    );
  }

  const dLabel = dLabelOf(detail);
  const isDeadline = detail.event_type === 'deadline';

  const statusActions: { key: string; label: string; primary?: boolean; onClick: () => void }[] =
    detail.status === 'planned'
      ? [
          { key: 'done', label: '完成', primary: true, onClick: () => void applyStatus('done') },
          { key: 'postpone', label: '顺延', onClick: () => setView('postpone') },
          { key: 'missed', label: '记录错过', onClick: () => setView('missed') },
          { key: 'cancel', label: '取消', onClick: () => void applyStatus('cancelled') },
        ]
      : detail.status === 'superseded'
        ? []
        : [
            {
              key: 'replan',
              label: '恢复计划中',
              onClick: () => void applyStatus('planned'),
            },
          ];

  return (
    <Modal title="事件详情" onClose={onClose}>
      <div className="event-detail">
        <header className="detail-head">
          <h3 className="detail-title">{detail.title}</h3>
          <div className="detail-status">
            <span
              className="status-dot"
              style={{ background: eventDotColor(detail) }}
              aria-hidden="true"
            />
            <span>{EVENT_TYPE_LABELS[detail.event_type]}</span>
            <span className="sep">·</span>
            <span>{EVENT_STATUS_LABELS[detail.status]}</span>
            {isDeadline && detail.is_hard !== null && (
              <span className={`badge${detail.is_hard ? ' hard' : ''}`}>
                {detail.is_hard ? '硬截止' : '软截止'}
              </span>
            )}
            {detail.status === 'planned' && detail.is_overdue ? (
              <span className="badge overdue-badge">逾期 {dLabel ?? ''}</span>
            ) : (
              dLabel &&
              detail.status === 'planned' && <span className="badge d-badge">{dLabel}</span>
            )}
          </div>
        </header>

        <dl className="info-list">
          <div className="info-item">
            <dt className="info-label">时间</dt>
            <dd className="info-value">{eventTimeLabel(detail)}</dd>
          </div>
          <div className="info-item">
            <dt className="info-label">归属</dt>
            <dd className="info-value">
              <button type="button" className="btn link owner-link" onClick={openOwner}>
                {ownerLabel(detail.owner)}
                <ArrowRight aria-hidden="true" width={13} height={13} />
              </button>
            </dd>
          </div>
          {isDeadline && detail.deadline_type && (
            <div className="info-item">
              <dt className="info-label">截止类型</dt>
              <dd className="info-value">{detail.deadline_type}</dd>
            </div>
          )}
          {isDeadline && detail.deadline_reason && (
            <div className="info-item">
              <dt className="info-label">截止原因</dt>
              <dd className="info-value">{detail.deadline_reason}</dd>
            </div>
          )}
          {isDeadline && detail.consequence_note && (
            <div className="info-item">
              <dt className="info-label">错过后果</dt>
              <dd className="info-value">{detail.consequence_note}</dd>
            </div>
          )}
          {detail.missed_reason && (
            <div className="info-item">
              <dt className="info-label">错过原因</dt>
              <dd className="info-value">{detail.missed_reason}</dd>
            </div>
          )}
          {detail.note && (
            <div className="info-item">
              <dt className="info-label">备注</dt>
              <dd className="info-value">{detail.note}</dd>
            </div>
          )}
        </dl>

        {(detail.supersedes_id !== null || detail.superseded_by_id !== null) && (
          <div className="chain-links">
            {detail.supersedes_id !== null && (
              <button
                type="button"
                className="btn link"
                onClick={() => {
                  setNotice(null);
                  setCurrentId(detail.supersedes_id as number);
                }}
              >
                由 #{detail.supersedes_id} 顺延而来
              </button>
            )}
            {detail.superseded_by_id !== null && (
              <button
                type="button"
                className="btn link"
                onClick={() => {
                  setNotice(null);
                  setCurrentId(detail.superseded_by_id as number);
                }}
              >
                已顺延至 #{detail.superseded_by_id}
                <ArrowRight aria-hidden="true" width={13} height={13} />
              </button>
            )}
          </div>
        )}

        {notice && <p className="detail-notice">{notice}</p>}

        {view === 'main' && (
          <>
            {(statusActions.length > 0 || detail.status !== 'superseded') && (
              <div className="detail-actions">
                {statusActions.map(({ key, label, primary, onClick }) => (
                  <button
                    key={key}
                    type="button"
                    className={`btn sm${primary ? '' : ' ghost'}`}
                    disabled={busy}
                    onClick={onClick}
                  >
                    {label}
                  </button>
                ))}
                {detail.status !== 'superseded' && (
                  <button
                    type="button"
                    className="btn ghost sm"
                    disabled={busy}
                    onClick={() => setEditing(true)}
                  >
                    <Pencil aria-hidden="true" />
                    编辑
                  </button>
                )}
              </div>
            )}
            {detail.status === 'superseded' && (
              <p className="block-empty">已被新事件接替，这里只读。</p>
            )}
          </>
        )}

        {view === 'missed' && (
          <MissedForm
            busy={busy}
            onCancel={() => setView('main')}
            onSubmit={(reason) => void applyStatus('missed', reason)}
          />
        )}

        {view === 'postpone' && (
          <PostponeForm
            busy={busy}
            onCancel={() => setView('main')}
            onSubmit={(draft) => void applyPostpone(draft)}
          />
        )}

        {view === 'main' && (
          <div className="reminder-block">
            <p className="info-group-title">reminders · 提醒</p>
            {detail.reminders.length === 0 ? (
              <p className="block-empty">还没有提醒。</p>
            ) : (
              <ul className="list">
                {detail.reminders.map((reminder) => (
                  <li key={reminder.id} className="reminder-row">
                    <label className="check-inline reminder-toggle">
                      <input
                        type="checkbox"
                        checked={reminder.enabled}
                        onChange={() => void onToggleReminder(reminder)}
                        disabled={busy}
                      />
                      <span>
                        {OFFSET_KIND_LABELS[reminder.offset_kind]}
                        <span className="sep"> · </span>
                        <span>{shortDateTime(reminder.remind_at)}</span>
                      </span>
                    </label>
                    <button
                      type="button"
                      className="icon-btn compact"
                      aria-label="删除提醒"
                      disabled={busy}
                      onClick={() => void onDeleteReminder(reminder)}
                    >
                      <X aria-hidden="true" />
                    </button>
                  </li>
                ))}
              </ul>
            )}
            {/* Superseded events are read-only — no new reminders either
                (the scheduler only fires for planned events anyway). */}
            {detail.status !== 'superseded' && (
              <ReminderAdd
                busy={busy}
                fuzzy={detail.time_mode === 'fuzzy'}
                onAdd={(kind, remindAt) => void addReminder(kind, remindAt)}
              />
            )}
          </div>
        )}
      </div>

      {editing && (
        <EventFormDialog
          mode="edit"
          initial={detail}
          onClose={() => setEditing(false)}
          onDone={(next) => {
            setEditing(false);
            setDetail(next);
            setNotice(null);
            onChanged();
          }}
          onConflict={async (current) => {
            setNotice(CONFLICT_NOTICE);
            if (current) setDetail(current);
            else if (!(await reload())) {
              throw new Error('服务器版本刷新失败');
            }
          }}
        />
      )}
    </Modal>
  );
}

/* ---------------- inline sub-forms ---------------- */

function MissedForm({
  busy,
  onCancel,
  onSubmit,
}: {
  busy: boolean;
  onCancel: () => void;
  onSubmit: (reason: string) => void;
}) {
  const [reason, setReason] = useState('');
  return (
    <form
      className="dialog-form subview"
      onSubmit={(e: FormEvent<HTMLFormElement>) => {
        e.preventDefault();
        onSubmit(reason.trim());
      }}
    >
      <div className="field">
        <label className="field-label" htmlFor="ed-missed-reason">
          错过原因（可留空）
        </label>
        <input
          id="ed-missed-reason"
          type="text"
          className="input"
          value={reason}
          onChange={(e) => setReason(e.target.value)}
          autoComplete="off"
          disabled={busy}
        />
      </div>
      <div className="modal-actions">
        <button type="button" className="btn ghost" onClick={onCancel} disabled={busy}>
          返回
        </button>
        <button type="submit" className="btn" disabled={busy}>
          {busy ? '记录中' : '记录错过'}
        </button>
      </div>
    </form>
  );
}

function PostponeForm({
  busy,
  onCancel,
  onSubmit,
}: {
  busy: boolean;
  onCancel: () => void;
  onSubmit: (draft: TimeDraft) => void;
}) {
  const [draft, setDraft] = useState<TimeDraft>(emptyTimeDraft);
  const ready = timePayloadFromDraft(draft) !== null;
  return (
    <form
      className="dialog-form subview"
      onSubmit={(e: FormEvent<HTMLFormElement>) => {
        e.preventDefault();
        if (ready) onSubmit(draft);
      }}
    >
      <p className="dialog-text">原事件会记为「已顺延」，并生成一个指向新时间的新事件。</p>
      <TimeFields idPrefix="ed-pp" draft={draft} onChange={setDraft} disabled={busy} />
      <div className="modal-actions">
        <button type="button" className="btn ghost" onClick={onCancel} disabled={busy}>
          返回
        </button>
        <button type="submit" className="btn" disabled={busy || !ready}>
          {busy ? '顺延中' : '顺延'}
        </button>
      </div>
    </form>
  );
}

function ReminderAdd({
  busy,
  fuzzy,
  onAdd,
}: {
  busy: boolean;
  fuzzy: boolean;
  onAdd: (kind: OffsetKind, remindAt?: string) => void;
}) {
  const [customDraft, setCustomDraft] = useState('');

  function addCustom() {
    const remindAt = localInputToUtcZ(customDraft);
    if (!remindAt) return;
    setCustomDraft('');
    onAdd('custom', remindAt);
  }

  return (
    <div className="reminder-add">
      <div className="chip-row">
        {PRESET_OFFSET_OPTIONS.map((kind) => (
          <button
            key={kind}
            type="button"
            className="filter-chip"
            disabled={busy || fuzzy}
            onClick={() => onAdd(kind)}
          >
            <Plus aria-hidden="true" width={13} height={13} />
            {OFFSET_KIND_LABELS[kind]}
          </button>
        ))}
      </div>
      {fuzzy && (
        <p className="field-hint">模糊时间没有确定时刻，预设提醒不可用；可加自定义时间。</p>
      )}
      <div className="check-add">
        <input
          type="datetime-local"
          className="input"
          aria-label="自定义提醒时间"
          value={customDraft}
          onChange={(e) => setCustomDraft(e.target.value)}
          disabled={busy}
        />
        <button
          type="button"
          className="btn ghost sm"
          onClick={addCustom}
          disabled={busy || !customDraft}
        >
          <Plus aria-hidden="true" />
          添加
        </button>
      </div>
    </div>
  );
}

export default EventDetailDialog;
