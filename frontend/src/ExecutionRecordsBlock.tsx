// The 「执行记录」 block — 拍摄日志 — mounted on both the mother detail page
// and the sub detail page (PRD 8.3 / 6.3). It fetches its own list, exactly
// like AttachmentsBlock, and reads oldest-first because it is a production
// diary. Creating asks for one field; everything else is filled in later, in
// the detail dialog, when she is not standing in a field with a camera in her
// hand. Contract source: src/studio/web/execution_record_routes.py +
// src/studio/execution_records.py.

import { useCallback, useEffect, useState } from 'react';
import type { FormEvent } from 'react';
import { Link2, Pencil, Plus, Trash2, Unlink } from 'lucide-react';
import Modal, { OptionRow } from './Modal';
import LoadErrorRetry from './LoadErrorRetry';
import { CONFLICT_NOTICE, describeError, isConflict } from './errors';
import {
  createExecutionRecord,
  deleteExecutionRecord,
  getExecutionRecord,
  linkRecordEvent,
  listExecutionRecords,
  patchExecutionRecord,
  unlinkRecordEvent,
} from './executionRecordsApi';
import type {
  ExecutionRecord,
  ExecutionRecordOwner,
  ExecutionRecordPatchPayload,
} from './executionRecordsApi';
import {
  RECORD_FIELD_LABELS,
  RECORD_READ_ORDER,
  RECORD_RESOURCE_FIELDS,
  RECORD_TEXT_FIELDS,
  RECORD_TYPE_SUGGESTIONS,
  RESULT_EMPTY_LABEL,
  RESULT_LABELS,
  RESULT_OPTIONS,
  recordTypeLabel,
  resultBadgeClass,
} from './executionRecordLabels';
import type { RecordTextField } from './executionRecordLabels';
import { listEvents } from './scheduleApi';
import type { ScheduleEvent } from './scheduleApi';
import {
  eventTimeLabel,
  localDateStr,
  localInputToUtcZ,
  shortDateTime,
  utcZToLocalInput,
} from './dateUtils';
import { EVENT_TYPE_LABELS } from './scheduleLabels';

// A record's owner is XOR-constrained server-side, so one non-null column
// decides it. The event picker needs it to list the right pool.
function recordOwner(record: ExecutionRecord): ExecutionRecordOwner {
  return record.mother_project_id !== null
    ? { kind: 'mother', id: record.mother_project_id }
    : { kind: 'sub', id: record.sub_project_id as number };
}

interface Props {
  owner: ExecutionRecordOwner;
}

