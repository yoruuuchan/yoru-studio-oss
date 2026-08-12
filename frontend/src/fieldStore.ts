// Local storage for 现场模式 (PRD 7.2 / unit 6.5): the preloaded shot snapshot
// she keeps reading after the signal drops, and the queue of edits waiting to
// go up. IndexedDB via `idb`, one database, opened lazily.
//
// Scope, from 评估 Q11: this is a reliable local draft plus a pending-sync
// queue, NOT an offline app. Nothing here caches images, HTML, or any other
// page's data — every other screen still requires connectivity and says so
// plainly when it lacks it.
//
// Degradation follows theme.ts:17-33. Sandboxed browsers can refuse storage
// outright — WeChat's in-app browser is the one that will actually do it — so
// every call here answers with a usable default instead of throwing, and the
// page asks isStorageAvailable() so it can say out loud that it cannot promise
// anything about the next launch. A refused database means field mode works
// online only; it never means a white screen.

import { openDB } from 'idb';
import type { DBSchema, IDBPDatabase } from 'idb';
import type { Shot, ShotStatus } from './storyboardApi';

const DB_NAME = 'studio-field';
const DB_VERSION = 1;

// One preloaded storyboard, keyed by sub-project. Whole rows, exactly as the
// list endpoint returned them — the page renders the same shape online and off.
export interface ShotSnapshot {
  subId: number;
  items: Shot[];
  loadedAt: string;
}

// One pending edit, keyed by shot. PRD 7.2 names exactly two things field mode
// writes, so exactly two fields are optional here.
export interface QueuedEdit {
  shotId: number;
  subId: number;
  // Identifies this exact local version. A server response is allowed to
  // acknowledge only the mutation it sent; a later tap for the same shot must
  // survive even if the earlier request finishes afterwards.
  mutationId: string;
  shot_status?: ShotStatus;
  field_note?: string | null;
  // Kept with the draft so a shot deleted on another device can still be
  // identified after the current server list no longer contains it.
  shotDescription?: string;
  // The revision this unresolved local chain started from. Offline edits keep
  // that preload revision so a change on another device becomes the 409 we
  // want. When an older mutation from this same chain succeeds, only then is a
  // newer queued mutation rebased to the revision the server just returned.
  baseRevision: number;
  editedAt: string;
  state: 'pending' | 'conflict' | 'failed' | 'orphaned';
  lastError?: string;
}

export type QueueReadResult =
  | { ok: true; rows: QueuedEdit[] }
  | { ok: false; rows: [] };

interface FieldDB extends DBSchema {
  shots: {
    key: number;
    value: ShotSnapshot;
  };
  queue: {
    key: number;
    value: QueuedEdit;
    indexes: { 'by-sub': number };
  };
}

let dbPromise: Promise<IDBPDatabase<FieldDB> | null> | null = null;
let mutationSequence = 0;

export function createMutationId(): string {
  mutationSequence += 1;
  const uuid = globalThis.crypto?.randomUUID?.();
  return (
    uuid ??
    `${Date.now().toString(36)}-${mutationSequence.toString(36)}-${Math.random().toString(36).slice(2)}`
  );
}

// Never rejects. openDB can fail two ways in a hostile sandbox — a synchronous
// throw when indexedDB is missing or blocked outright, and a rejected open
// request when it exists but is denied — so both are caught into null.
function getDb(): Promise<IDBPDatabase<FieldDB> | null> {
  if (dbPromise === null) {
    try {
      dbPromise = openDB<FieldDB>(DB_NAME, DB_VERSION, {
        upgrade(db) {
          db.createObjectStore('shots', { keyPath: 'subId' });
          const queue = db.createObjectStore('queue', { keyPath: 'shotId' });
          // The queue is keyed by shot because there is one row per shot, but
          // every read is 「this sub's pending edits」.
          queue.createIndex('by-sub', 'subId');
        },
      }).catch(() => null);
    } catch {
      dbPromise = Promise.resolve(null);
    }
  }
  return dbPromise;
}

