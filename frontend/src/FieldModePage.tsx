// 现场模式 (PRD 7.2 / unit 6.5) — the shoot-floor view of one video
// sub-project's storyboard, and the only screen in this app that survives
// losing the network.
//
// The whole page is built around one sentence from PRD 7.2: 同步失败必须保留
// 本地内容并显示「未同步」状态，不得清空或伪装成功. So the local write is the
// commitment and the upload is opportunistic — never the other way round — and
// there is no code path anywhere below that drops a queued edit except a
// server 200 or her own 放弃我的改动.
//
// Scope is 评估 Q11's: this page and nothing else. No service worker, no
// app-shell cache, no offline behaviour anywhere but here. It also renders no
// reference images at all — that is deliberate (§4.2 of the unit spec): the
// job is many shots per screen with large tap targets, thumbnails would triple
// the row height, and offline every one of them would draw broken.

import { Fragment, useCallback, useEffect, useRef, useState } from 'react';
import { ChevronLeft } from 'lucide-react';
import { ApiError, fetchMe, getSessionCsrfToken } from './api';
import { describeError, isConflict, isNetworkFailure } from './errors';
import LoadErrorRetry from './LoadErrorRetry';
import {
  BACK_TO_SUB,
  CONFLICT_DISCARD,
  CONFLICT_LOCAL_PREFIX,
  CONFLICT_OVERWRITE,
  CONFLICT_SERVER_PREFIX,
  FIELD_MODE_LABEL,
  NOTE_COLLAPSE,
  NOTE_EMPTY,
  NOT_SYNCED,
  NOT_SYNCED_CONFLICT,
  NO_SNAPSHOT,
  OFFLINE_IDLE,
  STORAGE_UNAVAILABLE,
  SYNC_ACTION,
  SYNC_INTERRUPTED,
  conflictSide,
  offlineQueued,
  onlineQueued,
  syncProgress,
  syncSummary,
} from './fieldLabels';
import {
  acknowledgeQueued,
  createMutationId,
  dropQueued,
  isStorageAvailable,
  putQueued,
  putQueuedIfCurrent,
  readQueue,
  readSnapshot,
  writeSnapshot,
} from './fieldStore';
import type { QueuedEdit } from './fieldStore';
import { navigate } from './router';
import { getShot, listShots, patchShot } from './storyboardApi';
import type { Shot, ShotPatchPayload, ShotStatus } from './storyboardApi';
import {
  SHOT_FIELDS,
  SHOT_FIELD_LABELS,
  SHOT_STATUS_DOT,
  SHOT_STATUS_LABELS,
  SHOT_STATUS_OPTIONS,
} from './storyboardLabels';

// The 拍法 fields, same three the storyboard row prints.
const SHOOT_FIELDS = SHOT_FIELDS.filter((field) => field.group === 'shoot');

type QueueMap = Record<number, QueuedEdit>;

type PushResult = 'ok' | 'conflict' | 'orphaned' | 'network' | 'error' | 'noop';

interface Props {
  motherId: number;
  subId: number;
}

