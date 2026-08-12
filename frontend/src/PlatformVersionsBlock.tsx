// The 「平台版本」 block on the sub detail page (PRD 7.4): one row per
// platform version with its status badge and publish time, an add dialog
// (platform + optional title) and the full version-detail dialog. The list
// data rides on the sub detail response (platform_versions[]); mutations
// bubble up via onChanged so the host refetches summaries + progress.

import { useState } from 'react';
import type { FormEvent } from 'react';
import { ExternalLink, Plus } from 'lucide-react';
import Modal from './Modal';
import { describeError } from './errors';
import { createPlatformVersion } from './platformVersionsApi';
import {
  PLATFORM_LABELS,
  PLATFORM_OPTIONS,
  PV_STATUS_LABELS,
  platformLabel,
  pvStatusBadgeClass,
} from './platformVersionLabels';
import type { SubDetail } from './projectsApi';
import PlatformVersionDetailDialog from './PlatformVersionDetailDialog';
import { shortDateTime } from './dateUtils';

interface Props {
  detail: SubDetail;
  onChanged: () => void;
}

function PlatformVersionsBlock({ detail, onChanged }: Props) {
  const [adding, setAdding] = useState(false);
  const [openId, setOpenId] = useState<number | null>(null);
  const versions = detail.platform_versions ?? [];

  return (
    <section className="block">
      <header className="block-head">
        <p className="eyebrow">platform versions · 平台版本</p>
        <button type="button" className="btn ghost sm" onClick={() => setAdding(true)}>
          <Plus aria-hidden="true" />
          添加版本
        </button>
      </header>

      {versions.length === 0 ? (
        // Only a planned sub gets the nudge to build versions; the other two
        // intents stay a single calm line (PRD 4.2 — never push publishing).
        detail.publish_intent === 'planned' ? (
          <p className="block-empty">还没有平台版本——发到哪个平台就建哪个。</p>
        ) : detail.publish_intent === 'not_planned' ? (
          <p className="block-empty">不计划发布，这里留白就好。</p>
        ) : (
          <p className="block-empty">发布还没决定，这里先空着。</p>
        )
      ) : (
        <ul className="list">
          {versions.map((pv) => (
            <li key={pv.id} className="list-row upcoming-row">
              <button
                type="button"
                className="sub-open"
                onClick={() => setOpenId(pv.id)}
              >
                <span className="sub-meta">
                  <span className="list-row-title">{platformLabel(pv.platform)}</span>
                  <span className={pvStatusBadgeClass(pv.status)}>
                    {PV_STATUS_LABELS[pv.status]}
                  </span>
                  {pv.publish_at && (
                    <span className="list-row-meta">{shortDateTime(pv.publish_at)}</span>
                  )}
                </span>
                {pv.title && <span className="list-row-sub">{pv.title}</span>}
              </button>
              {pv.link && (
                <div className="list-row-actions">
                  <a
                    className="icon-btn"
                    href={pv.link}
                    target="_blank"
                    rel="noopener"
                    aria-label="打开作品链接"
                  >
                    <ExternalLink aria-hidden="true" width={18} height={18} />
                  </a>
                </div>
              )}
            </li>
          ))}
        </ul>
      )}

      {openId !== null && (
        <PlatformVersionDetailDialog
          pvId={openId}
          onClose={() => setOpenId(null)}
          onChanged={onChanged}
        />
      )}

      {adding && (
        <AddVersionDialog
          subId={detail.id}
          onClose={() => setAdding(false)}
          onDone={() => {
            setAdding(false);
            onChanged();
          }}
        />
      )}
    </section>
  );
}

/* ---------------- add dialog ---------------- */

function AddVersionDialog({
  subId,
  onClose,
  onDone,
}: {
  subId: number;
  onClose: () => void;
  onDone: () => void;
}) {
  const [platform, setPlatform] = useState('');
  const [title, setTitle] = useState('');
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const canSubmit = !submitting && platform !== '';

  async function onSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!canSubmit) return;
    setSubmitting(true);
    setError(null);
    try {
      await createPlatformVersion(subId, {
        platform,
        title: title.trim() || undefined,
      });
      onDone();
    } catch (err) {
      setError(describeError(err, '添加失败'));
      setSubmitting(false);
    }
  }

  return (
    <Modal title="添加平台版本" onClose={onClose}>
      <form className="dialog-form" onSubmit={onSubmit}>
        <div className="field">
          <label className="field-label" htmlFor="pv-add-platform">
            平台
          </label>
          <select
            id="pv-add-platform"
            className="input"
            value={platform}
            onChange={(e) => setPlatform(e.target.value)}
            disabled={submitting}
          >
            <option value="" disabled>
              选择平台
            </option>
            {PLATFORM_OPTIONS.map((p) => (
              <option key={p} value={p}>
                {PLATFORM_LABELS[p]}
              </option>
            ))}
          </select>
        </div>
        <div className="field">
          <label className="field-label" htmlFor="pv-add-title">
            标题（可留空）
          </label>
          <input
            id="pv-add-title"
            type="text"
            className="input"
            value={title}
            onChange={(e) => setTitle(e.target.value)}
            maxLength={500}
            autoComplete="off"
            disabled={submitting}
          />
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

export default PlatformVersionsBlock;
