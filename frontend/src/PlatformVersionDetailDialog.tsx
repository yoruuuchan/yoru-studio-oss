// Platform-version detail dialog: field display + edit, the four-state
// status machine with its publish link rule (PRD 7.4), the non-mandatory
// post-publish review nudge (PRD 8.4) and shared publish-event association
// (PRD 2.4 / 5.2). Opened from the 平台版本 block on the sub detail page.
// Mutations refresh the in-dialog detail and notify the host via onChanged
// so the sub detail (list + derived progress) refetches.

import { useCallback, useEffect, useState } from 'react';
import type { FormEvent } from 'react';
import { ExternalLink, Link2, Pencil, X } from 'lucide-react';
import Modal from './Modal';
import {
  CONFLICT_NOTICE,
  conflictCurrent,
  describeError,
  isConflict,
  isRevisionConflict,
} from './errors';
import LoadErrorRetry from './LoadErrorRetry';
import {
  attachmentFileUrl,
  attachmentThumbUrl,
  listAttachments,
} from './attachmentsApi';
import type { UploadedAttachment } from './attachmentsApi';
import {
  changePlatformVersionStatus,
  getPlatformVersion,
  linkPvEvent,
  patchPlatformVersion,
  unlinkPvEvent,
} from './platformVersionsApi';
import type {
  PlatformVersionDetail,
  PlatformVersionPatchPayload,
  PvStatus,
} from './platformVersionsApi';
import {
  PLATFORM_LABELS,
  PLATFORM_OPTIONS,
  PV_STATUS_LABELS,
  platformLabel,
  pvStatusBadgeClass,
} from './platformVersionLabels';
import { getSubProject, patchSubProject } from './projectsApi';
import { listEvents } from './scheduleApi';
import type { EventType, ScheduleEvent } from './scheduleApi';
import {
  eventTimeLabel,
  localInputToUtcZ,
  shortDateTime,
  utcZToLocalInput,
} from './dateUtils';
import { EVENT_TYPE_LABELS } from './scheduleLabels';
import EventDetailDialog from './EventDetailDialog';

type View = 'main' | 'schedule' | 'publish';

interface Props {
  pvId: number;
  onClose: () => void;
  // Fires after any successful mutation so the host refetches the sub
  // detail (summaries + derived publish progress).
  onChanged: () => void;
}