export async function isStorageAvailable(): Promise<boolean> {
  return (await getDb()) !== null;
}

/* ---------------- snapshot ---------------- */

export async function writeSnapshot(subId: number, items: Shot[]): Promise<void> {
  const db = await getDb();
  if (db === null) return;
  try {
    await db.put('shots', { subId, items, loadedAt: new Date().toISOString() });
  } catch {
    // A full or evicted store loses the offline copy, nothing she typed.
  }
}

export async function readSnapshot(subId: number): Promise<ShotSnapshot | null> {
  const db = await getDb();
  if (db === null) return null;
  try {
    return (await db.get('shots', subId)) ?? null;
  } catch {
    return null;
  }
}

/* ---------------- queue ---------------- */

export async function readQueue(subId: number): Promise<QueueReadResult> {
  const db = await getDb();
  if (db === null) return { ok: false, rows: [] };
  try {
    const rows = await db.getAllFromIndex('queue', 'by-sub', subId);
    const normalized: QueuedEdit[] = [];
    for (const row of rows) {
      // v1 records created before mutation IDs shipped are still valid local
      // drafts. Give them an identity on first read instead of discarding or
      // requiring an IndexedDB schema migration.
      if (typeof row.mutationId === 'string' && row.mutationId !== '') {
        normalized.push(row);
      } else {
        const upgraded = { ...row, mutationId: createMutationId() };
        await db.put('queue', upgraded);
        normalized.push(upgraded);
      }
    }
    return { ok: true, rows: normalized };
  } catch {
    // An unreadable queue is not an empty queue. The distinction prevents the
    // page from overwriting a draft that may still be present on disk.
    return { ok: false, rows: [] };
  }
}

// Answers whether the edit actually reached disk. The caller must not report
// an edit as safely kept on a false — that is the 「不得伪装成功」 line, and it
// applies to the local write just as much as to the upload.
export async function putQueued(edit: QueuedEdit): Promise<boolean> {
  const db = await getDb();
  if (db === null) return false;
  try {
    await db.put('queue', edit);
    return true;
  } catch {
    return false;
  }
}

// Updates metadata on one exact local version. If another tap already replaced
// it, that newer version wins and this stale completion becomes a no-op.
export async function putQueuedIfCurrent(
  expectedMutationId: string,
  edit: QueuedEdit,
): Promise<boolean> {
  const db = await getDb();
  if (db === null) return false;
  try {
    const tx = db.transaction('queue', 'readwrite');
    const current = await tx.store.get(edit.shotId);
    let updated = false;
    if (current?.mutationId === expectedMutationId) {
      await tx.store.put(edit);
      updated = true;
    }
    await tx.done;
    return updated;
  } catch {
    return false;
  }
}

// A successful PATCH acknowledges only the mutation it actually sent. When a
// newer local version exists, keep it and advance its compare-and-set base to
// the revision returned by the successful request.
export async function acknowledgeQueued(
  sent: QueuedEdit,
  serverRevision: number,
): Promise<boolean> {
  const db = await getDb();
  if (db === null) return false;
  try {
    const tx = db.transaction('queue', 'readwrite');
    const current = await tx.store.get(sent.shotId);
    if (current?.mutationId === sent.mutationId) {
      await tx.store.delete(sent.shotId);
    } else if (current !== undefined) {
      await tx.store.put({
        ...current,
        baseRevision: serverRevision,
        state: 'pending',
        lastError: undefined,
      });
    }
    await tx.done;
    return true;
  } catch {
    return false;
  }
}

// Only ever called after the server has accepted the edit, or after she has
// explicitly chosen 放弃我的改动. There is no other path that drops a row.
export async function dropQueued(shotId: number): Promise<boolean> {
  const db = await getDb();
  if (db === null) return false;
  try {
    await db.delete('queue', shotId);
    return true;
  } catch {
    // The row survives to the next launch and syncs then — the safe direction.
    return false;
  }
}
