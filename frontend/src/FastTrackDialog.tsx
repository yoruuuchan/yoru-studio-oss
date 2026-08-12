import { useEffect, useRef, useState } from 'react';
import type { FormEvent } from 'react';
import { CalendarClock } from 'lucide-react';
import Modal, { OptionRow } from './Modal';
import { describeError } from './errors';
import { fastTrackCreate, fastTrackInboxItem, listProjects } from './projectsApi';
import type {
  FastTrackDeadlinePayload,
  FastTrackResponse,
  ProjectListItem,
  SubLifecycle,
  SubType,
} from './projectsApi';
import {
  MOTHER_LIFECYCLE_LABELS,
  SUB_LIFECYCLE_LABELS,
  SUB_TYPE_LABELS,
  SUB_TYPE_OPTIONS,
} from './labels';
import { localInputToUtcZ } from './dateUtils';

// States offered right after creation. "已完成" exists for migrating past
// work in (PRD 9.6); abandoned/archived are not creation states.
const AFTER_STATES: SubLifecycle[] = ['active', 'candidate', 'paused', 'completed'];

interface FastTrackDialogProps {
  // 'inbox': converting a pending inbox item — the parent shows a calm
  // stay-here toast afterwards. 'standalone': the projects-page 快速创建
  // entry, which adds the continuous-capture checkbox.
  mode: 'inbox' | 'standalone';
  inboxItemId?: number;
  initialName?: string;
  onClose: () => void;
  onDone: (result: FastTrackResponse, continued: boolean) => void;
}

