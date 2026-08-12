// The 「复盘」 block on the sub detail page (PRD 8.4 / 6.4). A sub-project has
// at most one review, so this is not a list: the block reads the one record,
// offers one dialog, and hosts the 复盘状态 select — PRD 6.4 puts the status
// and the review text in the same place, so the select moved here off the
// page's field grid. Contract source: src/studio/web/review_record_routes.py
// + src/studio/review_records.py.

import { useCallback, useEffect, useState } from 'react';
import type { FormEvent } from 'react';
import { Pencil, Plus, Trash2 } from 'lucide-react';
import Modal from './Modal';
import { CONFLICT_NOTICE, describeError, isConflict } from './errors';
import LoadErrorRetry from './LoadErrorRetry';
import { REVIEW_STATUS_LABELS, REVIEW_STATUS_OPTIONS } from './labels';
import { patchSubProject } from './projectsApi';
import type { ReviewStatus, SubDetail } from './projectsApi';
import {
  createSubReview,
  deleteReview,
  getSubReview,
  patchReview,
} from './reviewApi';
import type {
  Review,
  ReviewKind,
  ReviewPatchPayload,
  ReviewResponse,
  ReviewTextField,
} from './reviewApi';
import {
  FULL_FIELDS,
  LIGHT_FIELDS,
  REVIEW_KIND_LABELS,
  REVIEW_KIND_OPTIONS,
} from './reviewLabels';

// Every content column, in read/write order. The PATCH always sends all
// eleven, which is what makes the kind toggle non-destructive.
const ALL_FIELDS: ReadonlyArray<{ key: ReviewTextField; label: string }> = [
  ...LIGHT_FIELDS,
  ...FULL_FIELDS,
];

interface Props {
  detail: SubDetail;
  onChanged: () => void;
}

