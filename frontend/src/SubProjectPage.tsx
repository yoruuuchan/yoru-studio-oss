import { useCallback, useEffect, useState } from 'react';
import type { FormEvent } from 'react';
import {
  Check,
  ChevronDown,
  ChevronLeft,
  ChevronUp,
  Copy,
  Pencil,
  X,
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
import AttachmentsBlock, { DEFAULT_ATTACHMENTS_EYEBROW } from './AttachmentsBlock';
import type { AttachmentsEyebrow } from './AttachmentsBlock';
import LoadErrorRetry from './LoadErrorRetry';
import ExecutionRecordsBlock from './ExecutionRecordsBlock';
import Modal from './Modal';
import PlatformVersionsBlock from './PlatformVersionsBlock';
import {
  mergedPublishBadgeClass,
  mergedPublishLabel,
} from './platformVersionLabels';
import ProjectScheduleBlock from './ProjectScheduleBlock';
import {
  changeSubLifecycle,
  copySubProject,
  createChecklistItem,
  deleteChecklistItem,
  getSubProject,
  patchSubProject,
  reorderChecklist,
  updateChecklistItem,
} from './projectsApi';
import type {
  ChecklistEntry,
  PublishIntent,
  SubDetail,
  SubLifecycle,
  SubPatchPayload,
  SubType,
} from './projectsApi';
import ReviewBlock from './ReviewBlock';
import StoryboardBlock from './StoryboardBlock';
import {
  CONTENT_COLUMN_OPTIONS,
  CONTENT_COLUMN_LABELS,
  PUBLISH_INTENT_LABELS,
  PUBLISH_INTENT_OPTIONS,
  SUB_DOT_VARS,
  SUB_FIELD_DEFS,
  SUB_LIFECYCLE_LABELS,
  SUB_TYPE_LABELS,
  SUB_TYPE_OPTIONS,
  contentColumnLabel,
} from './labels';

type DialogKind = 'pause' | 'abandon' | 'edit' | null;

interface Props {
  motherId: number;
  subId: number;
}

function SubProjectPage({ motherId, subId }: Props) {
  const [detail, setDetail] = useState<SubDetail | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [dialog, setDialog] = useState<DialogKind>(null);
  const [busy, setBusy] = useState(false);
  const [newTask, setNewTask] = useState('');
  const [dialogConflict, setDialogConflict] = useState<string | null>(null);
  const [checklistOrderConflict, setChecklistOrderConflict] = useState<{
    desired: number[];
    server: number[];
  } | null>(null);

  const reload = useCallback(async () => {
    try {
      const data = await getSubProject(subId);
      setDetail(data);
      setLoadError(null);
      return true;
    } catch (err) {
      setLoadError(describeError(err, '读取失败'));
      return false;
    }
  }, [subId]);

  useEffect(() => {
    setDetail(null);
    setNotice(null);
    setDialog(null);
    window.scrollTo(0, 0);
    void reload();
  }, [reload]);

  useEffect(() => {
    setDialogConflict(null);
  }, [dialog]);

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

  // PATCH / lifecycle responses do not carry the additive platform-version
  // block (get_sub_project only) — keep the last-known list + progress so
  // the merged badge and the 平台版本 block never blink out.
  const adoptDetail = useCallback((next: SubDetail) => {
    setDetail((prev) =>
      prev && next.platform_versions === undefined
        ? {
            ...next,
            platform_versions: prev.platform_versions,
            publish_progress: prev.publish_progress,
          }
        : next,
    );
  }, []);

  // Direct lifecycle moves (启动/完成/恢复/归档/…). The response carries a
  // fresh mother, so the breadcrumb + linkage state stay honest.
  async function applyLifecycle(payload: {
    lifecycle: SubLifecycle;
    pause_reason?: string;
    next_check_at?: string;
    abandon_reason?: string;
  }) {
    if (!detail || busy) return;
    setBusy(true);
    setDialogConflict(null);
    try {
      const next = await changeSubLifecycle(detail.id, {
        revision: detail.revision,
        ...payload,
      });
      if (
        payload.lifecycle === 'active' &&
        detail.mother.lifecycle === 'unsorted' &&
        next.mother_lifecycle === 'active'
      ) {
        setNotice('已启动，母项目随之开始推进。');
      } else {
        setNotice(null);
      }
      adoptDetail(next);
      setDialog(null);
    } catch (err) {
      if (isConflict(err)) {
        setNotice(CONFLICT_NOTICE);
        if (dialog !== null) {
          setDialogConflict(`${CONFLICT_NOTICE} 本地输入仍保留。`);
        }
        await reload();
      } else {
        setNotice(describeError(err, '状态更新失败'));
      }
    } finally {
      setBusy(false);
    }
  }

  // 复盘状态 moved into the 复盘 block (PRD 6.4), so 发布意图 is the only enum
  // this page still writes.
  async function patchEnumField(field: 'publish_intent', value: string) {
    if (!detail || busy) return;
    setBusy(true);
    try {
      const payload: SubPatchPayload = {
        revision: detail.revision,
        [field]: value as PublishIntent,
      };
      const next = await patchSubProject(detail.id, payload);
      adoptDetail(next);
      setNotice(null);
    } catch (err) {
      onMutationError(err, '更新失败');
    } finally {
      setBusy(false);
    }
  }

  /* -------- checklist (the sole carrier of production progress) -------- */

  async function addTask(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const cleaned = newTask.trim();
    if (!detail || !cleaned || busy) return;
    setBusy(true);
    try {
      await createChecklistItem(detail.id, cleaned);
      setNewTask('');
      await reload();
    } catch (err) {
      onMutationError(err, '添加失败');
    } finally {
      setBusy(false);
    }
  }

  async function toggleTask(item: ChecklistEntry) {
    if (!detail || busy) return;
    setBusy(true);
    try {
      await updateChecklistItem(item.id, {
        revision: item.revision,
        is_done: !item.is_done,
      });
      await reload();
    } catch (err) {
      onMutationError(err, '更新失败');
    } finally {
      setBusy(false);
    }
  }

  async function removeTask(item: ChecklistEntry) {
    if (!detail || busy) return;
    setBusy(true);
    try {
      await deleteChecklistItem(item.id, item.revision);
      await reload();
    } catch (err) {
      onMutationError(err, '删除失败');
    } finally {
      setBusy(false);
    }
  }

  async function moveTask(index: number, delta: -1 | 1) {
    if (!detail || busy) return;
    const target = index + delta;
    if (target < 0 || target >= detail.checklist.length) return;
    const expected = detail.checklist.map((c) => c.id);
    const ids = [...expected];
    [ids[index], ids[target]] = [ids[target], ids[index]];
    const byId = new Map(detail.checklist.map((item) => [item.id, item]));
    const previous = detail;
    setDetail({
      ...detail,
      checklist: ids.map((id) => byId.get(id) as ChecklistEntry),
    });
    setChecklistOrderConflict(null);
    setBusy(true);
    try {
      await reorderChecklist(detail.id, ids, expected);
      await reload();
    } catch (err) {
      const current = conflictCurrent<{ ordered_ids: number[] }>(err);
      if (current) {
        setChecklistOrderConflict({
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

  async function retryChecklistOrder() {
    if (!detail || !checklistOrderConflict || busy) return;
    setBusy(true);
    try {
      await reorderChecklist(
        detail.id,
        checklistOrderConflict.desired,
        checklistOrderConflict.server,
      );
      setChecklistOrderConflict(null);
      setNotice(null);
      await reload();
    } catch (err) {
      const current = conflictCurrent<{ ordered_ids: number[] }>(err);
      if (current) {
        setChecklistOrderConflict((value) =>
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

  async function adoptServerChecklistOrder() {
    setChecklistOrderConflict(null);
    setNotice(null);
    await reload();
  }

  async function onCopy() {
    if (!detail || busy) return;
    setBusy(true);
    try {
      const copy = await copySubProject(detail.id);
      navigate(`#/projects/${copy.mother_project_id}/subs/${copy.id}`);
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
          onClick={() => navigate(`#/projects/${motherId}`)}
        >
          <ChevronLeft aria-hidden="true" width={14} height={14} />
          返回母项目
        </button>
        {loadError ? (
          <LoadErrorRetry message={loadError} onRetry={() => void reload()} />
        ) : (
          <p className="block-loading">读取中</p>
        )}
      </>
    );
  }

  // xhs_post subs put their 图组 into attachments — those images ARE the
  // work itself, so "共享素材" reads wrong. Everything else keeps the default.
  const attachmentsEyebrow: AttachmentsEyebrow =
    detail.sub_type === 'xhs_post'
      ? { en: 'post images', zh: '图文图组' }
      : DEFAULT_ATTACHMENTS_EYEBROW;

  const actions: { key: string; label: string; primary?: boolean; onClick: () => void }[] =
    detail.lifecycle === 'candidate'
      ? [{ key: 'start', label: '启动', primary: true, onClick: () => void applyLifecycle({ lifecycle: 'active' }) }]
      : detail.lifecycle === 'active'
        ? [
            { key: 'complete', label: '完成', primary: true, onClick: () => void applyLifecycle({ lifecycle: 'completed' }) },
            { key: 'pause', label: '暂停', onClick: () => setDialog('pause') },
            { key: 'abandon', label: '放弃', onClick: () => setDialog('abandon') },
          ]
        : detail.lifecycle === 'paused'
          ? [
              { key: 'resume', label: '恢复', primary: true, onClick: () => void applyLifecycle({ lifecycle: 'active' }) },
              { key: 'abandon', label: '放弃', onClick: () => setDialog('abandon') },
            ]
          : detail.lifecycle === 'completed'
            ? [
                { key: 'archive', label: '归档', onClick: () => void applyLifecycle({ lifecycle: 'archived' }) },
                { key: 'reactivate', label: '重新活跃', onClick: () => void applyLifecycle({ lifecycle: 'active' }) },
              ]
            : detail.lifecycle === 'abandoned'
              ? [{ key: 'recandidate', label: '恢复候选', onClick: () => void applyLifecycle({ lifecycle: 'candidate' }) }]
              : [];

  const infoFilled = SUB_FIELD_DEFS.filter(
    ({ key }) => key !== 'next_step' && detail[key],
  );
  const doneCount = detail.checklist.filter((c) => c.is_done).length;

  return (
    <>
      <nav className="crumb" aria-label="路径">
        <button
          type="button"
          className="btn link back-link"
          onClick={() => navigate(`#/projects/${detail.mother.id}`)}
        >
          <ChevronLeft aria-hidden="true" width={14} height={14} />
          {detail.mother.name}
        </button>
        <span className="crumb-sep" aria-hidden="true">
          ›
        </span>
        <span className="crumb-current">{detail.name}</span>
      </nav>

      <section className="block">
        <header className="detail-head">
          <h2 className="detail-title">{detail.name}</h2>
          <div className="detail-status">
            <span
              className="status-dot"
              style={{ background: SUB_DOT_VARS[detail.lifecycle] }}
              aria-hidden="true"
            />
            <span>{SUB_LIFECYCLE_LABELS[detail.lifecycle]}</span>
            <span className="sep">·</span>
            <span>{SUB_TYPE_LABELS[detail.sub_type]}</span>
            <span className="sep">·</span>
            <span>{contentColumnLabel(detail.content_column)}</span>
            <span
              className={mergedPublishBadgeClass(
                detail.publish_intent,
                detail.publish_progress,
              )}
            >
              {mergedPublishLabel(detail.publish_intent, detail.publish_progress)}
            </span>
          </div>
          {detail.lifecycle === 'paused' &&
            (detail.pause_reason || detail.next_check_at) && (
              <p className="detail-extra">
                {detail.pause_reason && `暂停原因：${detail.pause_reason}`}
                {detail.pause_reason && detail.next_check_at && ' · '}
                {detail.next_check_at && `下次检查：${detail.next_check_at}`}
              </p>
            )}
          {detail.lifecycle === 'abandoned' && detail.abandon_reason && (
            <p className="detail-extra">放弃原因：{detail.abandon_reason}</p>
          )}
        </header>

        {actions.length > 0 && (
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
        )}

        {notice && <p className="detail-notice">{notice}</p>}
        {checklistOrderConflict && (
          <div className="detail-actions" role="alert">
            <button type="button" className="btn ghost sm" onClick={() => void adoptServerChecklistOrder()}>
              采用服务器顺序
            </button>
            <button type="button" className="btn sm" disabled={busy} onClick={() => void retryChecklistOrder()}>
              保留本地顺序并重试
            </button>
          </div>
        )}

        <div className="select-pair">
          <div className="field">
            <label className="field-label" htmlFor="sp-intent">
              发布意图
            </label>
            <select
              id="sp-intent"
              className="input"
              value={detail.publish_intent}
              onChange={(e) => void patchEnumField('publish_intent', e.target.value)}
              disabled={busy}
            >
              {PUBLISH_INTENT_OPTIONS.map((v) => (
                <option key={v} value={v}>
                  {PUBLISH_INTENT_LABELS[v]}
                </option>
              ))}
            </select>
          </div>
        </div>
      </section>

      <section className="block">
        <header className="block-head">
          <p className="eyebrow">checklist · 任务清单</p>
          <span className="block-count" aria-label="完成进度">
            {doneCount}/{detail.checklist.length}
          </span>
        </header>

        <form className="check-add" onSubmit={addTask}>
          <input
            type="text"
            className="input"
            placeholder="下一件要做的小事，回车即加"
            value={newTask}
            onChange={(e) => setNewTask(e.target.value)}
            maxLength={500}
            autoComplete="off"
            disabled={busy}
          />
          <button
            type="submit"
            className="btn sm"
            disabled={busy || newTask.trim().length === 0}
          >
            添加
          </button>
        </form>

        {detail.checklist.length === 0 ? (
          <p className="block-empty">清单是空的。把生产步骤拆进来。</p>
        ) : (
          <ul className="list">
            {detail.checklist.map((item, index) => (
              <li key={item.id} className="check-row">
                <button
                  type="button"
                  className={`check-btn${item.is_done ? ' done' : ''}`}
                  aria-label={item.is_done ? '标记为未完成' : '标记为完成'}
                  disabled={busy}
                  onClick={() => void toggleTask(item)}
                >
                  <span className="check-box">
                    <Check aria-hidden="true" />
                  </span>
                </button>
                <span className={`check-title${item.is_done ? ' done' : ''}`}>
                  {item.title}
                </span>
                <div className="check-actions">
                  <button
                    type="button"
                    className="icon-btn compact"
                    aria-label="上移"
                    disabled={busy || index === 0}
                    onClick={() => void moveTask(index, -1)}
                  >
                    <ChevronUp aria-hidden="true" />
                  </button>
                  <button
                    type="button"
                    className="icon-btn compact"
                    aria-label="下移"
                    disabled={busy || index === detail.checklist.length - 1}
                    onClick={() => void moveTask(index, 1)}
                  >
                    <ChevronDown aria-hidden="true" />
                  </button>
                  <button
                    type="button"
                    className="icon-btn compact"
                    aria-label="删除"
                    disabled={busy}
                    onClick={() => void removeTask(item)}
                  >
                    <X aria-hidden="true" />
                  </button>
                </div>
              </li>
            ))}
          </ul>
        )}
      </section>

      {/* The only place in the app that branches on sub_type, and deliberately
          so: PRD 6.4 says 影像子项目显示脚本、分镜、拍摄、后期与成片, and a 分镜
          list on a 公众号文章 is not noise, it is wrong. */}
      {detail.sub_type === 'video' && <StoryboardBlock detail={detail} />}

      <PlatformVersionsBlock detail={detail} onChanged={() => void reload()} />

      {/* 共享素材 (or 图文图组 on xhs_post) follows 平台版本 in the sub-detail
          block order (unit spec). */}
      <AttachmentsBlock
        mount={{ kind: 'sub', id: detail.id }}
        eyebrow={attachmentsEyebrow}
      />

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
            <p className="info-value">{detail.next_step}</p>
          </div>
        )}

        {infoFilled.length > 0 ? (
          <dl className="info-list">
            {infoFilled.map(({ key, label }) => (
              <div className="info-item" key={key}>
                <dt className="info-label">{label}</dt>
                <dd className="info-value">{detail[key]}</dd>
              </div>
            ))}
          </dl>
        ) : (
          !detail.next_step && (
            <p className="block-empty">还没有更多信息——点「编辑」补充。</p>
          )
        )}
      </section>

      <ProjectScheduleBlock
        owner={{
          kind: 'sub',
          motherId: detail.mother.id,
          motherName: detail.mother.name,
          subId: detail.id,
          subName: detail.name,
        }}
        candidateHint={detail.lifecycle === 'candidate'}
      />

      {/* 执行记录 follows 直挂日程 on the sub page too (PRD 6.3). */}
      <ExecutionRecordsBlock owner={{ kind: 'sub', id: detail.id }} />

      {/* 复盘 closes the page: the arc reads 清单 → 平台版本 → 素材 → 信息 →
          日程 → 执行记录 → 复盘 (PRD 6.4). Mother projects have no reviews. */}
      <ReviewBlock detail={detail} onChanged={() => void reload()} />

      <div className="detail-footer">
        <button
          type="button"
          className="btn ghost sm"
          disabled={busy}
          onClick={() => void onCopy()}
        >
          <Copy aria-hidden="true" />
          复制子项目
        </button>
      </div>

      {dialog === 'pause' && (
        <SubPauseDialog
          submitting={busy}
          conflict={dialogConflict}
          onClose={() => setDialog(null)}
          onAdopt={() => setDialog(null)}
          onSubmit={(reason, nextCheck) =>
            void applyLifecycle({
              lifecycle: 'paused',
              pause_reason: reason || undefined,
              next_check_at: nextCheck || undefined,
            })
          }
        />
      )}
      {dialog === 'abandon' && (
        <SubAbandonDialog
          submitting={busy}
          conflict={dialogConflict}
          onClose={() => setDialog(null)}
          onAdopt={() => setDialog(null)}
          onSubmit={(reason) =>
            void applyLifecycle({
              lifecycle: 'abandoned',
              abandon_reason: reason || undefined,
            })
          }
        />
      )}
      {dialog === 'edit' && (
        <EditSubDialog
          detail={detail}
          onClose={() => setDialog(null)}
          onDone={(next) => {
            adoptDetail(next);
            setDialog(null);
            setNotice(null);
          }}
          onConflict={async (current) => {
            setNotice(CONFLICT_NOTICE);
            if (current) {
              adoptDetail(current);
              return;
            }
            if (!(await reload())) {
              throw new Error('服务器版本刷新失败');
            }
          }}
        />
      )}
    </>
  );
}

/* ---------------- pause / abandon dialogs ---------------- */

function SubPauseDialog({
  submitting,
  conflict,
  onClose,
  onAdopt,
  onSubmit,
}: {
  submitting: boolean;
  conflict: string | null;
  onClose: () => void;
  onAdopt: () => void;
  onSubmit: (reason: string, nextCheck: string) => void;
}) {
  const [reason, setReason] = useState('');
  const [nextCheck, setNextCheck] = useState('');

  return (
    <Modal title="暂停子项目" onClose={onClose}>
      <form
        className="dialog-form"
        onSubmit={(e) => {
          e.preventDefault();
          onSubmit(reason.trim(), nextCheck);
        }}
      >
        <div className="field">
          <label className="field-label" htmlFor="spd-reason">
            原因（可留空）
          </label>
          <input
            id="spd-reason"
            type="text"
            className="input"
            value={reason}
            onChange={(e) => setReason(e.target.value)}
            autoComplete="off"
            disabled={submitting}
          />
        </div>
        <div className="field">
          <label className="field-label" htmlFor="spd-check">
            下次检查日期（可留空）
          </label>
          <input
            id="spd-check"
            type="date"
            className="input"
            value={nextCheck}
            onChange={(e) => setNextCheck(e.target.value)}
            disabled={submitting}
          />
        </div>
        {conflict && (
          <div className="detail-notice" role="alert">
            <p>{conflict}</p>
            <button type="button" className="btn ghost sm" onClick={onAdopt}>
              采用服务器版本
            </button>
          </div>
        )}
        <div className="modal-actions">
          <button type="button" className="btn ghost" onClick={onClose} disabled={submitting}>
            取消
          </button>
          <button type="submit" className="btn" disabled={submitting}>
            {submitting ? '暂停中' : conflict ? '保留本地输入并重试' : '暂停'}
          </button>
        </div>
      </form>
    </Modal>
  );
}

function SubAbandonDialog({
  submitting,
  conflict,
  onClose,
  onAdopt,
  onSubmit,
}: {
  submitting: boolean;
  conflict: string | null;
  onClose: () => void;
  onAdopt: () => void;
  onSubmit: (reason: string) => void;
}) {
  const [reason, setReason] = useState('');

  return (
    <Modal title="放弃子项目" onClose={onClose}>
      <form
        className="dialog-form"
        onSubmit={(e) => {
          e.preventDefault();
          onSubmit(reason.trim());
        }}
      >
        <div className="field">
          <label className="field-label" htmlFor="sad-reason">
            原因（可留空）
          </label>
          <input
            id="sad-reason"
            type="text"
            className="input"
            value={reason}
            onChange={(e) => setReason(e.target.value)}
            autoComplete="off"
            disabled={submitting}
          />
        </div>
        {conflict && (
          <div className="detail-notice" role="alert">
            <p>{conflict}</p>
            <button type="button" className="btn ghost sm" onClick={onAdopt}>
              采用服务器版本
            </button>
          </div>
        )}
        <div className="modal-actions">
          <button type="button" className="btn ghost" onClick={onClose} disabled={submitting}>
            取消
          </button>
          <button type="submit" className="btn" disabled={submitting}>
            {submitting ? '处理中' : conflict ? '保留本地输入并重试' : '放弃'}
          </button>
        </div>
      </form>
    </Modal>
  );
}

/* ---------------- edit dialog ---------------- */

export function EditSubDialog({
  detail,
  onClose,
  onDone,
  onConflict,
}: {
  detail: SubDetail;
  onClose: () => void;
  onDone: (next: SubDetail) => void;
  onConflict: (current: SubDetail | null) => void | Promise<void>;
}) {
  const [name, setName] = useState(detail.name);
  const [subType, setSubType] = useState<SubType>(detail.sub_type);
  const [column, setColumn] = useState(detail.content_column);
  const [values, setValues] = useState<Record<string, string>>(() => {
    const init: Record<string, string> = {};
    for (const { key } of SUB_FIELD_DEFS) init[key] = detail[key] ?? '';
    return init;
  });
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [conflicted, setConflicted] = useState(false);

  const canSubmit = !submitting && name.trim().length > 0;
  const knownColumn = (CONTENT_COLUMN_OPTIONS as readonly string[]).includes(column);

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
      const payload: SubPatchPayload = {
        revision: detail.revision,
        name: name.trim(),
        sub_type: subType,
        content_column: column,
      };
      for (const { key } of SUB_FIELD_DEFS) {
        payload[key] = (values[key] ?? '').trim();
      }
      const next = await patchSubProject(detail.id, payload);
      onDone(next);
    } catch (err) {
      if (isRevisionConflict(err)) {
        try {
          await onConflict(conflictCurrent<SubDetail>(err));
          setConflicted(true);
        } catch (refreshError) {
          setError(
            `${describeError(refreshError, '刷新服务器版本失败')}。` +
              '请关闭后重新打开子项目再试。',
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
    setSubType(detail.sub_type);
    setColumn(detail.content_column);
    const next: Record<string, string> = {};
    for (const { key } of SUB_FIELD_DEFS) next[key] = detail[key] ?? '';
    setValues(next);
    setConflicted(false);
    setError(null);
  }

  return (
    <Modal title="编辑子项目" onClose={onClose}>
      <form className="dialog-form" onSubmit={onSubmit}>
        <div className="field">
          <label className="field-label" htmlFor="es-name">
            名称
          </label>
          <input
            id="es-name"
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
          <label className="field-label" htmlFor="es-type">
            类型
          </label>
          <select
            id="es-type"
            className="input"
            value={subType}
            onChange={(e) => setSubType(e.target.value as SubType)}
            disabled={submitting}
          >
            {SUB_TYPE_OPTIONS.map((t) => (
              <option key={t} value={t}>
                {SUB_TYPE_LABELS[t]}
              </option>
            ))}
          </select>
        </div>
        <div className="field">
          <label className="field-label" htmlFor="es-column">
            栏目
          </label>
          <select
            id="es-column"
            className="input"
            value={column}
            onChange={(e) => setColumn(e.target.value)}
            disabled={submitting}
          >
            {!knownColumn && column && <option value={column}>{column}</option>}
            {CONTENT_COLUMN_OPTIONS.map((c) => (
              <option key={c} value={c}>
                {CONTENT_COLUMN_LABELS[c]}
              </option>
            ))}
          </select>
        </div>
        {SUB_FIELD_DEFS.map(({ key, label, kind }) => (
          <div className="field" key={key}>
            <label className="field-label" htmlFor={`es-${key}`}>
              {label}
            </label>
            {kind === 'textarea' ? (
              <textarea
                id={`es-${key}`}
                className="input textarea"
                rows={2}
                value={values[key] ?? ''}
                onChange={(e) => setValue(key, e.target.value)}
                disabled={submitting}
              />
            ) : (
              <input
                id={`es-${key}`}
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

export default SubProjectPage;