function ExecutionRecordsBlock({ owner }: Props) {
  // null = still loading, [] = genuinely empty. The two read differently.
  const [items, setItems] = useState<ExecutionRecord[] | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [creating, setCreating] = useState(false);
  const [openId, setOpenId] = useState<number | null>(null);

  const reload = useCallback(async () => {
    try {
      const result = await listExecutionRecords(owner);
      setItems(result.items);
      setLoadError(null);
    } catch (err) {
      setLoadError(describeError(err, '读取失败'));
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [owner.kind, owner.id]);

  useEffect(() => {
    setItems(null);
    void reload();
  }, [reload]);

  return (
    <section className="block">
      <header className="block-head">
        <p className="eyebrow">execution records · 执行记录</p>
        <button type="button" className="btn ghost sm" onClick={() => setCreating(true)}>
          <Plus aria-hidden="true" />
          记一次执行
        </button>
      </header>

      {loadError && <LoadErrorRetry message={loadError} onRetry={() => void reload()} />}

      {items === null ? (
        !loadError && <p className="block-loading">读取中</p>
      ) : items.length === 0 ? (
        <p className="block-empty">还没有执行记录——每次真的动手了，回来记一笔。</p>
      ) : (
        <ul className="list">
          {items.map((record) => (
            <RecordRow
              key={record.id}
              record={record}
              onOpen={() => setOpenId(record.id)}
            />
          ))}
        </ul>
      )}

      {creating && (
        <CreateRecordDialog
          owner={owner}
          onClose={() => setCreating(false)}
          onDone={() => {
            setCreating(false);
            void reload();
          }}
        />
      )}

      {openId !== null && (
        <RecordDetailDialog
          recordId={openId}
          onClose={() => setOpenId(null)}
          onChanged={() => void reload()}
          onDeleted={() => {
            setOpenId(null);
            void reload();
          }}
        />
      )}
    </section>
  );
}

/* ---------------- row ---------------- */

function RecordRow({
  record,
  onOpen,
}: {
  record: ExecutionRecord;
  onOpen: () => void;
}) {
  const linked = record.linked_events.length;
  return (
    <li className="list-row">
      <button type="button" className="sub-open" onClick={onOpen}>
        <span className="list-row-title">
          {record.title ?? recordTypeLabel(record.record_type)}
        </span>
        <span className="list-row-sub sub-meta">
          <span className="badge">{recordTypeLabel(record.record_type)}</span>
          {record.result && (
            <span className={resultBadgeClass(record.result)}>
              {RESULT_LABELS[record.result]}
            </span>
          )}
          {record.actual_at && (
            <>
              <span className="sep">·</span>
              {/* Date only on the row; the full instant lives in the dialog. */}
              <span>{localDateStr(new Date(record.actual_at))}</span>
            </>
          )}
          {linked > 0 && (
            <>
              <span className="sep">·</span>
              <span>关联日程 {linked}</span>
            </>
          )}
        </span>
      </button>
    </li>
  );
}

/* ---------------- 类型 control (create + edit share it) ---------------- */

function RecordTypeField({
  id,
  value,
  disabled,
  onChange,
}: {
  id: string;
  value: string;
  disabled: boolean;
  onChange: (next: string) => void;
}) {
  return (
    <div className="field">
      <label className="field-label" htmlFor={id}>
        {RECORD_FIELD_LABELS.record_type}
      </label>
      {/* Shortcuts, not an enum: the input below still takes anything. */}
      <div className="chip-row er-type-chips">
        {RECORD_TYPE_SUGGESTIONS.map((suggestion) => (
          <button
            key={suggestion}
            type="button"
            className={`filter-chip${value === suggestion ? ' on' : ''}`}
            aria-pressed={value === suggestion}
            disabled={disabled}
            onClick={() => onChange(suggestion)}
          >
            {suggestion}
          </button>
        ))}
      </div>
      <input
        id={id}
        type="text"
        className="input"
        value={value}
        onChange={(e) => onChange(e.target.value)}
        maxLength={100}
        autoComplete="off"
        disabled={disabled}
      />
    </div>
  );
}

/* ---------------- create ---------------- */

function CreateRecordDialog({
  owner,
  onClose,
  onDone,
}: {
  owner: ExecutionRecordOwner;
  onClose: () => void;
  onDone: () => void;
}) {
  const [recordType, setRecordType] = useState('');
  const [title, setTitle] = useState('');
  const [plannedNote, setPlannedNote] = useState('');
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const canSubmit = !submitting && recordType.trim().length > 0;

  async function onSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!canSubmit) return;
    setSubmitting(true);
    setError(null);
    try {
      await createExecutionRecord(owner, {
        record_type: recordType.trim(),
        title: title.trim() || undefined,
        planned_note: plannedNote.trim() || undefined,
      });
      onDone();
    } catch (err) {
      setError(describeError(err, '记录失败'));
      setSubmitting(false);
    }
  }

  return (
    <Modal title="记一次执行" onClose={onClose}>
      <form className="dialog-form" onSubmit={onSubmit}>
        <RecordTypeField
          id="er-create-type"
          value={recordType}
          disabled={submitting}
          onChange={setRecordType}
        />
        <div className="field">
          <label className="field-label" htmlFor="er-create-title">
            {RECORD_FIELD_LABELS.title}（可留空）
          </label>
          <input
            id="er-create-title"
            type="text"
            className="input"
            value={title}
            onChange={(e) => setTitle(e.target.value)}
            maxLength={500}
            autoComplete="off"
            disabled={submitting}
          />
        </div>
        <div className="field">
          <label className="field-label" htmlFor="er-create-planned">
            {RECORD_FIELD_LABELS.planned_note}（可留空）
          </label>
          <input
            id="er-create-planned"
            type="text"
            className="input"
            value={plannedNote}
            onChange={(e) => setPlannedNote(e.target.value)}
            autoComplete="off"
            disabled={submitting}
          />
          <p className="field-hint">
            什么时候打算做，写得含糊也行（"下周末"）。精确的计划请建一条日程事件。
          </p>
        </div>
        {error && <p className="composer-error">{error}</p>}
        <div className="modal-actions">
          <button type="button" className="btn ghost" onClick={onClose} disabled={submitting}>
            取消
          </button>
          <button type="submit" className="btn" disabled={!canSubmit}>
            {submitting ? '记录中' : '记录'}
          </button>
        </div>
      </form>
    </Modal>
  );
}

/* ---------------- detail / edit ---------------- */

type View = 'main' | 'edit' | 'delete';

