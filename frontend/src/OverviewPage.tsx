import { useCallback, useEffect, useRef, useState } from 'react';
import type { FormEvent } from 'react';
import {
  ChevronLeft,
  CornerDownLeft,
  FolderInput,
  Plus,
  RotateCcw,
  Trash2,
  Zap,
} from 'lucide-react';
import { describeError as describe } from './errors';
import LoadErrorRetry from './LoadErrorRetry';
import ConvertDialog from './ConvertDialog';
import FastTrackDialog from './FastTrackDialog';
import UpNextBlock from './UpNextBlock';
import { navigate } from './router';
import {
  createInbox,
  discardInbox,
  listInbox,
  restoreInbox,
} from './inboxApi';
import type { InboxCounts, InboxItem, InboxListResponse } from './inboxApi';
import { consume as consumePrefetch } from './prefetch';
import { purgeIn, timeAgo } from './timeAgo';

type View = 'inbox' | 'recycle';

function OverviewPage() {
  const [view, setView] = useState<View>('inbox');
  const [items, setItems] = useState<InboxItem[] | null>(null);
  const [counts, setCounts] = useState<InboxCounts>({ pending: 0, discarded: 0 });
  const [loadError, setLoadError] = useState<string | null>(null);
  const [leaving, setLeaving] = useState<Set<number>>(new Set());
  // Conversion entries (PRD 9.1 / 9.5): which pending item a dialog is
  // open for, plus the calm stay-here notice after a fast-track.
  const [convertItem, setConvertItem] = useState<InboxItem | null>(null);
  const [fastItem, setFastItem] = useState<InboxItem | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  useEffect(() => {
    if (!notice) return;
    const timer = window.setTimeout(() => setNotice(null), 5000);
    return () => window.clearTimeout(timer);
  }, [notice]);

  const reload = useCallback(async () => {
    const status = view === 'inbox' ? 'pending' : 'discarded';
    // The App-level prefetch primes an in-flight listInbox('pending') beside
    // the session probe so this block does not have to wait for the probe
    // before starting its own round-trip. Only the initial 'inbox' mount can
    // consume it — a view switch or a later reload issues a fresh request,
    // otherwise the prefetch would be handing out stale data.
    const primed = view === 'inbox'
      ? consumePrefetch<InboxListResponse>('inbox:pending')
      : null;
    try {
      let data: InboxListResponse;
      if (primed) {
        const settled = await primed;
        if (!settled.ok) throw settled.error;
        data = settled.data;
      } else {
        data = await listInbox(status);
      }
      setItems(data.items);
      setCounts(data.counts);
      setLoadError(null);
    } catch (err) {
      setLoadError(describe(err, '读取失败'));
    }
  }, [view]);

  useEffect(() => {
    setItems(null);
    reload();
  }, [reload]);

  // Fade a row out over --dur-base, then let the reload drop it from the
  // list. The set keeps the transition class scoped per-row.
  const markLeaving = useCallback((id: number) => {
    setLeaving((prev) => {
      const next = new Set(prev);
      next.add(id);
      return next;
    });
    return new Promise<void>((resolve) => {
      window.setTimeout(() => {
        setLeaving((prev) => {
          const next = new Set(prev);
          next.delete(id);
          return next;
        });
        resolve();
      }, 220);
    });
  }, []);

  const onDiscard = useCallback(
    async (id: number) => {
      try {
        await markLeaving(id);
        await discardInbox(id);
        await reload();
      } catch (err) {
        setLoadError(describe(err, '丢弃失败'));
      }
    },
    [markLeaving, reload],
  );

  const onRestore = useCallback(
    async (id: number) => {
      try {
        await markLeaving(id);
        await restoreInbox(id);
        await reload();
      } catch (err) {
        setLoadError(describe(err, '恢复失败'));
      }
    },
    [markLeaving, reload],
  );

  const onCreated = useCallback(
    (item: InboxItem) => {
      // Optimistic: prepend, then reload to sync counts and any server-side
      // fields we don't reconstruct client-side.
      setItems((prev) => (prev ? [item, ...prev] : [item]));
      setCounts((prev) => ({ ...prev, pending: prev.pending + 1 }));
      void reload();
    },
    [reload],
  );

  // Desktop lays these out in two columns (inbox is 2fr, up-next is 1fr);
  // mobile stacks them via the same wrapper — see .overview-grid in app.css.
  if (view === 'recycle') {
    return (
      <div className="overview-grid">
        <RecycleBlock
          items={items}
          loadError={loadError}
          leaving={leaving}
          onRestore={onRestore}
          onRetry={() => void reload()}
          onBack={() => setView('inbox')}
        />
        <UpNextBlock />
      </div>
    );
  }

  return (
    <>
      <div className="overview-grid">
        <InboxBlock
          items={items}
          counts={counts}
          loadError={loadError}
          notice={notice}
          leaving={leaving}
          onCreated={onCreated}
          onDiscard={onDiscard}
          onConvert={setConvertItem}
          onFastTrack={setFastItem}
          onRetry={() => void reload()}
        />
        <UpNextBlock />
      </div>

      {counts.discarded > 0 && (
        <footer className="overview-footer">
          <button
            type="button"
            className="btn link"
            onClick={() => setView('recycle')}
          >
            回收站（{counts.discarded}）
          </button>
        </footer>
      )}

      {convertItem && (
        <ConvertDialog
          itemId={convertItem.id}
          initialName={convertItem.title}
          onClose={() => setConvertItem(null)}
          onDone={(mother) => navigate(`#/projects/${mother.id}`)}
        />
      )}
      {fastItem && (
        <FastTrackDialog
          mode="inbox"
          inboxItemId={fastItem.id}
          initialName={fastItem.title}
          onClose={() => setFastItem(null)}
          onDone={(result) => {
            // Stay here — she may keep triaging. The item leaves the
            // pending list on reload; one calm line confirms it landed.
            setFastItem(null);
            setNotice(
              result.deadline_event
                ? `已转入项目「${result.sub_project.name}」，截止已登记。`
                : `已转入项目「${result.sub_project.name}」。`,
            );
            void reload();
          }}
        />
      )}
    </>
  );
}