function FieldModePage({ motherId, subId }: Props) {
  // null = still loading (or nothing to show), [] = genuinely empty.
  const [items, setItems] = useState<Shot[] | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [queue, setQueue] = useState<QueueMap>({});
  // Set only by an ApiError with status 0, cleared only by a request that
  // succeeds (or by the browser's `online` hint). navigator.onLine is never
  // consulted — it reports the network interface, not reachability.
  const [offline, setOffline] = useState(false);
  const [storageOk, setStorageOk] = useState(true);
  const [queueReadFailed, setQueueReadFailed] = useState(false);
  const [syncing, setSyncing] = useState<{ done: number; total: number } | null>(
    null,
  );
  const [summary, setSummary] = useState<string | null>(null);
  const [openNote, setOpenNote] = useState<number | null>(null);
  const [busyShot, setBusyShot] = useState<number | null>(null);

  // Sync walks the queue one row at a time and every step reads the result of
  // the last, so the async paths read refs rather than the render's closure.
  const itemsRef = useRef<Shot[] | null>(null);
  const queueRef = useRef<QueueMap>({});
  const storageOkRef = useRef(true);
  const queueReadFailedRef = useRef(false);
  const loadGenerationRef = useRef(0);
  // Network work may sit behind an older PATCH and re-read queueRef much
  // later. Track the exact in-memory mutations known to be on disk so neither
  // an explicit sync nor an already-enqueued push can send a newer failed put.
  const durableMutationsRef = useRef<Record<number, string>>({});
  // Local writes and network sends have different chains. IndexedDB remains
  // the first commitment and is serialized only for this shot; PATCHes then
  // run one at a time so an old response can never race a newer response.
  const localWriteChainsRef = useRef<Record<number, Promise<boolean>>>({});
  const pushChainsRef = useRef<Record<number, Promise<PushResult>>>({});

  const applyItems = useCallback((next: Shot[] | null) => {
    itemsRef.current = next;
    setItems(next);
  }, []);

  const applyQueue = useCallback((next: QueueMap) => {
    queueRef.current = next;
    setQueue(next);
  }, []);

  function applyStorageStatus(ok: boolean) {
    storageOkRef.current = ok;
    setStorageOk(ok);
  }

  function applyQueueReadStatus(failed: boolean) {
    queueReadFailedRef.current = failed;
    setQueueReadFailed(failed);
  }

  function enqueueLocalWrite(
    shotId: number,
    operation: () => Promise<boolean>,
  ): Promise<boolean> {
    const previous = localWriteChainsRef.current[shotId] ?? Promise.resolve(true);
    const task = previous.catch(() => false).then(operation);
    localWriteChainsRef.current[shotId] = task;
    void task.finally(() => {
      if (localWriteChainsRef.current[shotId] === task) {
        delete localWriteChainsRef.current[shotId];
      }
    });
    return task;
  }

  /* ---------------- load (§4.1) ---------------- */

  const load = useCallback(async () => {
    const generation = loadGenerationRef.current + 1;
    loadGenerationRef.current = generation;
    // The queue comes first so pending edits are on screen before the network
    // has answered — what she wrote is hers whether or not the server replies.
    const [available, queued] = await Promise.all([
      isStorageAvailable(),
      readQueue(subId),
    ]);
    if (loadGenerationRef.current !== generation) return;
    applyStorageStatus(available && queued.ok);
    applyQueueReadStatus(!queued.ok);
    const map: QueueMap = {};
    if (queued.ok) {
      for (const row of queued.rows) map[row.shotId] = row;
      durableMutationsRef.current = Object.fromEntries(
        queued.rows.map((row) => [row.shotId, row.mutationId]),
      );
      applyQueue(map);
    }

    try {
      const result = await listShots(subId);
      if (loadGenerationRef.current !== generation) return;
      applyItems(result.items);
      setOffline(false);
      setLoadError(null);
      void writeSnapshot(subId, result.items);
    } catch (err) {
      if (loadGenerationRef.current !== generation) return;
      if (isNetworkFailure(err)) {
        setOffline(true);
        const snapshot = await readSnapshot(subId);
        if (loadGenerationRef.current !== generation) return;
        if (snapshot === null) {
          // Nothing preloaded and nothing to fetch. Say so plainly rather than
          // render an empty storyboard that looks like a storyboard with no
          // shots in it.
          applyItems(null);
          setLoadError(NO_SNAPSHOT);
        } else {
          applyItems(snapshot.items);
          setLoadError(null);
        }
      } else {
        setLoadError(describeError(err, '读取失败'));
      }
    }
  }, [subId, applyItems, applyQueue]);

  useEffect(() => {
    applyItems(null);
    setLoadError(null);
    setSummary(null);
    setOpenNote(null);
    window.scrollTo(0, 0);
    void load();
    return () => {
      loadGenerationRef.current += 1;
    };
  }, [load, applyItems]);

  useEffect(() => {
    // A hint and nothing more (§6): the browser saying the interface came back
    // re-enables the online wording, it never starts a sync. There is no
    // matching `offline` listener — the browser is not authoritative about
    // reachability, our own failed requests are.
    const onOnline = () => setOffline(false);
    window.addEventListener('online', onOnline);
    return () => window.removeEventListener('online', onOnline);
  }, []);

  /* ---------------- local state helpers ---------------- */

  function replaceShot(updated: Shot) {
    const prev = itemsRef.current;
    if (prev === null) return;
    const next = prev.map((shot) => (shot.id === updated.id ? updated : shot));
    applyItems(next);
    // Keep the offline copy in step with the server, revision included, so a
    // reload after a partial sync does not re-queue against a stale number.
    void writeSnapshot(subId, next);
  }

  function removeFromQueue(shotId: number) {
    void enqueueLocalWrite(shotId, async () => {
      const stored = await dropQueued(shotId);
      if (stored) {
        delete durableMutationsRef.current[shotId];
        const next = { ...queueRef.current };
        delete next[shotId];
        applyQueue(next);
      }
      return stored;
    }).then((stored) => {
      if (!stored) applyStorageStatus(false);
    });
  }

  async function markQueued(
    shotId: number,
    state: QueuedEdit['state'],
    lastError?: string,
  ): Promise<void> {
    const stored = await enqueueLocalWrite(shotId, async () => {
      const row = queueRef.current[shotId];
      if (row === undefined) return true;
      const updated: QueuedEdit = { ...row, state, lastError };
      delete durableMutationsRef.current[shotId];
      const saved = await putQueuedIfCurrent(row.mutationId, updated);
      if (saved) {
        durableMutationsRef.current[shotId] = updated.mutationId;
        applyQueue({ ...queueRef.current, [shotId]: updated });
      }
      return saved;
    });
    if (!stored) applyStorageStatus(false);
  }

  async function acknowledgeSuccess(sent: QueuedEdit, updated: Shot) {
    replaceShot(updated);
    // This acknowledgement is part of the same per-shot local mutation chain
    // as taps and debounced note writes. Otherwise a response arriving during
    // an IndexedDB put can delete or fail to rebase the newer mutation.
    const stored = await enqueueLocalWrite(sent.shotId, async () => {
      const current = queueRef.current[sent.shotId];
      const currentWasDurable =
        current !== undefined &&
        durableMutationsRef.current[sent.shotId] === current.mutationId;
      delete durableMutationsRef.current[sent.shotId];
      if (current?.mutationId === sent.mutationId) {
        const next = { ...queueRef.current };
        delete next[sent.shotId];
        applyQueue(next);
      } else if (current !== undefined) {
        // A newer local edit landed while this request was in flight. Keep it,
        // but continue from the revision the server just accepted.
        const rebased: QueuedEdit = {
          ...current,
          baseRevision: updated.revision,
          state: 'pending',
          lastError: undefined,
        };
        applyQueue({ ...queueRef.current, [sent.shotId]: rebased });
      }
      const saved = await acknowledgeQueued(sent, updated.revision);
      if (
        saved &&
        currentWasDurable &&
        current !== undefined &&
        current.mutationId !== sent.mutationId
      ) {
        durableMutationsRef.current[sent.shotId] = current.mutationId;
      }
      return saved;
    });
    if (!stored) applyStorageStatus(false);
  }

  /* ---------------- one row, one attempt (§7) ---------------- */

  async function pushOne(edit: QueuedEdit): Promise<PushResult> {
    // Against the house convention, which sends the whole form on every save:
    // this sends only the fields the edit actually touched, plus revision. She
    // has been offline holding a stale copy, and the other end may well have
    // filled in a 景别 in the meantime — a full-form PATCH from here would
    // wipe it without anyone deciding to.
    const payload: ShotPatchPayload = { revision: edit.baseRevision };
    if (edit.shot_status !== undefined) payload.shot_status = edit.shot_status;
    // '' clears a nullable column back to NULL — the house convention.
    if (edit.field_note !== undefined) payload.field_note = edit.field_note ?? '';

    // When this page was reopened offline, App.tsx let the route through
    // without a session probe, so there is no CSRF token in memory and every
    // non-GET would answer 403. Fetch one lazily, at the first moment we
    // actually need to write. A failure here needs no handling of its own —
    // the PATCH below fails the same way and reports it honestly.
    if (getSessionCsrfToken() === null) {
      try {
        await fetchMe();
      } catch {
        // Reported by the request below.
      }
    }

    try {
      const updated = await patchShot(edit.shotId, payload);
      await acknowledgeSuccess(edit, updated);
      setOffline(false);
      return 'ok';
    } catch (err) {
      if (err instanceof ApiError && err.status === 404) {
        // A hard delete on the other device has no server row to overwrite.
        // Keep the local draft as a visible tombstone until she copies or
        // explicitly discards it.
        await markQueued(
          edit.shotId,
          'orphaned',
          '这个镜头已在其他设备删除，本地改动仍保留在这台手机上。',
        );
        return 'orphaned';
      }
      if (isConflict(err)) {
        // Refetch so the row can print what the server actually holds. The
        // choice offered in §7.1 is only an informed one if she can see the
        // side she would be overwriting.
        try {
          replaceShot(await getShot(edit.shotId));
        } catch {
          // Best effort — the 别处已改 marker stands either way.
        }
        await markQueued(edit.shotId, 'conflict');
        return 'conflict';
      }
      if (isNetworkFailure(err)) {
        setOffline(true);
        return 'network';
      }
      await markQueued(edit.shotId, 'failed', describeError(err, '同步失败'));
      return 'error';
    }
  }

  function enqueuePush(shotId: number, explicit = false): Promise<PushResult> {
    const previous = pushChainsRef.current[shotId] ?? Promise.resolve('noop');
    const task = previous
      .catch((): PushResult => 'error')
      .then(async (previousResult): Promise<PushResult> => {
        // Do not let edits queued behind a request that just lost the network
        // burn through the same dead connection. A later explicit 同步 creates
        // a fresh chain and is still allowed to try.
        if (!explicit && previousResult === 'network') return 'network';
        const current = queueRef.current[shotId];
        if (current === undefined) return 'noop';
        if (current.state === 'conflict') return 'conflict';
        if (current.state === 'orphaned') return 'orphaned';
        if (durableMutationsRef.current[shotId] !== current.mutationId) {
          return 'error';
        }
        return pushOne(current);
      });
    pushChainsRef.current[shotId] = task;
    void task.finally(() => {
      if (pushChainsRef.current[shotId] === task) {
        delete pushChainsRef.current[shotId];
      }
    });
    return task;
  }

  /* ---------------- editing (§5) ---------------- */

  // Every edit on this page goes through here — a status tap and a note save
  // are the same operation with a different field.
  function applyEdit(
    shot: Shot,
    change: { shot_status?: ShotStatus; field_note?: string },
    opportunistic = true,
  ): Promise<boolean> {
    if (queueReadFailedRef.current) return Promise.resolve(false);
    // Serialize local writes, not the user's gestures. A second tap can be
    // accepted immediately, then merges from the first version after that
    // version has reached IndexedDB. Network latency never blocks this chain.
    return enqueueLocalWrite(shot.id, async () => {
        const existing = queueRef.current[shot.id];
        const currentShot =
          itemsRef.current?.find((candidate) => candidate.id === shot.id) ?? shot;
        const currentStatus = existing?.shot_status ?? currentShot.shot_status;
        const currentNote =
          existing?.field_note !== undefined
            ? (existing.field_note ?? '')
            : (currentShot.field_note ?? '');
        const changed =
          (change.shot_status !== undefined &&
            change.shot_status !== currentStatus) ||
          (change.field_note !== undefined && change.field_note !== currentNote);

        // Blur after a debounced local note save reaches this path: there is
        // no second local version to create, but the already-durable version
        // may now be uploaded opportunistically.
        if (!changed) {
          if (
            opportunistic &&
            existing !== undefined &&
            storageOkRef.current &&
            !offline
          ) {
            void enqueuePush(shot.id);
          }
          return storageOkRef.current;
        }

        const merged: QueuedEdit = {
          shotId: shot.id,
          subId,
          mutationId: createMutationId(),
          // One row per shot, merged in place: 完成 then 需补拍 is one pending
          // edit at 需补拍, which keeps the queue count meaningful mid-shoot.
          shot_status:
            change.shot_status !== undefined
              ? change.shot_status
              : existing?.shot_status,
          field_note:
            change.field_note !== undefined
              ? change.field_note
              : existing?.field_note,
          shotDescription: existing?.shotDescription ?? currentShot.description,
          // Keep the earliest unresolved server base. A successful older
          // mutation rebases a newer queued version in acknowledgeSuccess().
          baseRevision: existing?.baseRevision ?? currentShot.revision,
          editedAt: new Date().toISOString(),
          state: 'pending',
        };

        setSummary(null);
        // The local write resolves before the UI moves. Showing the tap as
        // taken and then discovering the store refused it would be exactly the
        // pretence PRD 7.2 forbids, one layer lower down.
        const stored = await putQueued(merged);
        if (stored) durableMutationsRef.current[shot.id] = merged.mutationId;
        applyStorageStatus(stored);
        applyQueue({ ...queueRef.current, [shot.id]: merged });

        // Never send a mutation that failed its local commitment. A previous
        // durable row for this shot may still be on disk; acknowledging this
        // unsaved version could otherwise rebase and resurrect that old row.
        if (!stored) return false;

        // Opportunistic only while this render has reason to think there is a
        // network. Recovery remains her explicit 同步 action.
        if (opportunistic && !offline) void enqueuePush(shot.id);
        return stored;
    });
  }

  /* ---------------- explicit sync (§7) ---------------- */

  // The 同步 button is the only thing that calls this. Never on reconnect,
  // never on an interval, never on focus — PRD 7.2 says 恢复连接后显式同步.
  async function runSync() {
    if (syncing !== null || queueReadFailedRef.current) return;
    // Shot order, so the progress count matches what she is looking at.
    const ordered = (itemsRef.current ?? [])
      .map((shot) => queueRef.current[shot.id])
      .filter((row): row is QueuedEdit => row !== undefined);
    const seen = new Set(ordered.map((row) => row.shotId));
    const currentIds = new Set(
      (itemsRef.current ?? []).map((shot) => shot.id),
    );
    const rows = [
      ...ordered,
      ...Object.values(queueRef.current).filter((row) => !seen.has(row.shotId)),
    ].filter(
      (row) => row.state !== 'orphaned' && currentIds.has(row.shotId),
    );
    if (rows.length === 0) return;

    setSummary(null);
    let ok = 0;
    let conflict = 0;
    let failed = 0;
    let aborted = false;

    for (let index = 0; index < rows.length; index += 1) {
      setSyncing({ done: index + 1, total: rows.length });
      // Re-read: an earlier row's refetch may have rewritten this one.
      const row = queueRef.current[rows[index].shotId];
      if (row === undefined) continue;
      const result = await enqueuePush(row.shotId, true);
      if (result === 'ok') {
        ok += 1;
      } else if (result === 'conflict') {
        conflict += 1;
      } else if (result === 'orphaned') {
        conflict += 1;
      } else if (result === 'noop') {
        // An opportunistic request ahead of this explicit run already
        // confirmed the same row. There is nothing left to count as failed.
        continue;
      } else if (result === 'error') {
        failed += 1;
      } else {
        // The network is gone; continuing would only burn the remaining rows
        // against a connection that is not there.
        await markQueued(row.shotId, 'failed', SYNC_INTERRUPTED);
        failed += 1;
        aborted = true;
        break;
      }
    }

    setSyncing(null);
    setSummary(syncSummary(ok, conflict, failed, aborted));
  }

  /* ---------------- conflict resolution (§7.1) ---------------- */

  async function overwrite(shot: Shot) {
    const row = queueRef.current[shot.id];
    if (row === undefined || busyShot !== null || syncing !== null) return;
    setSummary(null);
    setBusyShot(shot.id);
    try {
      const fresh = await getShot(shot.id);
      replaceShot(fresh);
      // A deliberate, informed overwrite: she is choosing it after being shown
      // the other side. PRD 7.2 forbids doing this silently, not doing it.
      const stored = await enqueueLocalWrite(shot.id, async () => {
        const current = queueRef.current[shot.id];
        if (current === undefined) return true;
        const rebased: QueuedEdit = {
          ...current,
          baseRevision: fresh.revision,
          state: 'pending',
          lastError: undefined,
        };
        delete durableMutationsRef.current[shot.id];
        applyQueue({ ...queueRef.current, [shot.id]: rebased });
        const saved = await putQueuedIfCurrent(current.mutationId, rebased);
        if (saved) durableMutationsRef.current[shot.id] = rebased.mutationId;
        return saved;
      });
      applyStorageStatus(stored);
      if (!stored) return;
      await enqueuePush(shot.id, true);
    } catch (err) {
      if (isNetworkFailure(err)) setOffline(true);
      else await markQueued(shot.id, 'failed', describeError(err, '同步失败'));
    } finally {
      setBusyShot(null);
    }
  }

  // The one path other than a server 200 that drops a queued row, and she has
  // to say so herself. The server's value is already in `items` from the
  // conflict refetch, so removing the overlay is all it takes to show it.
  function discard(shotId: number) {
    if (busyShot !== null || syncing !== null) return;
    setSummary(null);
    if (openNote === shotId) setOpenNote(null);
    removeFromQueue(shotId);
  }

  async function copyOrphan(edit: QueuedEdit) {
    const lines = [
      edit.shotDescription
        ? `镜头：${edit.shotDescription}`
        : `已删除的镜头 #${edit.shotId}`,
      `本地改动：${conflictSide(edit.shot_status, edit.field_note)}`,
    ];
    try {
      await navigator.clipboard.writeText(lines.join('\n'));
      setSummary('已复制这条本地改动。');
    } catch {
      setSummary('复制失败；本地内容仍保留，请在下方手动选择。');
    }
  }

  /* ---------------- render ---------------- */

  const backLink = (
    <nav className="crumb" aria-label="路径">
      <button
        type="button"
        className="btn link back-link"
        onClick={() => navigate(`#/projects/${motherId}/subs/${subId}`)}
      >
        <ChevronLeft aria-hidden="true" width={14} height={14} />
        {BACK_TO_SUB}
      </button>
      <span className="crumb-sep" aria-hidden="true">
        ›
      </span>
      <span className="crumb-current">{FIELD_MODE_LABEL}</span>
    </nav>
  );

  if (items === null) {
    return (
      <>
        {backLink}
        {loadError ? (
          <LoadErrorRetry message={loadError} onRetry={() => void load()} />
        ) : (
          <p className="block-loading">读取中</p>
        )}
      </>
    );
  }

  const itemById = new Map(items.map((shot) => [shot.id, shot]));
  const orphanRows = Object.values(queue).filter(
    (row) => row.state === 'orphaned' || !itemById.has(row.shotId),
  );
  const orphanIds = new Set(orphanRows.map((row) => row.shotId));
  const visibleItems = items.filter((shot) => !orphanIds.has(shot.id));
  const syncableCount = Object.values(queue).filter(
    (row) => !orphanIds.has(row.shotId),
  ).length;
  const pendingCount = Object.keys(queue).length;
  const stripText =
    syncing !== null
      ? syncProgress(syncing.done, syncing.total)
      : syncableCount === 0 && orphanRows.length > 0
        ? `${orphanRows.length} 条本地改动等待处理`
        : offline
          ? pendingCount > 0
            ? offlineQueued(pendingCount)
            : OFFLINE_IDLE
          : pendingCount > 0
            ? onlineQueued(pendingCount)
            : null;
  // Amber is for 「something of yours is still on this phone」, nothing else:
  // plain offline with an empty queue is information, not a warning.
  const stripWarn = syncing === null && pendingCount > 0;
  const showStrip =
    stripText !== null || summary !== null || !storageOk || queueReadFailed;
  const busy = syncing !== null;

  return (
    <>
      {backLink}

      {showStrip && (
        <div className="fm-strip">
          {stripText !== null && (
            <div className="fm-strip-line">
              <span className={`fm-strip-text${stripWarn ? ' warn' : ''}`}>
                {stripText}
              </span>
              {/* The only trigger for a sync in the entire unit. It shows
                  whenever there is something queued, offline flag included:
                  that flag is our inference from the last failed request, and
                  §6 says the browser may never correct it (hotel wifi keeps
                  navigator.onLine true, so no `online` event ever fires). She
                  is the one who knows the signal came back, so she keeps the
                  button — and an explicit tap is never automatic sync. */}
              {syncableCount > 0 && syncing === null && (
                <button
                  type="button"
                  className="btn sm"
                  onClick={() => void runSync()}
                >
                  {SYNC_ACTION}
                </button>
              )}
            </div>
          )}
          {summary !== null && <p className="fm-strip-note">{summary}</p>}
          {!storageOk && !queueReadFailed && (
            <p className="fm-strip-note warn">{STORAGE_UNAVAILABLE}</p>
          )}
          {queueReadFailed && (
            <p className="fm-strip-note warn">
              无法读取这台手机上的待同步内容；为避免覆盖旧草稿，已暂停编辑。请重试页面。
            </p>
          )}
        </div>
      )}

      {visibleItems.length === 0 && orphanRows.length === 0 ? (
        <p className="block-empty">这份分镜是空的。</p>
      ) : visibleItems.length > 0 ? (
        <ul className="fm-list">
          {visibleItems.map((shot, index) => (
            <FieldRow
              key={shot.id}
              shot={shot}
              index={index}
              queued={queue[shot.id]}
              disabled={busy || queueReadFailed || busyShot === shot.id}
              noteOpen={openNote === shot.id}
              onOpenNote={() => setOpenNote(shot.id)}
              onCloseNote={() => setOpenNote(null)}
              onStatus={(status) => void applyEdit(shot, { shot_status: status })}
              onNote={(text, opportunistic) =>
                applyEdit(shot, { field_note: text }, opportunistic)
              }
              onOverwrite={() => void overwrite(shot)}
              onDiscard={() => discard(shot.id)}
            />
          ))}
        </ul>
      ) : null}

      {orphanRows.length > 0 && (
        <section className="block" aria-labelledby="fm-orphan-heading">
          <header className="block-head">
            <h2 id="fm-orphan-heading" className="eyebrow">
              已在其他设备删除的镜头
            </h2>
          </header>
          <p className="field-hint">
            服务端已经没有这些镜头；本地改动不会自动丢弃。请先复制需要的内容，再决定是否放弃。
          </p>
          <ul className="fm-list">
            {orphanRows.map((edit) => (
              <OrphanRow
                key={edit.shotId}
                edit={edit}
                disabled={busy || busyShot === edit.shotId}
                onCopy={() => void copyOrphan(edit)}
                onDiscard={() => discard(edit.shotId)}
              />
            ))}
          </ul>
        </section>
      )}
    </>
  );
}

