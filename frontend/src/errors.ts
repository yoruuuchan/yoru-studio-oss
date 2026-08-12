// Shared human-friendly error text for the calm single-line error slots.
// Moved out of OverviewPage once the project pages needed the same voice.

import { ApiError } from './api';

export function describeError(err: unknown, fallback: string): string {
  if (err instanceof ApiError) {
    if (err.status === 0) return '网络或服务异常';
    if (err.status === 401) return '会话已过期，请重新登录';
    if (err.status === 400) return err.detail || '请求不合法';
    if (err.status === 429) return '请求太频繁，稍后再试';
    const suffix = err.detail ? ` · ${err.detail}` : '';
    return `${fallback}（${err.status}）${suffix}`;
  }
  if (err instanceof Error) return `${fallback} · ${err.message}`;
  return fallback;
}

// Optimistic-concurrency conflicts (revision mismatch, collection-order CAS,
// or an inbox item converted elsewhere). Editors keep their local form mounted;
// direct actions can refetch and show the same calm notice.
export function isConflict(err: unknown): boolean {
  return err instanceof ApiError && err.status === 409;
}

// A 409 is not automatically an optimistic-lock conflict. Schedule edits,
// for example, use plain 409 responses when an event became overdue. Only the
// structured domain contract below promises a newer revision that an editor
// can adopt and retry against.
export function isRevisionConflict(err: unknown): boolean {
  if (!(err instanceof ApiError) || err.status !== 409) return false;
  if (!err.responseDetail || typeof err.responseDetail !== 'object') return false;
  return (
    (err.responseDetail as Record<string, unknown>).code ===
    'revision_conflict'
  );
}

export function conflictCurrent<T>(err: unknown): T | null {
  if (!(err instanceof ApiError) || err.status !== 409) return null;
  if (!err.responseDetail || typeof err.responseDetail !== 'object') return null;
  const detail = err.responseDetail as Record<string, unknown>;
  return (detail.current as T | undefined) ?? null;
}

export function rebaseOrderedIds(desired: number[], server: number[]): number[] {
  const serverIds = new Set(server);
  const desiredIds = new Set(desired);
  return [
    ...desired.filter((id) => serverIds.has(id)),
    ...server.filter((id) => !desiredIds.has(id)),
  ];
}

export const CONFLICT_NOTICE = '内容在别处已更新，请确认服务器版本后重试。';

// The one signal that separates 「没网」 from 「服务器说不行」. api.ts throws a
// synthetic ApiError(0, …) for every fetch rejection, and that is the only
// trustworthy offline test we have: navigator.onLine reports the network
// interface, not reachability, so a phone on wifi with no upstream still says
// it is online. 现场模式 (PRD 7.2) is the only caller — every other page treats
// a dropped connection as a plain error, per 评估 Q11.
export function isNetworkFailure(err: unknown): boolean {
  return err instanceof ApiError && err.status === 0;
}