/* ---------------- inbox block ---------------- */

interface InboxBlockProps {
  items: InboxItem[] | null;
  counts: InboxCounts;
  loadError: string | null;
  notice: string | null;
  leaving: Set<number>;
  onCreated: (item: InboxItem) => void;
  onDiscard: (id: number) => void;
  onConvert: (item: InboxItem) => void;
  onFastTrack: (item: InboxItem) => void;
  onRetry: () => void;
}

function InboxBlock({
  items,
  counts,
  loadError,
  notice,
  leaving,
  onCreated,
  onDiscard,
  onConvert,
  onFastTrack,
  onRetry,
}: InboxBlockProps) {
  return (
    <section className="block">
      <header className="block-head">
        <p className="eyebrow">inbox · 收件箱</p>
        <span className="block-count" aria-label="待处理条目数">
          {counts.pending}
        </span>
      </header>

      <Composer onCreated={onCreated} />

      {loadError && <LoadErrorRetry message={loadError} onRetry={onRetry} />}
      {notice && <p className="detail-notice">{notice}</p>}

      {items === null ? (
        <p className="block-loading">读取中</p>
      ) : items.length === 0 ? (
        <p className="block-empty">收件箱是空的。想法来了就丢进来。</p>
      ) : (
        <ul className="list">
          {items.map((item) => (
            <li
              key={item.id}
              className={`list-row${leaving.has(item.id) ? ' leaving' : ''}`}
            >
              <div className="list-row-body">
                <span className="list-row-title">{item.title}</span>
                {item.first_reaction && (
                  <span className="list-row-sub">{item.first_reaction}</span>
                )}
                <span className="list-row-meta">{timeAgo(item.created_at)}</span>
                {/* Conversion first, discard last — actions sit under the
                    text so three of them never squeeze a phone row. */}
                <div className="row-btns">
                  <button
                    type="button"
                    className="btn ghost sm"
                    onClick={() => onConvert(item)}
                  >
                    <FolderInput aria-hidden="true" />
                    转项目
                  </button>
                  <button
                    type="button"
                    className="btn ghost sm"
                    onClick={() => onFastTrack(item)}
                  >
                    <Zap aria-hidden="true" />
                    快速通道
                  </button>
                  <button
                    type="button"
                    className="btn ghost sm"
                    onClick={() => onDiscard(item.id)}
                  >
                    <Trash2 aria-hidden="true" />
                    丢弃
                  </button>
                </div>
              </div>
            </li>
          ))}
        </ul>
      )}

    </section>
  );
}