function OrphanRow({
  edit,
  disabled,
  onCopy,
  onDiscard,
}: {
  edit: QueuedEdit;
  disabled: boolean;
  onCopy: () => void;
  onDiscard: () => void;
}) {
  return (
    <li className="fm-row">
      <div className="fm-row-head">
        <span className="sb-index">已删除的镜头 #{edit.shotId}</span>
        <span className="fm-mark warn">未同步 · 服务端已删除</span>
      </div>
      {edit.shotDescription && <p className="fm-desc">{edit.shotDescription}</p>}
      <div className="fm-conflict">
        <p className="fm-conflict-line">
          <span className="sb-key">{CONFLICT_LOCAL_PREFIX}</span>
          {conflictSide(edit.shot_status, edit.field_note)}
        </p>
        {edit.lastError && <p className="fm-row-error">{edit.lastError}</p>}
        <div className="fm-conflict-actions">
          <button
            type="button"
            className="btn ghost sm"
            disabled={disabled}
            onClick={onCopy}
          >
            复制本地内容
          </button>
          <button
            type="button"
            className="btn ghost sm"
            disabled={disabled}
            onClick={onDiscard}
          >
            {CONFLICT_DISCARD}
          </button>
        </div>
      </div>
    </li>
  );
}

/* ---------------- one shot (§4.2) ---------------- */

