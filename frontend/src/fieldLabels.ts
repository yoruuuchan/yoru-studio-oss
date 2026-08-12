// Locked Chinese strings for 现场模式 (PRD 7.2 / unit 6.5). The five status
// words and their dot tones are NOT here — they live in storyboardLabels.ts and
// field mode borrows them, because a status that reads 完成 on the storyboard
// and something else on the shoot floor is two vocabularies for one column.
//
// Everything below is what field mode adds: the words for 「这条改动还在这台
// 手机上」. They are deliberately flat and unexcited — she reads them outdoors,
// one-handed, while someone waits for her to call the next setup.

import type { ShotStatus } from './storyboardApi';
import { SHOT_FIELD_LABELS, SHOT_STATUS_LABELS } from './storyboardLabels';

export const FIELD_MODE_LABEL = '现场模式';

// Row markers. 未同步 is the honest word for a queued edit: it has been kept,
// it has not reached the server. PRD 7.2 forbids ever dressing this up.
export const NOT_SYNCED = '未同步';
export const NOT_SYNCED_CONFLICT = '未同步 · 别处已改';

// Status strip (§4.3). Only one of these ever shows at a time.
export const OFFLINE_IDLE = '离线。改动会先存在这台手机上。';
export const SYNC_ACTION = '同步';

export function offlineQueued(count: number): string {
  return `离线，${count} 条待同步`;
}

export function onlineQueued(count: number): string {
  return `${count} 条待同步`;
}

export function syncProgress(done: number, total: number): string {
  return `正在同步 ${done}/${total}`;
}

// One line after an explicit sync. 成功 always prints, even at 0 — she asked
// for the run, so the run answers, and a silent 0 would read as "nothing
// happened" when what happened is that nothing got through.
export function syncSummary(
  ok: number,
  conflict: number,
  failed: number,
  aborted: boolean,
): string {
  const parts = [`成功 ${ok} 条`];
  if (conflict > 0) parts.push(`冲突 ${conflict} 条`);
  if (failed > 0) parts.push(`失败 ${failed} 条`);
  const head = aborted ? '网络断开，同步中止：' : '同步完成：';
  return head + parts.join('，');
}

// 现场备注 control, collapsed and expanded.
export const NOTE_EMPTY = '记一笔';
export const NOTE_COLLAPSE = '收起';

// Conflict resolution (§7.1). Two ways out, both named from her side of the
// decision — 「覆盖」 is a thing she chooses after being told, which is the
// difference between this and the silent overwrite PRD 7.2 forbids.
export const CONFLICT_OVERWRITE = '用我写的覆盖';
export const CONFLICT_DISCARD = '放弃我的改动';
export const CONFLICT_SERVER_PREFIX = '服务端现在是：';
export const CONFLICT_LOCAL_PREFIX = '我写的是：';

const NOTE_CLEARED = '现场备注已清空';

// One side of a conflict, in one short line. An absent field is skipped, so
// hers prints only what she actually changed and the server's prints only what
// it actually holds — the two lines are comparable without a diff view.
export function conflictSide(
  status: ShotStatus | undefined,
  note: string | null | undefined,
): string {
  const parts: string[] = [];
  if (status !== undefined) parts.push(SHOT_STATUS_LABELS[status]);
  if (note !== undefined && note !== null) {
    const text = note.trim();
    parts.push(
      text === '' ? NOTE_CLEARED : `${SHOT_FIELD_LABELS.field_note}：${text}`,
    );
  }
  return parts.length > 0 ? parts.join(' · ') : '—';
}

// The row that was in flight when the signal went. Not an error the server
// sent — the reason the run stopped.
export const SYNC_INTERRUPTED = '网络中断';

// Load failures that are specific to this page.
export const NO_SNAPSHOT =
  '这台手机上还没有这份分镜的离线副本，需要联网先打开一次。';

// §3's degradation: the browser refused IndexedDB (WeChat's sandbox does this).
// Field mode still runs, it just cannot promise anything about the next launch.
export const STORAGE_UNAVAILABLE =
  '这台手机不让本地暂存，改动只能直接上传，离线时无法保留。';

export const BACK_TO_SUB = '返回子项目';