function RecordDetailDialog({
  recordId,
  onClose,
  onChanged,
  onDeleted,
}: {
  recordId: number;
  onClose: () => void;
  onChanged: () => void;
  onDeleted: () => void;
}) {
  const [detail, setDetail] = useState<ExecutionRecord | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [view, setView] = useState<View>('main');
  const [busy, setBusy] = useState(false);
  const [picking, setPicking] = useState(false);

  const reload = useCallback(async () => {
    try {
      const data = await getExecutionRecord(recordId);
      setDetail(data);
      setLoadError(null);
    } catch (err) {
      setLoadError(describeError(err, '读取失败'));
    }
  }, [recordId]);

  useEffect(() => {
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

  async function onDelete() {
    if (!detail || busy) return;
    setBusy(true);
    try {
      await deleteExecutionRecord(detail.id, detail.revision);
      onDeleted();
    } catch (err) {
      setView('main');
      onMutationError(err, '删除失败');
    } finally {
      setBusy(false);
    }
  }

  // link / unlink never bump the record revision, so merging the returned
  // list into the open detail is safe.
  async function onLink(eventId: number) {
    if (!detail || busy) return;
    setBusy(true);
    try {
      const result = await linkRecordEvent(detail.id, eventId);
      setDetail({ ...detail, linked_events: result.linked_events });
      setPicking(false);
      setNotice(null);
      onChanged();
    } catch (err) {
      setPicking(false);
      onMutationError(err, '关联失败');
    } finally {
      setBusy(false);
    }
  }

  async function onUnlink(eventId: number) {
    if (!detail || busy) return;
    setBusy(true);
    try {
      const result = await unlinkRecordEvent(detail.id, eventId);
      setDetail({ ...detail, linked_events: result.linked_events });
      setNotice(null);
      onChanged();
    } catch (err) {
      onMutationError(err, '取消关联失败');
    } finally {
      setBusy(false);
    }
  }

  if (detail === null) {
    return (
      <Modal title="执行记录" onClose={onClose}>
        {loadError ? (
          <LoadErrorRetry message={loadError} onRetry={() => void reload()} />
        ) : (
          <p className="block-loading">读取中</p>
        )}
      </Modal>
    );
  }

  const infoRows = RECORD_READ_ORDER.filter((key) => detail[key]).map((key) => ({
    key,
    label: RECORD_FIELD_LABELS[key],
    value: detail[key] as string,
  }));
  const linkedIds = new Set(detail.linked_events.map((ev) => ev.id));

  return (
    <Modal title="执行记录" onClose={onClose}>
      <div className="event-detail">
        <header className="detail-head">
          <h3 className="detail-title">
            {detail.title ?? recordTypeLabel(detail.record_type)}
          </h3>
          <div className="detail-status">
            <span className="badge">{recordTypeLabel(detail.record_type)}</span>
            {detail.result && (
              <span className={resultBadgeClass(detail.result)}>
                {RESULT_LABELS[detail.result]}
              </span>
            )}
            {detail.actual_at && (
              <>
                <span className="sep">·</span>
                <span>{shortDateTime(detail.actual_at)}</span>
              </>
            )}
          </div>
        </header>

        {infoRows.length > 0 && view === 'main' && (
          <dl className="info-list">
            {infoRows.map(({ key, label, value }) => (
              <div className="info-item" key={key}>
                <dt className="info-label">{label}</dt>
                <dd className="info-value">{value}</dd>
              </div>
            ))}
          </dl>
        )}

        {notice && <p className="detail-notice">{notice}</p>}
        {loadError && (
          <LoadErrorRetry message={loadError} onRetry={() => void reload()} />
        )}

        {view === 'main' && (
          <div className="detail-actions">
            <button
              type="button"
              className="btn ghost sm"
              disabled={busy}
              onClick={() => setView('edit')}
            >
              <Pencil aria-hidden="true" />
              编辑
            </button>
          </div>
        )}

        {view === 'edit' && (
          <RecordEditForm
            detail={detail}
            onCancel={() => setView('main')}
            onSaved={(next) => {
              setDetail(next);
              setView('main');
              setNotice(null);
              onChanged();
            }}
            onConflict={() => {
              // Stay in edit view so her half-typed fields survive; the
              // refetch just updates detail.revision for the next submit.
              setNotice(CONFLICT_NOTICE);
              void reload();
            }}
          />
        )}

        {view === 'main' && (
          <div className="reminder-block">
            <p className="info-group-title">linked events · 关联日程</p>
            {detail.linked_events.length === 0 ? (
              <p className="block-empty">还没有关联的日程事件。</p>
            ) : (
              <ul className="list">
                {detail.linked_events.map((ev) => (
                  <li key={ev.id} className="list-row upcoming-row">
                    <div className="list-row-body">
                      <span className="list-row-title">{ev.title}</span>
                      <span className="list-row-sub">
                        {EVENT_TYPE_LABELS[ev.event_type]}
                        <span className="sep"> · </span>
                        {eventTimeLabel(ev)}
                      </span>
                    </div>
                    <button
                      type="button"
                      className="icon-btn compact"
                      aria-label="取消关联"
                      disabled={busy}
                      onClick={() => void onUnlink(ev.id)}
                    >
                      <Unlink aria-hidden="true" />
                    </button>
                  </li>
                ))}
              </ul>
            )}
            <div className="block-footer">
              <button
                type="button"
                className="btn ghost sm"
                disabled={busy}
                onClick={() => setPicking(true)}
              >
                <Link2 aria-hidden="true" />
                关联日程事件
              </button>
            </div>
          </div>
        )}

        {view === 'main' && (
          <div className="detail-actions er-danger-row">
            <button
              type="button"
              className="btn danger"
              disabled={busy}
              onClick={() => setView('delete')}
            >
              <Trash2 aria-hidden="true" />
              删除
            </button>
          </div>
        )}

        {view === 'delete' && (
          <div className="subview">
            <p className="dialog-text">
              删除后不能恢复，执行记录没有回收站。确定删除？
            </p>
            <div className="modal-actions">
              <button
                type="button"
                className="btn ghost"
                disabled={busy}
                onClick={() => setView('main')}
              >
                取消
              </button>
              <button
                type="button"
                className="btn danger"
                disabled={busy}
                onClick={() => void onDelete()}
              >
                {busy ? '删除中' : '删除'}
              </button>
            </div>
          </div>
        )}
      </div>

      {picking && (
        <EventPickerDialog
          owner={recordOwner(detail)}
          linkedIds={linkedIds}
          busy={busy}
          onClose={() => setPicking(false)}
          onPick={(eventId) => void onLink(eventId)}
        />
      )}
    </Modal>
  );
}

/* ---------------- edit form ---------------- */

function RecordEditForm({
  detail,
  onCancel,
  onSaved,
  onConflict,
}: {
  detail: ExecutionRecord;
  onCancel: () => void;
  onSaved: (next: ExecutionRecord) => void;
  onConflict: () => void;
}) {
  const [recordType, setRecordType] = useState(detail.record_type);
  const [actualAt, setActualAt] = useState(() =>
    detail.actual_at ? utcZToLocalInput(detail.actual_at) : '',
  );
  // '' is the cleared state the backend turns back into NULL.
  const [result, setResult] = useState<string>(detail.result ?? '');
  const [values, setValues] = useState<Record<RecordTextField, string>>(() => {
    const init = {} as Record<RecordTextField, string>;
    for (const key of RECORD_TEXT_FIELDS) init[key] = detail[key] ?? '';
    return init;
  });
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  // Empty clears actual_at; a non-empty value must convert to a UTC instant.
  const actualAtValid = actualAt === '' || localInputToUtcZ(actualAt) !== null;
  const canSubmit = !submitting && recordType.trim().length > 0 && actualAtValid;

  function setValue(key: RecordTextField, value: string) {
    setValues((prev) => ({ ...prev, [key]: value }));
  }

  async function onSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!canSubmit) return;
    setSubmitting(true);
    setError(null);
    try {
      // Full-form semantics: send every field; empty string clears to NULL.
      const payload: ExecutionRecordPatchPayload = {
        revision: detail.revision,
        record_type: recordType.trim(),
        actual_at: actualAt ? (localInputToUtcZ(actualAt) as string) : '',
        result,
      };
      for (const key of RECORD_TEXT_FIELDS) {
        payload[key] = values[key].trim();
      }
      onSaved(await patchExecutionRecord(detail.id, payload));
    } catch (err) {
      if (isConflict(err)) {
        onConflict();
        return;
      }
      setError(describeError(err, '保存失败'));
      setSubmitting(false);
    }
  }

  const textField = (key: RecordTextField, kind: 'input' | 'textarea') => (
    <div className="field" key={key}>
      <label className="field-label" htmlFor={`er-edit-${key}`}>
        {RECORD_FIELD_LABELS[key]}
      </label>
      {kind === 'textarea' ? (
        <textarea
          id={`er-edit-${key}`}
          className="input textarea"
          rows={2}
          value={values[key]}
          onChange={(e) => setValue(key, e.target.value)}
          disabled={submitting}
        />
      ) : (
        <input
          id={`er-edit-${key}`}
          type="text"
          className="input"
          value={values[key]}
          onChange={(e) => setValue(key, e.target.value)}
          maxLength={key === 'title' ? 500 : undefined}
          autoComplete="off"
          disabled={submitting}
        />
      )}
    </div>
  );

  return (
    <form className="dialog-form subview" onSubmit={onSubmit}>
      {/* 基本 */}
      <RecordTypeField
        id="er-edit-record_type"
        value={recordType}
        disabled={submitting}
        onChange={setRecordType}
      />
      {textField('title', 'input')}

      {/* 时间 */}
      {textField('planned_note', 'input')}
      <div className="field">
        <label className="field-label" htmlFor="er-edit-actual_at">
          {RECORD_FIELD_LABELS.actual_at}（留空即清除）
        </label>
        <input
          id="er-edit-actual_at"
          type="datetime-local"
          className="input"
          value={actualAt}
          onChange={(e) => setActualAt(e.target.value)}
          disabled={submitting}
        />
      </div>

      {/* 结果 */}
      <div className="field">
        <span className="field-label">{RECORD_FIELD_LABELS.result}</span>
        <div className="option-list">
          <OptionRow
            selected={result === ''}
            onSelect={() => setResult('')}
            label={RESULT_EMPTY_LABEL}
            disabled={submitting}
          />
          {RESULT_OPTIONS.map((option) => (
            <OptionRow
              key={option}
              selected={result === option}
              onSelect={() => setResult(option)}
              label={RESULT_LABELS[option]}
              disabled={submitting}
            />
          ))}
        </div>
      </div>
      {textField('actual_note', 'textarea')}

      {/* 资源与环境 — no collapse widget exists in the system, so they sit in
          the scroll and the group title says out loud that skipping is fine. */}
      <p className="info-group-title">资源与环境（都可留空）</p>
      <div className="er-compact">
        {RECORD_RESOURCE_FIELDS.map((key) => textField(key, 'input'))}
      </div>

      {/* 问题与下一步 */}
      {textField('problems_next', 'textarea')}

      {error && <p className="composer-error">{error}</p>}
      <div className="modal-actions">
        <button type="button" className="btn ghost" onClick={onCancel} disabled={submitting}>
          取消
        </button>
        <button type="submit" className="btn" disabled={!canSubmit}>
          {submitting ? '保存中' : '保存'}
        </button>
      </div>
    </form>
  );
}