// 镜 1, 镜 2, … come from the index, exactly as on the storyboard row: the
// number is what makes the ordering mean something and a stored one goes stale
// the moment anything moves.
function FieldRow({
  shot,
  index,
  queued,
  disabled,
  noteOpen,
  onOpenNote,
  onCloseNote,
  onStatus,
  onNote,
  onOverwrite,
  onDiscard,
}: {
  shot: Shot;
  index: number;
  queued: QueuedEdit | undefined;
  disabled: boolean;
  noteOpen: boolean;
  onOpenNote: () => void;
  onCloseNote: () => void;
  onStatus: (status: ShotStatus) => void;
  onNote: (text: string, opportunistic: boolean) => Promise<boolean>;
  onOverwrite: () => void;
  onDiscard: () => void;
}) {
  // A queued edit wins over the server row on screen. What she marked out here
  // is what this row says, until it has actually gone up.
  const status = queued?.shot_status ?? shot.shot_status;
  const note =
    queued?.field_note !== undefined && queued.field_note !== null
      ? queued.field_note
      : (shot.field_note ?? '');
  const meta = SHOOT_FIELDS.filter((field) => shot[field.key]);
  const conflicted = queued?.state === 'conflict';

  return (
    <li className="fm-row">
      <div className="fm-row-head">
        <span className="sb-index">镜 {index + 1}</span>
        {queued !== undefined && (
          <span className={`fm-mark${conflicted ? ' warn' : ''}`}>
            {conflicted ? NOT_SYNCED_CONFLICT : NOT_SYNCED}
          </span>
        )}
      </div>

      <p className="fm-desc">{shot.description}</p>

      {meta.length > 0 && (
        <p className="fm-meta">
          {meta.map(({ key, label }, position) => (
            <Fragment key={key}>
              {position > 0 && <span className="sep"> · </span>}
              <span className="sb-key">{label}</span>
              {shot[key]}
            </Fragment>
          ))}
        </p>
      )}

      {/* Always visible, never behind a menu: one tap is one edit. */}
      <div className="fm-chips" role="group" aria-label={SHOT_FIELD_LABELS.shot_status}>
        {SHOT_STATUS_OPTIONS.map((option) => (
          <button
            key={option}
            type="button"
            className={`fm-chip${status === option ? ' on' : ''}`}
            aria-pressed={status === option}
            disabled={disabled}
            onClick={() => onStatus(option)}
          >
            <span
              className="status-dot"
              style={{ background: SHOT_STATUS_DOT[option] }}
              aria-hidden="true"
            />
            {SHOT_STATUS_LABELS[option]}
          </button>
        ))}
      </div>

      {/* No modal. She may be holding a camera in the other hand. */}
      {noteOpen ? (
        <FieldNote
          value={note}
          disabled={disabled}
          onPersist={onNote}
          onCollapse={onCloseNote}
        />
      ) : (
        <button
          type="button"
          className="fm-note-open"
          disabled={disabled}
          onClick={onOpenNote}
        >
          <span className="sb-key">{SHOT_FIELD_LABELS.field_note}</span>
          <span className={`fm-note-preview${note ? '' : ' empty'}`}>
            {note || NOTE_EMPTY}
          </span>
        </button>
      )}

      {queued?.state === 'failed' && queued.lastError && (
        <p className="fm-row-error">{queued.lastError}</p>
      )}

      {conflicted && queued !== undefined && (
        <div className="fm-conflict">
          {/* Two short lines, not a diff view — enough to decide with. */}
          <p className="fm-conflict-line">
            <span className="sb-key">{CONFLICT_SERVER_PREFIX}</span>
            {conflictSide(shot.shot_status, shot.field_note)}
          </p>
          <p className="fm-conflict-line">
            <span className="sb-key">{CONFLICT_LOCAL_PREFIX}</span>
            {conflictSide(queued.shot_status, queued.field_note)}
          </p>
          <div className="fm-conflict-actions">
            <button
              type="button"
              className="btn ghost sm"
              disabled={disabled}
              onClick={onOverwrite}
            >
              {CONFLICT_OVERWRITE}
            </button>
            <button
              type="button"
              className="btn ghost sm"
              disabled={disabled}
              onClick={onDiscard}
            >
              {CONFLICT_DISCARD}
            </button>
          </div>
        </div>
      )}
    </li>
  );
}

