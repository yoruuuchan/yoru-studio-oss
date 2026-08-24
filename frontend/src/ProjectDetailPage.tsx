import { useCallback, useEffect, useState } from 'react';
import type { FormEvent } from 'react';
import {
  ChevronDown,
  ChevronLeft,
  ChevronUp,
  Copy,
  Pencil,
  Play,
  Plus,
  Trash2,
} from 'lucide-react';
import { navigate } from './router';
import {
  CONFLICT_NOTICE,
  conflictCurrent,
  describeError,
  isConflict,
  isRevisionConflict,
  rebaseOrderedIds,
} from './errors';
import AttachmentsBlock from './AttachmentsBlock';
import ExecutionRecordsBlock from './ExecutionRecordsBlock';
import LinkedText from './LinkedText';
import LoadErrorRetry from './LoadErrorRetry';
import Modal, { OptionRow } from './Modal';
import ProjectScheduleBlock from './ProjectScheduleBlock';
import ProjectViewTabs from './ProjectViewTabs';
import {
  changeProjectLifecycle,
  changeSubLifecycle,
  copyProject,
  createSubProject,
  deleteProject,
  getProject,
  patchProject,
  reorderSubProjects,
} from './projectsApi';
import type {
  Category,
  EndReason,
  MotherLifecycle,
  ProjectDetail,
  ProjectPatchPayload,
  SubSummary,
  SubType,
} from './projectsApi';
import {
  ALL_CATEGORIES,
  CATEGORY_LABELS,
  CONTENT_COLUMN_LABELS,
  CONTENT_COLUMN_OPTIONS,
  END_REASON_LABELS,
  END_REASON_OPTIONS,
  MOTHER_BASIC_DEFS,
  MOTHER_DOT_VARS,
  MOTHER_FACT_DEFS,
  MOTHER_FIELD_DEFS,
  MOTHER_LIFECYCLE_LABELS,
  SUB_DOT_VARS,
  SUB_LIFECYCLE_LABELS,
  SUB_TYPE_LABELS,
  SUB_TYPE_OPTIONS,
  contentColumnLabel,
} from './labels';
import {
  mergedPublishBadgeClass,
  mergedPublishLabel,
} from './platformVersionLabels';
import { timeAgo } from './timeAgo';

type DialogKind = 'end' | 'pause' | 'archive' | 'edit' | 'addSub' | 'delete' | null;

interface Props {
  motherId: number;
}