function FastTrackDialog({
  mode,
  inboxItemId,
  initialName,
  onClose,
  onDone,
}: FastTrackDialogProps) {
  const [name, setName] = useState(initialName ?? '');
  const [subType, setSubType] = useState<SubType | ''>('');
  const [mount, setMount] = useState<'new' | 'existing'>('new');
  const [motherId, setMotherId] = useState<number | ''>('');
  const [lifecycle, setLifecycle] = useState<SubLifecycle>('active');
  // Optional deadline fold (PRD 2.6): date required once opened; adding a
  // time upgrades all_day → datetime; 硬截止 auto-creates a d1 reminder.
  const [withDeadline, setWithDeadline] = useState(false);
  const [dlDate, setDlDate] = useState('');
  const [dlTime, setDlTime] = useState('');
  const [dlHard, setDlHard] = useState(false);
  const [continuous, setContinuous] = useState(false);
  const [savedCount, setSavedCount] = useState(0);
  const [savedHadDeadline, setSavedHadDeadline] = useState(false);
  const [mothers, setMothers] = useState<ProjectListItem[] | null>(null);
  const [mothersError, setMothersError] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const nameRef = useRef<HTMLInputElement>(null);

  // Load mother options once per open — only needed for “挂到已有母项目”,
  // but preloading keeps the switch instant.
  useEffect(() => {
    let cancelled = false;
    (async () => {
      try {
        const data = await listProjects();
        if (!cancelled) setMothers(data.items);
      } catch (err) {
        if (!cancelled) setMothersError(describeError(err, '母项目读取失败'));
      }
    })();
    return () => {
      cancelled = true;
    };
  }, []);

  const canSubmit =
    !submitting &&
    name.trim().length > 0 &&
    subType !== '' &&
    (mount === 'new' || motherId !== '') &&
    (!withDeadline || dlDate !== '');

  function buildDeadline(): FastTrackDeadlinePayload | undefined {
    if (!withDeadline || !dlDate) return undefined;
    if (dlTime) {
      const startsAt = localInputToUtcZ(`${dlDate}T${dlTime}`);
      if (startsAt) {
        return { time_mode: 'datetime', starts_at: startsAt, is_hard: dlHard };
      }
    }
    return { time_mode: 'all_day', local_date: dlDate, is_hard: dlHard };
  }

  async function onSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    // canSubmit already guarantees subType !== '' (aliased narrowing).
    if (!canSubmit) return;
    setSubmitting(true);
    setError(null);
    const payload = {
      name: name.trim(),
      sub_type: subType,
      mother_project_id:
        mount === 'existing' && motherId !== '' ? motherId : undefined,
      lifecycle,
      deadline: buildDeadline(),
    };
    try {
      const result =
        mode === 'inbox' && inboxItemId !== undefined
          ? await fastTrackInboxItem(inboxItemId, payload)
          : await fastTrackCreate(payload);
      if (mode === 'standalone' && continuous) {
        setSavedCount((n) => n + 1);
        setSavedHadDeadline(result.deadline_event !== null);
        setName('');
        nameRef.current?.focus();
        onDone(result, true);
      } else {
        onDone(result, false);
      }
    } catch (err) {
      setError(describeError(err, '创建失败'));
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <Modal title={mode === 'inbox' ? '快速通道' : '快速创建'} onClose={onClose}>
      <form className="dialog-form" onSubmit={onSubmit}>
        <div className="field">
          <label className="field-label" htmlFor="ft-name">
            名称
          </label>
          <input
            id="ft-name"
            ref={nameRef}
            type="text"
            className="input"
            placeholder="这次要做的东西"
            value={name}
            onChange={(e) => setName(e.target.value)}
            maxLength={500}
            autoComplete="off"
            disabled={submitting}
          />
        </div>

        <div className="field">
          <label className="field-label" htmlFor="ft-type">
            子项目类型
          </label>
          <select
            id="ft-type"
            className="input"
            value={subType}
            onChange={(e) => setSubType(e.target.value as SubType | '')}
            disabled={submitting}
          >
            <option value="" disabled>
              选择类型
            </option>
            {SUB_TYPE_OPTIONS.map((t) => (
              <option key={t} value={t}>
                {SUB_TYPE_LABELS[t]}
              </option>
            ))}
          </select>
        </div>

        <div className="field">
          <span className="field-label">挂载方式</span>
          <div className="option-list">
            <OptionRow
              selected={mount === 'new'}
              onSelect={() => setMount('new')}
              label="新建最小母项目"
              hint="同名 · 待分类"
              disabled={submitting}
            />
            <OptionRow
              selected={mount === 'existing'}
              onSelect={() => setMount('existing')}
              label="挂到已有母项目"
              disabled={submitting}
            />
          </div>
        </div>

        {mount === 'existing' && (
          <div className="field">
            <label className="field-label" htmlFor="ft-mother">
              母项目
            </label>
            {mothersError ? (
              <p className="composer-error">{mothersError}</p>
            ) : (
              <select
                id="ft-mother"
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
        )}

        <div className="field">
          <label className="field-label" htmlFor="ft-state">
            创建后状态
          </label>
          <select
            id="ft-state"
            className="input"
            value={lifecycle}
            onChange={(e) => setLifecycle(e.target.value as SubLifecycle)}
            disabled={submitting}
          >
            {AFTER_STATES.map((s) => (
              <option key={s} value={s}>
                {SUB_LIFECYCLE_LABELS[s]}
              </option>
            ))}
          </select>
        </div>

        <div className="field">
          <button
            type="button"
            className="btn ghost sm more-toggle"
            onClick={() => setWithDeadline((v) => !v)}
            disabled={submitting}
          >
            <CalendarClock aria-hidden="true" />
            {withDeadline ? '收起截止' : '截止（可选）'}
          </button>
          {withDeadline && (
            <div className="deadline-fold">
              <div className="select-pair">
                <div className="field">
                  <label className="field-label" htmlFor="ft-dl-date">
                    日期
                  </label>
                  <input
                    id="ft-dl-date"
                    type="date"
                    className="input"
                    value={dlDate}
                    onChange={(e) => setDlDate(e.target.value)}
                    disabled={submitting}
                  />
                </div>
                <div className="field">
                  <label className="field-label" htmlFor="ft-dl-time">
                    时间（可留空）
                  </label>
                  <input
                    id="ft-dl-time"
                    type="time"
                    className="input"
                    value={dlTime}
                    onChange={(e) => setDlTime(e.target.value)}
                    disabled={submitting}
                  />
                </div>
              </div>
              <label className="check-inline">
                <input
                  type="checkbox"
                  checked={dlHard}
                  onChange={(e) => setDlHard(e.target.checked)}
                  disabled={submitting}
                />
                <span>硬截止</span>
              </label>
              {dlHard && (
                <p className="field-hint">将自动创建提前 1 天提醒。</p>
              )}
            </div>
          )}
        </div>

        {mode === 'standalone' && (
          <label className="check-inline">
            <input
              type="checkbox"
              checked={continuous}
              onChange={(e) => setContinuous(e.target.checked)}
              disabled={submitting}
            />
            <span>连续录入——保存后不关窗，继续下一条</span>
          </label>
        )}

        {savedCount > 0 && (
          <p className="dialog-note">
            已创建 {savedCount} 条{savedHadDeadline ? '，最近一条已登记截止' : ''}
          </p>
        )}
        {error && <p className="composer-error">{error}</p>}

        <div className="modal-actions">
          <button
            type="button"
            className="btn ghost"
            onClick={onClose}
            disabled={submitting}
          >
            {savedCount > 0 ? '完成' : '取消'}
          </button>
          <button type="submit" className="btn" disabled={!canSubmit}>
            {submitting ? '创建中' : '创建'}
          </button>
        </div>
      </form>
    </Modal>
  );
}

export default FastTrackDialog;