/* ---------------- event picker ---------------- */

// The owner's own events only. The backend answers 400 on a cross-owner link,
// and the list endpoint's owner filter is exactly that rule (events are
// mother-XOR-sub owned), so the pool it returns is already the legal one.
function EventPickerDialog({
  owner,
  linkedIds,
  busy,
  onClose,
  onPick,
}: {
  owner: ExecutionRecordOwner;
  linkedIds: Set<number>;
  busy: boolean;
  onClose: () => void;
  onPick: (eventId: number) => void;
}) {
  const [events, setEvents] = useState<ScheduleEvent[] | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);

  const reload = useCallback(async () => {
    try {
      const result = await listEvents(
        owner.kind === 'mother'
          ? { mother_project_id: owner.id }
          : { sub_project_id: owner.id },
      );
      setEvents(result.items);
      setLoadError(null);
    } catch (err) {
      setLoadError(describeError(err, '事件读取失败'));
    }
  }, [owner.kind, owner.id]);

  useEffect(() => {
    void reload();
  }, [reload]);

  const candidates = (events ?? []).filter((ev) => !linkedIds.has(ev.id));

  return (
    <Modal title="关联日程事件" onClose={onClose}>
      {events === null ? (
        loadError ? (
          <LoadErrorRetry message={loadError} onRetry={() => void reload()} />
        ) : (
          <p className="block-loading">读取中</p>
        )
      ) : candidates.length === 0 ? (
        <p className="block-empty">没有可关联的日程事件。</p>
      ) : (
        <div className="option-list">
          {candidates.map((ev) => (
            <button
              key={ev.id}
              type="button"
              className="option-row er-pick-row"
              disabled={busy}
              onClick={() => onPick(ev.id)}
            >
              <span className="option-label">{ev.title}</span>
              <span className="option-hint">
                {EVENT_TYPE_LABELS[ev.event_type]}
                <span className="sep"> · </span>
                {eventTimeLabel(ev)}
              </span>
            </button>
          ))}
        </div>
      )}
      <div className="modal-actions">
        <button type="button" className="btn ghost" onClick={onClose} disabled={busy}>
          取消
        </button>
      </div>
    </Modal>
  );
}

export default ExecutionRecordsBlock;