function ProjectDetailPage({ motherId }: Props) {
  const [detail, setDetail] = useState<ProjectDetail | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [dialog, setDialog] = useState<DialogKind>(null);
  const [busy, setBusy] = useState(false);
  const [subOrderConflict, setSubOrderConflict] = useState<{
    desired: number[];
    server: number[];
  } | null>(null);

  const reload = useCallback(async () => {
    try {
      const data = await getProject(motherId);
      setDetail(data);
      setLoadError(null);
      return true;
    } catch (err) {
      setLoadError(describeError(err, '读取失败'));
      return false;
    }
  }, [motherId]);

  useEffect(() => {
    setDetail(null);
    setNotice(null);
    setDialog(null);
    window.scrollTo(0, 0);
    void reload();
  }, [reload]);

  // Shared 409 pattern: a calm line + refetch, never a blocking dialog.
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

  const onConflictInDialog = useCallback(async () => {
    setNotice(CONFLICT_NOTICE);
    await reload();
  }, [reload]);

  // Direct (no-dialog) lifecycle moves: 开始推进 / 继续推进 / 重新推进.
  async function applyDirect(lifecycle: MotherLifecycle) {
    if (!detail || busy) return;
    setBusy(true);
    try {
      const next = await changeProjectLifecycle(detail.id, {
        revision: detail.revision,
        lifecycle,
      });
      setDetail(next);
      setNotice(null);
    } catch (err) {
      onMutationError(err, '状态更新失败');
    } finally {
      setBusy(false);
    }
  }

  // A lifecycle response landed from a dialog: adopt it and surface the
  // PRD 4.1 soft warning when active subs remain (never blocks).
  function onLifecycleDone(next: ProjectDetail) {
    setDetail(next);
    setDialog(null);
    if (
      (next.lifecycle === 'paused' || next.lifecycle === 'ended') &&
      (next.active_subs ?? 0) > 0
    ) {
      setNotice(`还有 ${next.active_subs} 个活跃子项目。`);
    } else {
      setNotice(null);
    }
  }

  async function startSub(sub: SubSummary) {
    if (!detail || busy) return;
    setBusy(true);
    try {
      const next = await changeSubLifecycle(sub.id, {
        revision: sub.revision,
        lifecycle: 'active',
      });
      if (detail.lifecycle === 'unsorted' && next.mother_lifecycle === 'active') {
        setNotice('子项目已启动，母项目随之开始推进。');
      } else {
        setNotice(null);
      }
      await reload();
    } catch (err) {
      onMutationError(err, '启动失败');
    } finally {
      setBusy(false);
    }
  }

  async function moveSub(index: number, delta: -1 | 1) {
    if (!detail || busy) return;
    const target = index + delta;
    if (target < 0 || target >= detail.subs.length) return;
    const expected = detail.subs.map((s) => s.id);
    const ids = [...expected];
    [ids[index], ids[target]] = [ids[target], ids[index]];
    const byId = new Map(detail.subs.map((sub) => [sub.id, sub]));
    const previous = detail;
    setDetail({ ...detail, subs: ids.map((id) => byId.get(id) as SubSummary) });
    setSubOrderConflict(null);
    setBusy(true);
    try {
      await reorderSubProjects(detail.id, ids, expected);
      await reload();
    } catch (err) {
      const current = conflictCurrent<{ ordered_ids: number[] }>(err);
      if (current) {
        setSubOrderConflict({
          desired: rebaseOrderedIds(ids, current.ordered_ids),
          server: current.ordered_ids,
        });
        setNotice(CONFLICT_NOTICE);
      } else {
        setDetail(previous);
        onMutationError(err, '排序失败');
      }
    } finally {
      setBusy(false);
    }
  }

  async function retrySubOrder() {
    if (!detail || !subOrderConflict || busy) return;
    setBusy(true);
    try {
      await reorderSubProjects(
        detail.id,
        subOrderConflict.desired,
        subOrderConflict.server,
      );
      setSubOrderConflict(null);
      setNotice(null);
      await reload();
    } catch (err) {
      const current = conflictCurrent<{ ordered_ids: number[] }>(err);
      if (current) {
        setSubOrderConflict((value) =>
          value
            ? {
                desired: rebaseOrderedIds(value.desired, current.ordered_ids),
                server: current.ordered_ids,
              }
            : value,
        );
        setNotice(CONFLICT_NOTICE);
      } else {
        onMutationError(err, '排序失败');
      }
    } finally {
      setBusy(false);
    }
  }

  async function adoptServerSubOrder() {
    setSubOrderConflict(null);
    setNotice(null);
    await reload();
  }

  async function onCopy() {
    if (!detail || busy) return;
    setBusy(true);
    try {
      const copy = await copyProject(detail.id);
      navigate(`#/projects/${copy.id}`);
    } catch (err) {
      onMutationError(err, '复制失败');
    } finally {
      setBusy(false);
    }
  }

  if (detail === null) {
    return (
      <>
        <button
          type="button"
          className="btn link back-link"
          onClick={() => navigate('#/projects')}
        >
          <ChevronLeft aria-hidden="true" width={14} height={14} />
          返回项目列表
        </button>
        {loadError ? (
          <LoadErrorRetry message={loadError} onRetry={() => void reload()} />
        ) : (
          <p className="block-loading">读取中</p>
        )}
      </>
    );
  }

  // Status actions per current lifecycle (PRD 4 state machine, UI side).
  const actions: { key: string; label: string; primary?: boolean; onClick: () => void }[] =
    detail.lifecycle === 'unsorted'
      ? [
          { key: 'start', label: '开始推进', primary: true, onClick: () => void applyDirect('active') },
          { key: 'pause', label: '暂停', onClick: () => setDialog('pause') },
          { key: 'end', label: '结束', onClick: () => setDialog('end') },
        ]
      : detail.lifecycle === 'active'
        ? [
            { key: 'pause', label: '暂停', onClick: () => setDialog('pause') },
            { key: 'end', label: '结束', onClick: () => setDialog('end') },
            { key: 'archive', label: '归档', onClick: () => setDialog('archive') },
          ]
        : detail.lifecycle === 'paused'
          ? [
              { key: 'resume', label: '继续推进', primary: true, onClick: () => void applyDirect('active') },
              { key: 'end', label: '结束', onClick: () => setDialog('end') },
              { key: 'archive', label: '归档', onClick: () => setDialog('archive') },
            ]
          : detail.lifecycle === 'ended'
            ? [
                { key: 'restart', label: '重新推进', primary: true, onClick: () => void applyDirect('active') },
                { key: 'archive', label: '归档', onClick: () => setDialog('archive') },
              ]
            : [{ key: 'restart', label: '重新推进', onClick: () => void applyDirect('active') }];

  const basicFilled = MOTHER_BASIC_DEFS.filter(({ key }) => detail[key]);
  const factsFilled = MOTHER_FACT_DEFS.filter(({ key }) => detail[key]);
  const nothingFilled =
    basicFilled.length === 0 && factsFilled.length === 0 && !detail.next_step;

  return (
    <>
      <button
        type="button"
        className="btn link back-link"
        onClick={() => navigate('#/projects')}
      >
        <ChevronLeft aria-hidden="true" width={14} height={14} />
        返回项目列表
      </button>
      <ProjectViewTabs motherId={detail.id} active="details" />

      <section className="block">
        <header className="detail-head">
          <h2 className="detail-title">{detail.name}</h2>
          <div className="detail-status">
            <span
              className="status-dot"
              style={{ background: MOTHER_DOT_VARS[detail.lifecycle] }}
              aria-hidden="true"
            />
            <span>{MOTHER_LIFECYCLE_LABELS[detail.lifecycle]}</span>
            <span className="sep">·</span>
            <span>{CATEGORY_LABELS[detail.category]}</span>
            <span className="sep">·</span>
            <span>更新于 {timeAgo(detail.updated_at)}</span>
          </div>
          {detail.lifecycle === 'paused' &&
            (detail.pause_reason || detail.next_check_at) && (
              <p className="detail-extra">
                {detail.pause_reason && `暂停原因：${detail.pause_reason}`}
                {detail.pause_reason && detail.next_check_at && ' · '}
                {detail.next_check_at && `下次检查：${detail.next_check_at}`}
              </p>
            )}
          {detail.lifecycle === 'ended' && detail.end_reason && (
            <p className="detail-extra">
              结束原因：{END_REASON_LABELS[detail.end_reason]}
              {detail.end_note && ` · ${detail.end_note}`}
            </p>
          )}
        </header>

        <div className="detail-actions">
          {actions.map(({ key, label, primary, onClick }) => (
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
        </div>

        {notice && <p className="detail-notice">{notice}</p>}
        {subOrderConflict && (
          <div className="detail-actions" role="alert">
            <button type="button" className="btn ghost sm" onClick={() => void adoptServerSubOrder()}>
              采用服务器顺序
            </button>
            <button type="button" className="btn sm" disabled={busy} onClick={() => void retrySubOrder()}>
              保留本地顺序并重试
            </button>
          </div>
        )}
      </section>

      <section className="block">
        <header className="block-head">
          <p className="eyebrow">details · 信息</p>
          <button
            type="button"
            className="btn ghost sm"
            onClick={() => setDialog('edit')}
          >
            <Pencil aria-hidden="true" />
            编辑
          </button>
        </header>

        {detail.next_step && (
          <div className="next-step">
            <span className="info-label">下一步</span>
            <p className="info-value">
              <LinkedText text={detail.next_step} />
            </p>
          </div>
        )}

        {basicFilled.length > 0 && (
          <div className="info-group">
            <p className="info-group-title">basics · 基本</p>
            <dl className="info-list">
              {basicFilled.map(({ key, label }) => (
                <div className="info-item" key={key}>
                  <dt className="info-label">{label}</dt>
                  <dd className="info-value">
                    <LinkedText
                      text={
                        key === 'default_column'
                          ? contentColumnLabel(detail[key])
                          : (detail[key] ?? '')
                      }
                    />
                  </dd>
                </div>
              ))}
            </dl>
          </div>
        )}

        {factsFilled.length > 0 && (
          <div className="info-group">
            <p className="info-group-title">shared facts · 共享事实</p>
            <dl className="info-list">
              {factsFilled.map(({ key, label }) => (
                <div className="info-item" key={key}>
                  <dt className="info-label">{label}</dt>
                  <dd className="info-value">
                    <LinkedText text={detail[key] ?? ''} />
                  </dd>
                </div>
              ))}
            </dl>
          </div>
        )}

        {nothingFilled && (
          <p className="block-empty">还没有更多信息——点「编辑」补充。</p>
        )}
      </section>

      {/* 共享素材 sits right after the 共享事实 info block (unit spec). */}
      <AttachmentsBlock mount={{ kind: 'mother', id: detail.id }} />

      <section className="block">
        <header className="block-head">
          <p className="eyebrow">sub projects · 子项目</p>
          <button
            type="button"
            className="btn ghost sm"
            onClick={() => setDialog('addSub')}
          >
            <Plus aria-hidden="true" />
            添加子项目
          </button>
        </header>

        {detail.subs.length === 0 ? (
          <p className="block-empty">还没有子项目——想好第一件产出物再加。</p>
        ) : (
          <ul className="list">
            {detail.subs.map((sub, index) => (
              <li key={sub.id} className="list-row">
                <button
                  type="button"
                  className="sub-open"
                  onClick={() => navigate(`#/projects/${detail.id}/subs/${sub.id}`)}
                >
                  <span className="list-row-title">{sub.name}</span>
                  <span className="sub-meta">
                    <span
                      className="status-dot"
                      style={{ background: SUB_DOT_VARS[sub.lifecycle] }}
                      aria-hidden="true"
                    />
                    <span>{SUB_LIFECYCLE_LABELS[sub.lifecycle]}</span>
                    <span className="sep">·</span>
                    <span>{SUB_TYPE_LABELS[sub.sub_type]}</span>
                    {/* Merged publish badge (PRD 4.2). The subs list has no
                        progress by design — planned reads 计划发布 here and
                        the sub detail shows the actual progress. */}
                    <span className={mergedPublishBadgeClass(sub.publish_intent)}>
                      {mergedPublishLabel(sub.publish_intent)}
                    </span>
                  </span>
                  {sub.next_step && (
                    <span className="list-row-sub">下一步：{sub.next_step}</span>
                  )}
                </button>
                <div className="list-row-actions">
                  {sub.lifecycle === 'candidate' && (
                    <button
                      type="button"
                      className="btn sm"
                      disabled={busy}
                      onClick={() => void startSub(sub)}
                    >
                      <Play aria-hidden="true" />
                      启动
                    </button>
                  )}
                  <button
                    type="button"
                    className="icon-btn compact"
                    aria-label="上移"
                    disabled={busy || index === 0}
                    onClick={() => void moveSub(index, -1)}
                  >
                    <ChevronUp aria-hidden="true" />
                  </button>
                  <button
                    type="button"
                    className="icon-btn compact"
                    aria-label="下移"
                    disabled={busy || index === detail.subs.length - 1}
                    onClick={() => void moveSub(index, 1)}
                  >
                    <ChevronDown aria-hidden="true" />
                  </button>
                </div>
              </li>
            ))}
          </ul>
        )}
      </section>

      <ProjectScheduleBlock
        owner={{ kind: 'mother', motherId: detail.id, motherName: detail.name }}
      />

      {/* 执行记录 follows 直挂日程 in the mother block order (PRD 6.3). */}
      <ExecutionRecordsBlock owner={{ kind: 'mother', id: detail.id }} />

      <div className="detail-footer">
        <button
          type="button"
          className="btn ghost sm"
          disabled={busy}
          onClick={() => void onCopy()}
        >
          <Copy aria-hidden="true" />
          复制项目
        </button>
        <button
          type="button"
          className="btn ghost sm"
          disabled={busy}
          onClick={() => setDialog('delete')}
        >
          <Trash2 aria-hidden="true" />
          删除项目
        </button>
      </div>

      {dialog === 'end' && (
        <EndDialog
          detail={detail}
          onClose={() => setDialog(null)}
          onDone={onLifecycleDone}
          onConflict={onConflictInDialog}
        />
      )}
      {dialog === 'pause' && (
        <PauseDialog
          detail={detail}
          onClose={() => setDialog(null)}
          onDone={onLifecycleDone}
          onConflict={onConflictInDialog}
        />
      )}
      {dialog === 'archive' && (
        <ArchiveDialog
          detail={detail}
          onClose={() => setDialog(null)}
          onDone={onLifecycleDone}
          onConflict={onConflictInDialog}
        />
      )}
      {dialog === 'edit' && (
        <EditMotherDialog
          detail={detail}
          onClose={() => setDialog(null)}
          onDone={(next) => {
            setDetail(next);
            setDialog(null);
            setNotice(null);
          }}
          onConflict={async (current) => {
            setNotice(CONFLICT_NOTICE);
            if (current) {
              setDetail(current);
              return;
            }
            if (!(await reload())) {
              throw new Error('服务器版本刷新失败');
            }
          }}
        />
      )}
      {dialog === 'addSub' && (
        <AddSubDialog
          detail={detail}
          onClose={() => setDialog(null)}
          onDone={() => {
            setDialog(null);
            void reload();
          }}
        />
      )}
      {dialog === 'delete' && (
        <DeleteDialog
          detail={detail}
          onClose={() => setDialog(null)}
          onConflict={onConflictInDialog}
        />
      )}
    </>
  );
}

/* ---------------- lifecycle dialogs ---------------- */

interface LifecycleDialogProps {
  detail: ProjectDetail;
  onClose: () => void;
  onDone: (next: ProjectDetail) => void;
  onConflict: () => void | Promise<void>;
}

function EndDialog({ detail, onClose, onDone, onConflict }: LifecycleDialogProps) {
  const [reason, setReason] = useState<EndReason | null>(null);
  const [note, setNote] = useState('');
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function onSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (reason === null || submitting) return;
    setSubmitting(true);
    setError(null);
    try {
      const next = await changeProjectLifecycle(detail.id, {
        revision: detail.revision,
        lifecycle: 'ended',
        end_reason: reason,
        end_note: note.trim() || undefined,
      });
      onDone(next);
    } catch (err) {
      if (isConflict(err)) {
        setError(`${CONFLICT_NOTICE} 本地输入仍保留。`);
        await onConflict();
        setSubmitting(false);
        return;
      }
      setError(describeError(err, '结束失败'));
      setSubmitting(false);
    }
  }

  return (
    <Modal title="结束项目" onClose={onClose}>
      <form className="dialog-form" onSubmit={onSubmit}>
        <div className="field">
          <span className="field-label">结束原因</span>
          <div className="option-list">
            {END_REASON_OPTIONS.map((r) => (
              <OptionRow
                key={r}
                selected={reason === r}
                onSelect={() => setReason(r)}
                label={END_REASON_LABELS[r]}
                disabled={submitting}
              />
            ))}
          </div>
        </div>
        <div className="field">
          <label className="field-label" htmlFor="end-note">
            备注（可留空）
          </label>
          <textarea
            id="end-note"
            className="input textarea"
            rows={2}
            value={note}
            onChange={(e) => setNote(e.target.value)}
            disabled={submitting}
          />
        </div>
        {error && <p className="composer-error">{error}</p>}
        <div className="modal-actions">
          <button type="button" className="btn ghost" onClick={onClose} disabled={submitting}>
            取消
          </button>
          <button type="submit" className="btn" disabled={reason === null || submitting}>
            {submitting ? '结束中' : '结束项目'}
          </button>
        </div>
      </form>
    </Modal>
  );
}

function PauseDialog({ detail, onClose, onDone, onConflict }: LifecycleDialogProps) {
  const [reason, setReason] = useState('');
  const [nextCheck, setNextCheck] = useState('');
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function onSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (submitting) return;
    setSubmitting(true);
    setError(null);
    try {
      const next = await changeProjectLifecycle(detail.id, {
        revision: detail.revision,
        lifecycle: 'paused',
        pause_reason: reason.trim() || undefined,
        next_check_at: nextCheck || undefined,
      });
      onDone(next);
    } catch (err) {
      if (isConflict(err)) {
        setError(`${CONFLICT_NOTICE} 本地输入仍保留。`);
        await onConflict();
        setSubmitting(false);
        return;
      }
      setError(describeError(err, '暂停失败'));
      setSubmitting(false);
    }
  }

  return (
    <Modal title="暂停项目" onClose={onClose}>
      <form className="dialog-form" onSubmit={onSubmit}>
        <div className="field">
          <label className="field-label" htmlFor="pause-reason">
            原因（可留空）
          </label>
          <input
            id="pause-reason"
            type="text"
            className="input"
            value={reason}
            onChange={(e) => setReason(e.target.value)}
            autoComplete="off"
            disabled={submitting}
          />
        </div>
        <div className="field">
          <label className="field-label" htmlFor="pause-check">
            下次检查日期（可留空）
          </label>
          <input
            id="pause-check"
            type="date"
            className="input"
            value={nextCheck}
            onChange={(e) => setNextCheck(e.target.value)}
            disabled={submitting}
          />
        </div>
        {error && <p className="composer-error">{error}</p>}
        <div className="modal-actions">
          <button type="button" className="btn ghost" onClick={onClose} disabled={submitting}>
            取消
          </button>
          <button type="submit" className="btn" disabled={submitting}>
            {submitting ? '暂停中' : '暂停项目'}
          </button>
        </div>
      </form>
    </Modal>
  );
}

function ArchiveDialog({ detail, onClose, onDone, onConflict }: LifecycleDialogProps) {
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function onConfirm() {
    if (submitting) return;
    setSubmitting(true);
    setError(null);
    try {
      const next = await changeProjectLifecycle(detail.id, {
        revision: detail.revision,
        lifecycle: 'archived',
      });
      onDone(next);
    } catch (err) {
      if (isConflict(err)) {
        setError(CONFLICT_NOTICE);
        await onConflict();
        setSubmitting(false);
        return;
      }
      setError(describeError(err, '归档失败'));
      setSubmitting(false);
    }
  }

  return (
    <Modal title="归档项目" onClose={onClose}>
      <p className="dialog-text">归档后，子项目会一起归档。</p>
      {error && <p className="composer-error">{error}</p>}
      <div className="modal-actions">
        <button type="button" className="btn ghost" onClick={onClose} disabled={submitting}>
          取消
        </button>
        <button type="button" className="btn" disabled={submitting} onClick={() => void onConfirm()}>
          {submitting ? '归档中' : '归档'}
        </button>
      </div>
    </Modal>
  );
}

function DeleteDialog({
  detail,
  onClose,
  onConflict,
}: {
  detail: ProjectDetail;
  onClose: () => void;
  onConflict: () => void;
}) {
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function onConfirm() {
    if (submitting) return;
    setSubmitting(true);
    setError(null);
    try {
      await deleteProject(detail.id, detail.revision);
      navigate('#/projects');
    } catch (err) {
      if (isConflict(err)) {
        setError(CONFLICT_NOTICE);
        await onConflict();
        setSubmitting(false);
        return;
      }
      setError(describeError(err, '删除失败'));
      setSubmitting(false);
    }
  }

  return (
    <Modal title="删除项目" onClose={onClose}>
      <p className="dialog-text">项目会从列表消失，子项目一并不可见。</p>
      {error && <p className="composer-error">{error}</p>}
      <div className="modal-actions">
        <button type="button" className="btn ghost" onClick={onClose} disabled={submitting}>
          取消
        </button>
        <button
          type="button"
          className="btn danger"
          disabled={submitting}
          onClick={() => void onConfirm()}
        >
          {submitting ? '删除中' : '删除'}
        </button>
      </div>
    </Modal>
  );
}

/* ---------------- edit dialog ---------------- */

export function EditMotherDialog({
  detail,
  onClose,
  onDone,
  onConflict,
}: Omit<LifecycleDialogProps, 'onConflict'> & {
  onConflict: (current: ProjectDetail | null) => void | Promise<void>;
}) {
  const [name, setName] = useState(detail.name);
  const [category, setCategory] = useState<Category>(detail.category);
  const [values, setValues] = useState<Record<string, string>>(() => {
    const init: Record<string, string> = {};
    for (const { key } of MOTHER_FIELD_DEFS) init[key] = detail[key] ?? '';
    return init;
  });
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [conflicted, setConflicted] = useState(false);

  const canSubmit = !submitting && name.trim().length > 0;
  const columnValue = values.default_column ?? '';
  const knownColumn = (CONTENT_COLUMN_OPTIONS as readonly string[]).includes(columnValue);

  function setValue(key: string, value: string) {
    setValues((prev) => ({ ...prev, [key]: value }));
  }

  async function onSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!canSubmit) return;
    setSubmitting(true);
    setError(null);
    setConflicted(false);
    try {
      // Full-form semantics: send every field; empty string clears to NULL.
      const payload: ProjectPatchPayload = {
        revision: detail.revision,
        name: name.trim(),
        category,
      };
      for (const { key } of MOTHER_FIELD_DEFS) {
        payload[key] = (values[key] ?? '').trim();
      }
      const next = await patchProject(detail.id, payload);
      onDone(next);
    } catch (err) {
      if (isRevisionConflict(err)) {
        try {
          await onConflict(conflictCurrent<ProjectDetail>(err));
          setConflicted(true);
        } catch (refreshError) {
          setError(
            `${describeError(refreshError, '刷新服务器版本失败')}。` +
              '请关闭后重新打开项目再试。',
          );
        } finally {
          setSubmitting(false);
        }
        return;
      }
      setError(describeError(err, '保存失败'));
      setSubmitting(false);
    }
  }

  function adoptServerVersion() {
    setName(detail.name);
    setCategory(detail.category);
    const next: Record<string, string> = {};
    for (const { key } of MOTHER_FIELD_DEFS) next[key] = detail[key] ?? '';
    setValues(next);
    setConflicted(false);
    setError(null);
  }

  return (
    <Modal title="编辑项目" onClose={onClose}>
      <form className="dialog-form" onSubmit={onSubmit}>
        <div className="field">
          <label className="field-label" htmlFor="em-name">
            名称
          </label>
          <input
            id="em-name"
            type="text"
            className="input"
            value={name}
            onChange={(e) => setName(e.target.value)}
            maxLength={500}
            autoComplete="off"
            disabled={submitting}
          />
        </div>
        <div className="field">
          <label className="field-label" htmlFor="em-category">
            项目分类
          </label>
          <select
            id="em-category"
            className="input"
            value={category}
            onChange={(e) => setCategory(e.target.value as Category)}
            disabled={submitting}
          >
            {ALL_CATEGORIES.map((c) => (
              <option key={c} value={c}>
                {CATEGORY_LABELS[c]}
              </option>
            ))}
          </select>
        </div>
        {MOTHER_FIELD_DEFS.map(({ key, label, kind }) => (
          <div className="field" key={key}>
            <label className="field-label" htmlFor={`em-${key}`}>
              {label}
            </label>
            {kind === 'column' ? (
              <select
                id={`em-${key}`}
                className="input"
                value={columnValue}
                onChange={(e) => setValue(key, e.target.value)}
                disabled={submitting}
              >
                <option value="">不设置</option>
                {!knownColumn && columnValue && (
                  <option value={columnValue}>{columnValue}</option>
                )}
                {CONTENT_COLUMN_OPTIONS.map((c) => (
                  <option key={c} value={c}>
                    {CONTENT_COLUMN_LABELS[c]}
                  </option>
                ))}
              </select>
            ) : kind === 'textarea' ? (
              <textarea
                id={`em-${key}`}
                className="input textarea"
                rows={2}
                value={values[key] ?? ''}
                onChange={(e) => setValue(key, e.target.value)}
                disabled={submitting}
              />
            ) : (
              <input
                id={`em-${key}`}
                type="text"
                className="input"
                value={values[key] ?? ''}
                onChange={(e) => setValue(key, e.target.value)}
                autoComplete="off"
                disabled={submitting}
              />
            )}
          </div>
        ))}
        {conflicted && (
          <div className="detail-notice" role="alert">
            <p>{CONFLICT_NOTICE} 本地草稿仍保留。</p>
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
            {submitting ? '保存中' : conflicted ? '保留本地草稿并重试' : '保存'}
          </button>
        </div>
      </form>
    </Modal>
  );
}

/* ---------------- add sub dialog ---------------- */

function AddSubDialog({
  detail,
  onClose,
  onDone,
}: {
  detail: ProjectDetail;
  onClose: () => void;
  onDone: () => void;
}) {
  const [name, setName] = useState('');
  const [subType, setSubType] = useState<SubType | ''>('');
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const canSubmit = !submitting && name.trim().length > 0 && subType !== '';

  async function onSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    // canSubmit already guarantees subType !== '' (aliased narrowing).
    if (!canSubmit) return;
    setSubmitting(true);
    setError(null);
    try {
      await createSubProject(detail.id, { name: name.trim(), sub_type: subType });
      onDone();
    } catch (err) {
      setError(describeError(err, '添加失败'));
      setSubmitting(false);
    }
  }

  return (
    <Modal title="添加子项目" onClose={onClose}>
      <form className="dialog-form" onSubmit={onSubmit}>
        <div className="field">
          <label className="field-label" htmlFor="as-name">
            名称
          </label>
          <input
            id="as-name"
            type="text"
            className="input"
            placeholder="一件具体的产出物"
            value={name}
            onChange={(e) => setName(e.target.value)}
            maxLength={500}
            autoComplete="off"
            disabled={submitting}
          />
        </div>
        <div className="field">
          <label className="field-label" htmlFor="as-type">
            类型
          </label>
          <select
            id="as-type"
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
        {error && <p className="composer-error">{error}</p>}
        <div className="modal-actions">
          <button type="button" className="btn ghost" onClick={onClose} disabled={submitting}>
            取消
          </button>
          <button type="submit" className="btn" disabled={!canSubmit}>
            {submitting ? '添加中' : '添加'}
          </button>
        </div>
      </form>
    </Modal>
  );
}

export default ProjectDetailPage;