/* ---------------- 现场备注 ---------------- */

// A short debounce commits the draft to IndexedDB while the textarea still has
// focus. Blur/收起 may then upload that already-durable version, but local
// persistence never depends on either event firing.
function FieldNote({
  value,
  disabled,
  onPersist,
  onCollapse,
}: {
  value: string;
  disabled: boolean;
  onPersist: (text: string, opportunistic: boolean) => Promise<boolean>;
  onCollapse: () => void;
}) {
  const [draft, setDraft] = useState(value);
  const [saveState, setSaveState] = useState<
    'idle' | 'saving' | 'saved' | 'failed'
  >('idle');
  const draftRef = useRef(value);
  const lastPersisted = useRef(value);
  const lastCommitted = useRef<string | null>(value);
  const saveGeneration = useRef(0);
  const timerRef = useRef<number | null>(null);
  const inputRef = useRef<HTMLTextAreaElement>(null);
  const onPersistRef = useRef(onPersist);
  onPersistRef.current = onPersist;

  useEffect(() => {
    inputRef.current?.focus();
    return () => {
      if (timerRef.current !== null) {
        window.clearTimeout(timerRef.current);
        timerRef.current = null;
        // A normal route change can unmount the editor inside the debounce
        // window. Flush only the pending local commitment; opportunistic=false
        // guarantees cleanup never starts a PATCH. An in-flight persist has
        // already cleared the timer, so it is not duplicated here.
        void onPersistRef.current(draftRef.current, false);
      }
    };
  }, []);

  async function persist(text: string, opportunistic: boolean) {
    const generation = saveGeneration.current + 1;
    saveGeneration.current = generation;
    setSaveState('saving');
    const stored = await onPersist(text, opportunistic);
    if (stored) lastPersisted.current = text;
    if (saveGeneration.current === generation) {
      setSaveState(stored ? 'saved' : 'failed');
    }
  }

  function scheduleLocalSave(text: string) {
    setDraft(text);
    draftRef.current = text;
    lastCommitted.current = null;
    if (timerRef.current !== null) window.clearTimeout(timerRef.current);
    if (text === lastPersisted.current) {
      timerRef.current = null;
      setSaveState('saved');
      return;
    }
    setSaveState('saving');
    timerRef.current = window.setTimeout(() => {
      timerRef.current = null;
      void persist(text, false);
    }, 300);
  }

  function commit() {
    if (timerRef.current !== null) {
      window.clearTimeout(timerRef.current);
      timerRef.current = null;
    }
    const text = draftRef.current;
    if (lastCommitted.current === text) return;
    lastCommitted.current = text;
    void persist(text, true);
  }

  return (
    <div className="fm-note-edit">
      <textarea
        ref={inputRef}
        className="input textarea fm-note-input"
        rows={3}
        value={draft}
        disabled={disabled}
        onChange={(event) => scheduleLocalSave(event.target.value)}
        onBlur={commit}
      />
      {saveState !== 'idle' && (
        <span
          className={saveState === 'failed' ? 'fm-row-error' : 'field-hint'}
          aria-live="polite"
        >
          {saveState === 'saving'
            ? '正在存到本机…'
            : saveState === 'saved'
              ? '已存到本机'
              : '本机暂存失败；请保持页面打开并恢复可用存储。'}
        </span>
      )}
      <button
        type="button"
        className="btn ghost sm"
        disabled={disabled}
        onClick={() => {
          commit();
          onCollapse();
        }}
      >
        {NOTE_COLLAPSE}
      </button>
    </div>
  );
}

export default FieldModePage;