function ReviewBlock({ detail, onChanged }: Props) {
  // null = still loading. { review: null } = no review written yet, which is
  // a 200 and not an error. The two must not collapse into one state.
  const [data, setData] = useState<ReviewResponse | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [editing, setEditing] = useState(false);

  const subId = detail.id;

  const reload = useCallback(async () => {
    try {
      setData(await getSubReview(subId));
      setLoadError(null);
    } catch (err) {
      setLoadError(describeError(err, '读取失败'));
    }
  }, [subId]);

  useEffect(() => {
    setData(null);
    void reload();
  }, [reload]);

  const review = data?.review ?? null;

  // 复盘状态 lives on sub_projects, so it goes through the sub PATCH and the
  // host refetches. Saving the review itself never touches it (PRD 8.4:
  // 复盘完成与否以复盘状态为准，不以字段是否填写判断).
  async function onReviewStatus(value: string) {
    if (busy) return;
    setBusy(true);
    try {
      await patchSubProject(detail.id, {
        revision: detail.revision,
        review_status: value as ReviewStatus,
      });
      setNotice(null);
      onChanged();
    } catch (err) {
      if (isConflict(err)) {
        setNotice(CONFLICT_NOTICE);
        onChanged();
      } else {
        setNotice(describeError(err, '更新失败'));
      }
    } finally {
      setBusy(false);
    }
  }

  // No create dialog: nothing on a review is required, so a form with no
  // required fields would only stand between her and the text. POST an empty
  // record and open the editor on it.
  async function onCreate() {
    if (busy) return;
    setBusy(true);
    try {
      setData({ review: await createSubReview(subId) });
      setNotice(null);
      setEditing(true);
    } catch (err) {
      setNotice(describeError(err, '创建失败'));
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className="block">
      <header className="block-head">
        <p className="eyebrow">review · 复盘</p>
        {/* Which action this is depends on whether a record exists, so it
            stays inert until the fetch answers. */}
        <button
          type="button"
          className="btn ghost sm"
          disabled={busy || data === null}
          onClick={review === null ? () => void onCreate() : () => setEditing(true)}
        >
          {review === null ? <Plus aria-hidden="true" /> : <Pencil aria-hidden="true" />}
          {review === null ? '写复盘' : '编辑'}
        </button>
      </header>

      <div className="field">
        <label className="field-label" htmlFor="rv-status">
          复盘状态
        </label>
        <select
          id="rv-status"
          className="input"
          value={detail.review_status}
          onChange={(e) => void onReviewStatus(e.target.value)}
          disabled={busy}
        >
          {REVIEW_STATUS_OPTIONS.map((v) => (
            <option key={v} value={v}>
              {REVIEW_STATUS_LABELS[v]}
            </option>
          ))}
        </select>
      </div>

      {notice && <p className="detail-notice">{notice}</p>}
      {loadError && (
        <LoadErrorRetry message={loadError} onRetry={() => void reload()} />
      )}

      {data === null ? (
        !loadError && <p className="block-loading">读取中</p>
      ) : review === null ? (
        <p className="block-empty">
          还没有写复盘——想写的时候再写，每个字段都可以留空。
        </p>
      ) : (
        <ReviewReadView review={review} />
      )}

      {editing && review !== null && (
        <ReviewEditDialog
          review={review}
          onClose={() => setEditing(false)}
          onDone={() => {
            setEditing(false);
            void reload();
          }}
          onStale={() => void reload()}
        />
      )}
    </section>
  );
}

/* ---------------- read view ---------------- */

function ReviewReadView({ review }: { review: Review }) {
  const shown: ReadonlyArray<{ key: ReviewTextField; label: string }> =
    review.review_kind === 'full' ? ALL_FIELDS : LIGHT_FIELDS;
  // PRD 8.4: 此处定义的是结构，不是义务 — an unfilled field leaves no hole.
  const rows = shown.filter(({ key }) => review[key]);
  const allEmpty = ALL_FIELDS.every(({ key }) => !review[key]);
  // Switching back to 轻复盘 hides the six extras but the backend never
  // deletes them, so say out loud that the text is still in there.
  const hiddenFull =
    review.review_kind === 'light' && FULL_FIELDS.some(({ key }) => review[key]);

  return (
    <>
      <div className="detail-status">
        <span className="badge">{REVIEW_KIND_LABELS[review.review_kind]}</span>
      </div>

      {allEmpty ? (
        <p className="block-empty">复盘已经开了个头，还没写内容。</p>
      ) : (
        rows.length > 0 && (
          <dl className="info-list">
            {rows.map(({ key, label }) => (
              <div className="info-item" key={key}>
                <dt className="info-label">{label}</dt>
                <dd className="info-value">{review[key]}</dd>
              </div>
            ))}
          </dl>
        )
      )}

      {hiddenFull && (
        <p className="block-empty">完整复盘那几项里还有内容，切到完整复盘就能看到。</p>
      )}
    </>
  );
}

/* ---------------- edit dialog ---------------- */

function ReviewEditDialog({
  review,
  onClose,
  onDone,
  onStale,
}: {
  review: Review;
  onClose: () => void;
  onDone: () => void;
  onStale: () => void;
}) {
  const [kind, setKind] = useState<ReviewKind>(review.review_kind);
  const [values, setValues] = useState<Record<ReviewTextField, string>>(() => {
    const init = {} as Record<ReviewTextField, string>;
    for (const { key } of ALL_FIELDS) init[key] = review[key] ?? '';
    return init;
  });
  const [submitting, setSubmitting] = useState(false);
  const [deleting, setDeleting] = useState(false);
  const [confirming, setConfirming] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const busy = submitting || deleting;

  function setValue(key: ReviewTextField, value: string) {
    setValues((prev) => ({ ...prev, [key]: value }));
  }

  // A 409 means the record moved on elsewhere. Keep her text on screen and
  // refetch behind the dialog: the prop comes back with a fresh revision, so
  // the next 保存 goes through.
  //
  // Deliberately not CONFLICT_NOTICE. That string promises 「已刷新」, which is
  // true everywhere else because the view she is reading really does reload in
  // front of her — here it must not, or she loses the prose she just typed. So
  // this one call site states what is actually true: the text is still hers,
  // and saving again wins over the other side (PRD 11: 必须检测并明确提示，
  // 禁止静默覆盖 — a retry after this notice is not silent).
  function onMutationError(err: unknown, fallback: string) {
    if (isConflict(err)) {
      setError('内容在别处已更新。你写的还在这里，直接保存会覆盖那边的版本。');
      onStale();
    } else {
      setError(describeError(err, fallback));
    }
  }

  async function onSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (busy) return;
    setSubmitting(true);
    setError(null);
    try {
      // Full-form semantics: every field goes every time, empty clears to
      // NULL. The six extras ride along even in 轻复盘 — that is what keeps
      // the kind toggle from costing her text.
      const payload: ReviewPatchPayload = {
        revision: review.revision,
        review_kind: kind,
      };
      for (const { key } of ALL_FIELDS) payload[key] = values[key].trim();
      await patchReview(review.id, payload);
      onDone();
    } catch (err) {
      onMutationError(err, '保存失败');
      setSubmitting(false);
    }
  }

  async function onDelete() {
    if (busy) return;
    setDeleting(true);
    setError(null);
    try {
      await deleteReview(review.id, review.revision);
      onDone();
    } catch (err) {
      onMutationError(err, '删除失败');
      setDeleting(false);
    }
  }

  return (
    <Modal title="复盘" onClose={onClose}>
      <form className="dialog-form" onSubmit={onSubmit}>
        <div className="field">
          <span className="field-label">形式</span>
          <div className="chip-row rv-kind-chips">
            {REVIEW_KIND_OPTIONS.map((option) => (
              <button
                key={option}
                type="button"
                className={`filter-chip${kind === option ? ' on' : ''}`}
                aria-pressed={kind === option}
                disabled={busy}
                onClick={() => setKind(option)}
              >
                {REVIEW_KIND_LABELS[option]}
              </button>
            ))}
          </div>
        </div>

        {LIGHT_FIELDS.map(({ key, label }) => (
          <div className="field" key={key}>
            <label className="field-label" htmlFor={`rv-${key}`}>
              {label}
            </label>
            {/* satisfaction is a free-text column, not an enum: 「还行」 and
                「8/10」 are both valid answers, so it stays a plain input. */}
            {key === 'satisfaction' ? (
              <input
                id={`rv-${key}`}
                type="text"
                className="input"
                value={values[key]}
                onChange={(e) => setValue(key, e.target.value)}
                autoComplete="off"
                disabled={busy}
              />
            ) : (
              <textarea
                id={`rv-${key}`}
                className="input textarea"
                rows={2}
                value={values[key]}
                onChange={(e) => setValue(key, e.target.value)}
                disabled={busy}
              />
            )}
          </div>
        ))}

        {kind === 'full' && (
          <>
            <p className="info-group-title">完整复盘（在轻复盘之上）</p>
            {FULL_FIELDS.map(({ key, label }) => (
              <div className="field" key={key}>
                <label className="field-label" htmlFor={`rv-${key}`}>
                  {label}
                </label>
                <textarea
                  id={`rv-${key}`}
                  className="input textarea"
                  rows={2}
                  value={values[key]}
                  onChange={(e) => setValue(key, e.target.value)}
                  disabled={busy}
                />
                {key === 'publish_data_note' && (
                  <p className="field-hint">没回填数据就留空，不用为了填而填。</p>
                )}
              </div>
            ))}
          </>
        )}

        {error && <p className="composer-error">{error}</p>}
        <div className="modal-actions">
          <button type="button" className="btn ghost" onClick={onClose} disabled={busy}>
            取消
          </button>
          <button type="submit" className="btn" disabled={busy}>
            {submitting ? '保存中' : '保存'}
          </button>
        </div>
      </form>

      {/* Deletion is permanent here, so it sits below a hairline and asks
          once before it fires. */}
      {confirming ? (
        <div className="subview">
          <p className="dialog-text">
            删除后不能恢复，复盘记录没有回收站。确定删除？
          </p>
          <div className="modal-actions">
            <button
              type="button"
              className="btn ghost"
              disabled={busy}
              onClick={() => setConfirming(false)}
            >
              取消
            </button>
            <button
              type="button"
              className="btn danger"
              disabled={busy}
              onClick={() => void onDelete()}
            >
              {deleting ? '删除中' : '删除'}
            </button>
          </div>
        </div>
      ) : (
        <div className="detail-actions subview">
          <button
            type="button"
            className="btn danger"
            disabled={busy}
            onClick={() => setConfirming(true)}
          >
            <Trash2 aria-hidden="true" />
            删除
          </button>
        </div>
      )}
    </Modal>
  );
}

export default ReviewBlock;