function PlatformVersionDetailDialog({ pvId, onClose, onChanged }: Props) {
  const [detail, setDetail] = useState<PlatformVersionDetail | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [view, setView] = useState<View>('main');
  const [editing, setEditing] = useState(false);
  const [coverPicking, setCoverPicking] = useState(false);
  const [busy, setBusy] = useState(false);
  // Post-publish review nudge: offer → joined, or dismissed to null.
  const [nudge, setNudge] = useState<'offer' | 'joined' | null>(null);
  const [eventId, setEventId] = useState<number | null>(null);
  // All events of the owning sub — feeds the 关联事件 select.
  const [subEvents, setSubEvents] = useState<ScheduleEvent[] | null>(null);
  const [eventsError, setEventsError] = useState<string | null>(null);
  const [linkDraft, setLinkDraft] = useState('');

  const reload = useCallback(async () => {
    try {
      const data = await getPlatformVersion(pvId);
      setDetail(data);
      setLoadError(null);
      return true;
    } catch (err) {
      setLoadError(describeError(err, '读取失败'));
      return false;
    }
  }, [pvId]);

  useEffect(() => {
    void reload();
  }, [reload]);

  const subId = detail?.sub_project_id;
  const loadSubEvents = useCallback(async () => {
    if (subId === undefined) return;
    try {
      const result = await listEvents({ sub_project_id: subId });
      setSubEvents(result.items);
      setEventsError(null);
    } catch (err) {
      setEventsError(describeError(err, '事件读取失败'));
    }
  }, [subId]);

  useEffect(() => {
    void loadSubEvents();
  }, [loadSubEvents]);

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

  async function applyStatus(
    status: PvStatus,
    extra?: { link?: string; publish_note?: string; publish_at?: string },
  ) {
    if (!detail || busy) return;
    setBusy(true);
    try {
      const next = await changePlatformVersionStatus(detail.id, {
        revision: detail.revision,
        status,
        ...extra,
      });
      setDetail(next);
      setView('main');
      setNotice(null);
      // PRD 8.4: after publish, a calm non-mandatory nudge — only when the
      // sub has no review arrangement yet; review_status is never auto-set.
      setNudge(
        status === 'published' && next.sub_review_status === 'none'
          ? 'offer'
          : null,
      );
      onChanged();
    } catch (err) {
      onMutationError(err, '状态更新失败');
    } finally {
      setBusy(false);
    }
  }

  // [加入] on the nudge: fetch the sub's current revision, then PATCH
  // review_status=pending (the legitimate manual entry point, PRD 8.4).
  async function joinReview() {
    if (!detail || busy) return;
    setBusy(true);
    try {
      const sub = await getSubProject(detail.sub_project_id);
      await patchSubProject(sub.id, {
        revision: sub.revision,
        review_status: 'pending',
      });
      setNudge('joined');
      setNotice(null);
      onChanged();
    } catch (err) {
      onMutationError(err, '加入待复盘失败');
    } finally {
      setBusy(false);
    }
  }

  // Cover set/clear: a plain PATCH with revision; 409 follows the global
  // pattern (calm line + refetch) via onMutationError.
  async function applyCover(coverId: number | null) {
    if (!detail || busy) return;
    setBusy(true);
    try {
      const next = await patchPlatformVersion(detail.id, {
        revision: detail.revision,
        cover_attachment_id: coverId,
      });
      setDetail(next);
      setCoverPicking(false);
      setNotice(null);
      onChanged();
    } catch (err) {
      setCoverPicking(false);
      onMutationError(err, '封面更新失败');
    } finally {
      setBusy(false);
    }
  }

  /* -------- event association -------- */

  async function onLink() {
    const targetId = Number(linkDraft);
    if (!detail || busy || !targetId) return;
    setBusy(true);
    try {
      const result = await linkPvEvent(detail.id, targetId);
      // link/unlink never bump the PV revision — merging is safe.
      setDetail({ ...detail, linked_events: result.linked_events });
      setLinkDraft('');
      setNotice(null);
    } catch (err) {
      onMutationError(err, '关联失败');
    } finally {
      setBusy(false);
    }
  }

  async function onUnlink(targetId: number) {
    if (!detail || busy) return;
    setBusy(true);
    try {
      const result = await unlinkPvEvent(detail.id, targetId);
      setDetail({ ...detail, linked_events: result.linked_events });
      setNotice(null);
    } catch (err) {
      onMutationError(err, '解除关联失败');
    } finally {
      setBusy(false);
    }
  }

  if (detail === null) {
    return (
      <Modal title="平台版本" onClose={onClose}>
        {loadError ? (
          <LoadErrorRetry message={loadError} onRetry={() => void reload()} />
        ) : (
          <p className="block-loading">读取中</p>
        )}
      </Modal>
    );
  }

  // Status actions mirror the backend machine; the two guarded transitions
  // (排期/发布) open inline sub-forms that satisfy the precondition first.
  const statusActions: {
    key: string;
    label: string;
    primary?: boolean;
    onClick: () => void;
  }[] =
    detail.status === 'draft'
      ? [
          { key: 'schedule', label: '排期', primary: true, onClick: () => setView('schedule') },
          { key: 'publish', label: '直接发布', onClick: () => setView('publish') },
          { key: 'cancel', label: '取消', onClick: () => void applyStatus('cancelled') },
        ]
      : detail.status === 'scheduled'
        ? [
            { key: 'publish', label: '发布', primary: true, onClick: () => setView('publish') },
            { key: 'draft', label: '回草稿', onClick: () => void applyStatus('draft') },
            { key: 'cancel', label: '取消', onClick: () => void applyStatus('cancelled') },
          ]
        : detail.status === 'published'
          ? [{ key: 'draft', label: '回草稿', onClick: () => void applyStatus('draft') }]
          : [{ key: 'draft', label: '恢复草稿', onClick: () => void applyStatus('draft') }];

  const infoRows: { label: string; value: string }[] = [
    ...(detail.description ? [{ label: '简介', value: detail.description }] : []),
    ...(detail.tags ? [{ label: '标签', value: detail.tags }] : []),
    ...(detail.publish_note
      ? [{ label: '发布凭据/备注', value: detail.publish_note }]
      : []),
    ...(detail.diff_note ? [{ label: '版本差异', value: detail.diff_note }] : []),
    ...(detail.metrics_note
      ? [{ label: '数据回填', value: detail.metrics_note }]
      : []),
  ];

  const linkedIds = new Set(detail.linked_events.map((ev) => ev.id));
  // 建议但不强制：publish / deadline 排前，其余类型照样可选。
  const typeRank = (t: EventType) => (t === 'publish' ? 0 : t === 'deadline' ? 1 : 2);
  const candidates = (subEvents ?? [])
    .filter((ev) => !linkedIds.has(ev.id))
    .sort((a, b) => typeRank(a.event_type) - typeRank(b.event_type) || a.id - b.id);

  return (
    <Modal title="平台版本" onClose={onClose}>
      <div className="event-detail">
        <header className="detail-head">
          <h3 className="detail-title">
            {platformLabel(detail.platform)}
            {detail.title ? ` · ${detail.title}` : ''}
          </h3>
          <div className="detail-status">
            <span className={pvStatusBadgeClass(detail.status)}>
              {PV_STATUS_LABELS[detail.status]}
            </span>
            {detail.publish_at && (
              <>
                <span className="sep">·</span>
                <span>{shortDateTime(detail.publish_at)}</span>
              </>
            )}
            {detail.link && (
              <a
                className="btn link owner-link"
                href={detail.link}
                target="_blank"
                rel="noopener"
              >
                打开链接
                <ExternalLink aria-hidden="true" width={13} height={13} />
              </a>
            )}
          </div>
        </header>

        {infoRows.length > 0 && (
          <dl className="info-list">
            {infoRows.map(({ label, value }) => (
              <div className="info-item" key={label}>
                <dt className="info-label">{label}</dt>
                <dd className="info-value">{value}</dd>
              </div>
            ))}
          </dl>
        )}

        {notice && <p className="detail-notice">{notice}</p>}

        {nudge && (
          <div className="pv-nudge">
            {nudge === 'offer' ? (
              <>
                <span className="pv-nudge-text">已发布。加入待复盘？</span>
                <div className="pv-nudge-actions">
                  <button
                    type="button"
                    className="btn sm"
                    disabled={busy}
                    onClick={() => void joinReview()}
                  >
                    加入
                  </button>
                  <button
                    type="button"
                    className="btn ghost sm"
                    disabled={busy}
                    onClick={() => setNudge(null)}
                  >
                    暂不
                  </button>
                </div>
              </>
            ) : (
              <span className="pv-nudge-text">已加入待复盘。</span>
            )}
          </div>
        )}

        {view === 'main' && (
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
            <button
              type="button"
              className="btn ghost sm"
              disabled={busy}
              onClick={() => setEditing(true)}
            >
              <Pencil aria-hidden="true" />
              编辑
            </button>
          </div>
        )}

        {view === 'schedule' && (
          <ScheduleForm
            detail={detail}
            busy={busy}
            onCancel={() => setView('main')}
            onSubmit={(publishAt) => void applyStatus('scheduled', { publish_at: publishAt })}
          />
        )}

        {view === 'publish' && (
          <PublishForm
            detail={detail}
            busy={busy}
            onCancel={() => setView('main')}
            onSubmit={(extra) => void applyStatus('published', extra)}
          />
        )}

        {view === 'main' && (
          <div className="reminder-block">
            <p className="info-group-title">cover · 封面</p>
            <div className="pv-cover-row">
              {detail.cover_attachment_id !== null ? (
                <CoverThumb
                  key={detail.cover_attachment_id}
                  id={detail.cover_attachment_id}
                />
              ) : (
                <p className="pv-cover-empty">未设置</p>
              )}
              <div className="pv-cover-actions">
                <button
                  type="button"
                  className="btn ghost sm"
                  disabled={busy}
                  onClick={() => setCoverPicking(true)}
                >
                  选择封面
                </button>
                {detail.cover_attachment_id !== null && (
                  <button
                    type="button"
                    className="btn ghost sm"
                    disabled={busy}
                    onClick={() => void applyCover(null)}
                  >
                    清除
                  </button>
                )}
              </div>
            </div>
          </div>
        )}

        {view === 'main' && (
          <div className="reminder-block">
            <p className="info-group-title">linked events · 关联事件</p>
            {detail.linked_events.length === 0 ? (
              <p className="block-empty">还没有关联事件。</p>
            ) : (
              <ul className="list">
                {detail.linked_events.map((ev) => (
                  <li key={ev.id} className="list-row upcoming-row">
                    <button
                      type="button"
                      className="sub-open"
                      onClick={() => setEventId(ev.id)}
                    >
                      <span className="list-row-title">{ev.title}</span>
                      <span className="list-row-sub">
                        {EVENT_TYPE_LABELS[ev.event_type]}
                        <span className="sep"> · </span>
                        {eventTimeLabel(ev)}
                      </span>
                    </button>
                    <button
                      type="button"
                      className="icon-btn compact"
                      aria-label="解除关联"
                      disabled={busy}
                      onClick={() => void onUnlink(ev.id)}
                    >
                      <X aria-hidden="true" />
                    </button>
                  </li>
                ))}
              </ul>
            )}
            {eventsError && <p className="field-hint">{eventsError}</p>}
            {candidates.length > 0 ? (
              <div className="pv-link-row">
                <select
                  className="input"
                  aria-label="选择要关联的事件"
                  value={linkDraft}
                  onChange={(e) => setLinkDraft(e.target.value)}
                  disabled={busy}
                >
                  <option value="">选择要关联的事件</option>
                  {candidates.map((ev) => (
                    <option key={ev.id} value={ev.id}>
                      {ev.title}（{EVENT_TYPE_LABELS[ev.event_type]}）
                    </option>
                  ))}
                </select>
                <button
                  type="button"
                  className="btn ghost sm"
                  disabled={busy || !linkDraft}
                  onClick={() => void onLink()}
                >
                  <Link2 aria-hidden="true" />
                  关联
                </button>
              </div>
            ) : (
              subEvents !== null &&
              detail.linked_events.length === 0 && (
                <p className="field-hint">该子项目还没有可关联的事件。</p>
              )
            )}
          </div>
        )}
      </div>

      {eventId !== null && (
        <EventDetailDialog
          eventId={eventId}
          onClose={() => setEventId(null)}
          onChanged={() => {
            void reload();
            void loadSubEvents();
          }}
        />
      )}

      {coverPicking && (
        <CoverPickerDialog
          subId={detail.sub_project_id}
          busy={busy}
          onClose={() => setCoverPicking(false)}
          onPick={(coverId) => void applyCover(coverId)}
        />
      )}

      {editing && (
        <PvEditDialog
          detail={detail}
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

/* ---------------- inline status sub-forms ---------------- */

function ScheduleForm({
  detail,
  busy,
  onCancel,
  onSubmit,
}: {
  detail: PlatformVersionDetail;
  busy: boolean;
  onCancel: () => void;
  onSubmit: (publishAt: string) => void;
}) {
  // Prefill with the stored publish_at so 已填的时间 is one confirm away.
  const [value, setValue] = useState(() =>
    detail.publish_at ? utcZToLocalInput(detail.publish_at) : '',
  );
  const converted = localInputToUtcZ(value);
  return (
    <form
      className="dialog-form subview"
      onSubmit={(e: FormEvent<HTMLFormElement>) => {
        e.preventDefault();
        if (converted) onSubmit(converted);
      }}
    >
      <div className="field">
        <label className="field-label" htmlFor="pv-schedule-at">
          发布时间
        </label>
        <input
          id="pv-schedule-at"
          type="datetime-local"
          className="input"
          value={value}
          onChange={(e) => setValue(e.target.value)}
          disabled={busy}
        />
      </div>
      <div className="modal-actions">
        <button type="button" className="btn ghost" onClick={onCancel} disabled={busy}>
          返回
        </button>
        <button type="submit" className="btn" disabled={busy || !converted}>
          {busy ? '排期中' : '排期'}
        </button>
      </div>
    </form>
  );
}

function PublishForm({
  detail,
  busy,
  onCancel,
  onSubmit,
}: {
  detail: PlatformVersionDetail;
  busy: boolean;
  onCancel: () => void;
  onSubmit: (extra: { link?: string; publish_note?: string }) => void;
}) {
  // PRD 7.4: published requires link OR publish_note. Stored values satisfy
  // the rule — then this is a plain confirm; otherwise ask for one of the two.
  const hasStored = detail.link !== null || detail.publish_note !== null;
  const [mode, setMode] = useState<'link' | 'note'>('link');
  const [link, setLink] = useState('');
  const [note, setNote] = useState('');
  const filled = mode === 'link' ? link.trim() : note.trim();
  const ready = hasStored || filled.length > 0;

  function submit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    if (!ready) return;
    if (hasStored) {
      onSubmit({});
    } else if (mode === 'link') {
      onSubmit({ link: link.trim() });
    } else {
      onSubmit({ publish_note: note.trim() });
    }
  }

  return (
    <form className="dialog-form subview" onSubmit={submit}>
      {hasStored ? (
        <p className="dialog-text">
          {detail.link
            ? `将标记为已发布，作品链接：${detail.link}`
            : '将标记为已发布，已有发布凭据/备注。'}
        </p>
      ) : mode === 'link' ? (
        <div className="field">
          <label className="field-label" htmlFor="pv-publish-link">
            作品链接
          </label>
          <input
            id="pv-publish-link"
            type="url"
            className="input"
            placeholder="https://"
            value={link}
            onChange={(e) => setLink(e.target.value)}
            autoComplete="off"
            disabled={busy}
          />
          <button
            type="button"
            className="btn link more-toggle"
            onClick={() => setMode('note')}
            disabled={busy}
          >
            没有链接？填发布凭据/备注
          </button>
        </div>
      ) : (
        <div className="field">
          <label className="field-label" htmlFor="pv-publish-note">
            发布凭据/备注
          </label>
          <textarea
            id="pv-publish-note"
            className="input textarea"
            rows={2}
            placeholder="例如：公众号后台已推送，无外链"
            value={note}
            onChange={(e) => setNote(e.target.value)}
            disabled={busy}
          />
          <button
            type="button"
            className="btn link more-toggle"
            onClick={() => setMode('link')}
            disabled={busy}
          >
            改填作品链接
          </button>
        </div>
      )}
      <div className="modal-actions">
        <button type="button" className="btn ghost" onClick={onCancel} disabled={busy}>
          返回
        </button>
        <button type="submit" className="btn" disabled={busy || !ready}>
          {busy ? '发布中' : '发布'}
        </button>
      </div>
    </form>
  );
}

/* ---------------- cover section ---------------- */

// Cover preview tries the thumb first and falls back to the original
// (thumb generation is a scheduler tick job, so it may not exist yet).
function CoverThumb({ id }: { id: number }) {
  const [failed, setFailed] = useState(false);
  return (
    <img
      className="pv-cover-thumb"
      src={failed ? attachmentFileUrl(id) : attachmentThumbUrl(id)}
      alt="封面"
      onError={() => {
        if (!failed) setFailed(true);
      }}
    />
  );
}

// Picks one uploaded image from the pv's own sub-project (the only pool
// the backend accepts as a cover).
function CoverPickerDialog({
  subId,
  busy,
  onClose,
  onPick,
}: {
  subId: number;
  busy: boolean;
  onClose: () => void;
  onPick: (attachmentId: number) => void;
}) {
  const [images, setImages] = useState<UploadedAttachment[] | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [thumbFailed, setThumbFailed] = useState<Set<number>>(new Set());

  const reload = useCallback(async () => {
    try {
      const result = await listAttachments({ kind: 'sub', id: subId });
      setImages(
        result.items.filter(
          (item): item is UploadedAttachment => item.kind === 'uploaded',
        ),
      );
      setLoadError(null);
    } catch (err) {
      setLoadError(describeError(err, '读取失败'));
    }
  }, [subId]);

  useEffect(() => {
    void reload();
  }, [reload]);

  return (
    <Modal title="选择封面" onClose={onClose}>
      {images === null ? (
        loadError ? (
          <LoadErrorRetry message={loadError} onRetry={() => void reload()} />
        ) : (
          <p className="block-loading">读取中</p>
        )
      ) : images.length === 0 ? (
        <p className="block-empty">先在子项目的共享素材里上传图片。</p>
      ) : (
        <div className="att-grid">
          {images.map((item) => (
            <button
              key={item.id}
              type="button"
              className="att-tile"
              disabled={busy}
              onClick={() => onPick(item.id)}
            >
              <img
                className="att-thumb"
                src={
                  item.has_thumb && !thumbFailed.has(item.id)
                    ? attachmentThumbUrl(item.id)
                    : attachmentFileUrl(item.id)
                }
                alt={item.caption ?? item.original_name}
                loading="lazy"
                onError={() => {
                  if (item.has_thumb && !thumbFailed.has(item.id)) {
                    setThumbFailed((prev) => new Set(prev).add(item.id));
                  }
                }}
              />
              <span className="att-caption">
                {item.caption ?? item.original_name}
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

/* ---------------- edit dialog ---------------- */

type PvTextKey =
  | 'title'
  | 'description'
  | 'tags'
  | 'link'
  | 'publish_note'
  | 'diff_note'
  | 'metrics_note';

const PV_FIELD_DEFS: {
  key: PvTextKey;
  label: string;
  kind: 'input' | 'textarea';
  hint?: string;
}[] = [
  { key: 'title', label: '标题', kind: 'input' },
  { key: 'description', label: '简介', kind: 'textarea' },
  { key: 'tags', label: '标签', kind: 'input' },
  { key: 'link', label: '链接', kind: 'input' },
  { key: 'publish_note', label: '发布凭据/备注', kind: 'textarea' },
  { key: 'diff_note', label: '版本差异', kind: 'textarea' },
  { key: 'metrics_note', label: '数据回填', kind: 'textarea', hint: '随时可填、可跳过。' },
];

export function PvEditDialog({
  detail,
  onClose,
  onDone,
  onConflict,
}: {
  detail: PlatformVersionDetail;
  onClose: () => void;
  onDone: (next: PlatformVersionDetail) => void;
  onConflict: (
    current: PlatformVersionDetail | null,
  ) => void | Promise<void>;
}) {
  const [platform, setPlatform] = useState(detail.platform);
  const [publishAt, setPublishAt] = useState(() =>
    detail.publish_at ? utcZToLocalInput(detail.publish_at) : '',
  );
  const [values, setValues] = useState<Record<PvTextKey, string>>(() => {
    const init = {} as Record<PvTextKey, string>;
    for (const { key } of PV_FIELD_DEFS) init[key] = detail[key] ?? '';
    return init;
  });
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [conflicted, setConflicted] = useState(false);

  const knownPlatform = (PLATFORM_OPTIONS as readonly string[]).includes(platform);
  // Empty clears publish_at; a non-empty value must convert to UTC Z.
  const publishAtValid = publishAt === '' || localInputToUtcZ(publishAt) !== null;
  const canSubmit = !submitting && publishAtValid;

  function setValue(key: PvTextKey, value: string) {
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
      const payload: PlatformVersionPatchPayload = {
        revision: detail.revision,
        platform,
        publish_at: publishAt ? (localInputToUtcZ(publishAt) as string) : '',
      };
      for (const { key } of PV_FIELD_DEFS) {
        payload[key] = (values[key] ?? '').trim();
      }
      const next = await patchPlatformVersion(detail.id, payload);
      onDone(next);
    } catch (err) {
      if (isRevisionConflict(err)) {
        try {
          await onConflict(conflictCurrent<PlatformVersionDetail>(err));
          setConflicted(true);
        } catch (refreshError) {
          setError(
            `${describeError(refreshError, '刷新服务器版本失败')}。` +
              '请关闭后重新打开平台版本再试。',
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
    setPlatform(detail.platform);
    setPublishAt(detail.publish_at ? utcZToLocalInput(detail.publish_at) : '');
    const next = {} as Record<PvTextKey, string>;
    for (const { key } of PV_FIELD_DEFS) next[key] = detail[key] ?? '';
    setValues(next);
    setConflicted(false);
    setError(null);
  }

  const beforeTime = PV_FIELD_DEFS.slice(0, 3);
  const afterTime = PV_FIELD_DEFS.slice(3);

  const renderField = ({ key, label, kind, hint }: (typeof PV_FIELD_DEFS)[number]) => (
    <div className="field" key={key}>
      <label className="field-label" htmlFor={`pv-edit-${key}`}>
        {label}
      </label>
      {kind === 'textarea' ? (
        <textarea
          id={`pv-edit-${key}`}
          className="input textarea"
          rows={2}
          value={values[key] ?? ''}
          onChange={(e) => setValue(key, e.target.value)}
          disabled={submitting}
        />
      ) : (
        <input
          id={`pv-edit-${key}`}
          type="text"
          className="input"
          value={values[key] ?? ''}
          onChange={(e) => setValue(key, e.target.value)}
          autoComplete="off"
          disabled={submitting}
        />
      )}
      {hint && <p className="field-hint">{hint}</p>}
    </div>
  );

  return (
    <Modal title="编辑平台版本" onClose={onClose}>
      <form className="dialog-form" onSubmit={onSubmit}>
        <div className="field">
          <label className="field-label" htmlFor="pv-edit-platform">
            平台
          </label>
          <select
            id="pv-edit-platform"
            className="input"
            value={platform}
            onChange={(e) => setPlatform(e.target.value)}
            disabled={submitting}
          >
            {!knownPlatform && <option value={platform}>{platform}</option>}
            {PLATFORM_OPTIONS.map((p) => (
              <option key={p} value={p}>
                {PLATFORM_LABELS[p]}
              </option>
            ))}
          </select>
        </div>
        {beforeTime.map(renderField)}
        <div className="field">
          <label className="field-label" htmlFor="pv-edit-publish-at">
            发布时间（可留空）
          </label>
          <input
            id="pv-edit-publish-at"
            type="datetime-local"
            className="input"
            value={publishAt}
            onChange={(e) => setPublishAt(e.target.value)}
            disabled={submitting}
          />
        </div>
        {afterTime.map(renderField)}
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

export default PlatformVersionDetailDialog;