/* ---------------- composer ---------------- */

interface ComposerProps {
  onCreated: (item: InboxItem) => void;
}

function Composer({ onCreated }: ComposerProps) {
  const [title, setTitle] = useState('');
  const [reaction, setReaction] = useState('');
  const [links, setLinks] = useState('');
  const [showMore, setShowMore] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const titleRef = useRef<HTMLInputElement>(null);

  const onSubmit = useCallback(
    async (event: FormEvent<HTMLFormElement>) => {
      event.preventDefault();
      const cleaned = title.trim();
      if (!cleaned || submitting) return;
      setSubmitting(true);
      setError(null);
      try {
        const item = await createInbox({
          title: cleaned,
          first_reaction: reaction.trim() || undefined,
          links: links.trim() || undefined,
        });
        onCreated(item);
        setTitle('');
        setReaction('');
        setLinks('');
        // Keep the expanded state as-is — the user's rhythm is theirs
        // to set. Refocus for continuous capture.
        titleRef.current?.focus();
      } catch (err) {
        setError(describe(err, '保存失败'));
      } finally {
        setSubmitting(false);
      }
    },
    [title, reaction, links, submitting, onCreated],
  );

  return (
    <form className="composer" onSubmit={onSubmit}>
      <input
        ref={titleRef}
        type="text"
        className="input"
        placeholder="记下一个念头，回车即存"
        value={title}
        onChange={(e) => setTitle(e.target.value)}
        disabled={submitting}
        autoComplete="off"
        maxLength={500}
      />
      {showMore && (
        <div className="composer-extras">
          <input
            type="text"
            className="input"
            placeholder="第一反应（可留空）"
            value={reaction}
            onChange={(e) => setReaction(e.target.value)}
            disabled={submitting}
            autoComplete="off"
          />
          <input
            type="text"
            className="input"
            placeholder="相关链接（可留空）"
            value={links}
            onChange={(e) => setLinks(e.target.value)}
            disabled={submitting}
            autoComplete="off"
          />
        </div>
      )}
      <div className="composer-actions">
        <button
          type="button"
          className="btn ghost sm"
          onClick={() => setShowMore((v) => !v)}
        >
          <Plus aria-hidden="true" />
          {showMore ? '收起' : '第一反应 / 链接'}
        </button>
        <button
          type="submit"
          className="btn sm"
          disabled={submitting || title.trim().length === 0}
        >
          <CornerDownLeft aria-hidden="true" />
          {submitting ? '存入中' : '存入'}
        </button>
      </div>
      {error && <p className="composer-error">{error}</p>}
    </form>
  );
}

/* ---------------- recycle block ---------------- */

interface RecycleBlockProps {
  items: InboxItem[] | null;
  loadError: string | null;
  leaving: Set<number>;
  onRestore: (id: number) => void;
  onRetry: () => void;
  onBack: () => void;
}

function RecycleBlock({
  items,
  loadError,
  leaving,
  onRestore,
  onRetry,
  onBack,
}: RecycleBlockProps) {
  return (
    <section className="block">
      <header className="block-head">
        <p className="eyebrow">recycle · 回收站</p>
        <button type="button" className="btn link recycle-back" onClick={onBack}>
          <ChevronLeft aria-hidden="true" width={14} height={14} />
          返回收件箱
        </button>
      </header>

      {loadError && <LoadErrorRetry message={loadError} onRetry={onRetry} />}

      {items === null ? (
        <p className="block-loading">读取中</p>
      ) : items.length === 0 ? (
        <p className="block-empty">
          回收站是空的。丢弃的条目会在这里躺 7 天。
        </p>
      ) : (
        <ul className="list">
          {items.map((item) => (
            <li
              key={item.id}
              className={`list-row${leaving.has(item.id) ? ' leaving' : ''}`}
            >
              <div className="list-row-body">
                <span className="list-row-title">{item.title}</span>
                <span className="list-row-meta">{purgeIn(item.purge_after)}</span>
              </div>
              <div className="list-row-actions">
                <button
                  type="button"
                  className="btn ghost sm"
                  onClick={() => onRestore(item.id)}
                  aria-label="恢复"
                >
                  <RotateCcw aria-hidden="true" />
                  恢复
                </button>
              </div>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}

export default OverviewPage;
