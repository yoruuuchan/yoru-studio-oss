// Lightweight Chinese relative-time formatter. Avoiding a library keeps
// the bundle tiny and matches the console voice: short, quiet, definite.
//
// Rules:
//   < 45s              → "刚刚"
//   < 60m              → "N 分钟前"
//   < 24h              → "N 小时前"
//   < 30d              → "N 天前"
//   else               → "yyyy-mm-dd"

export function timeAgo(iso: string, now: Date = new Date()): string {
  const then = new Date(iso);
  if (Number.isNaN(then.getTime())) return '';
  const diffMs = now.getTime() - then.getTime();
  if (diffMs < 45_000) return '刚刚';
  const diffMin = Math.round(diffMs / 60_000);
  if (diffMin < 60) return `${diffMin} 分钟前`;
  const diffHour = Math.round(diffMs / 3_600_000);
  if (diffHour < 24) return `${diffHour} 小时前`;
  const diffDay = Math.round(diffMs / 86_400_000);
  if (diffDay < 30) return `${diffDay} 天前`;
  const y = then.getFullYear();
  const m = String(then.getMonth() + 1).padStart(2, '0');
  const d = String(then.getDate()).padStart(2, '0');
  return `${y}-${m}-${d}`;
}

// "N 天后自动删除" from a UTC purge_after ISO. Ceils to a whole day
// so the row always reads "N 天后…" until the actual purge tick.
// < 1 day remaining → "不到 1 天后自动删除".
export function purgeIn(iso: string | null, now: Date = new Date()): string {
  if (!iso) return '';
  const then = new Date(iso);
  if (Number.isNaN(then.getTime())) return '';
  const remainMs = then.getTime() - now.getTime();
  if (remainMs <= 0) return '即将自动删除';
  const days = Math.ceil(remainMs / 86_400_000);
  if (days <= 0) return '即将自动删除';
  if (days === 1 && remainMs < 86_400_000) return '不到 1 天后自动删除';
  return `${days} 天后自动删除`;
}
