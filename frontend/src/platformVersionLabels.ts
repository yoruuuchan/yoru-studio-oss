// Locked Chinese label maps for the platform-version unit (PRD 7.4 / 4.2).
// platform is free text at the DB level; the six common slugs get locked
// labels and unknown legacy values render as-is (same spirit as
// contentColumnLabel in labels.ts).

import type { PublishIntent } from './projectsApi';
import type { PublishProgress, PvStatus } from './platformVersionsApi';

export const PLATFORM_LABELS: Record<string, string> = {
  douyin: '抖音',
  shipinhao: '视频号',
  bilibili: 'B站',
  xiaohongshu: '小红书',
  gongzhonghao: '公众号',
  other: '其他',
};

export const PLATFORM_OPTIONS = [
  'douyin',
  'shipinhao',
  'bilibili',
  'xiaohongshu',
  'gongzhonghao',
  'other',
] as const;

export function platformLabel(value: string): string {
  return PLATFORM_LABELS[value] ?? value;
}

export const PV_STATUS_LABELS: Record<PvStatus, string> = {
  draft: '草稿',
  scheduled: '已排期',
  published: '已发布',
  cancelled: '已取消',
};

export const PUBLISH_PROGRESS_LABELS: Record<PublishProgress, string> = {
  none: '尚未建立平台版本',
  unpublished: '未发布',
  scheduled: '已排期',
  partial_published: '部分已发布',
  all_published: '全部已发布',
};

// PRD 4.2 merged publish badge: intent and progress collapse into a single
// label so she never faces three separate fields. Progress is only served on
// the sub detail (the mother's subs list stays lightweight by design) — with
// no progress a planned sub reads 计划发布 and the detail page shows the rest.
export function mergedPublishLabel(
  intent: PublishIntent,
  progress?: PublishProgress,
): string {
  if (intent === 'not_planned') return '不发布';
  if (intent === 'undecided') return '发布未决定';
  return progress ? PUBLISH_PROGRESS_LABELS[progress] : '计划发布';
}

// Badge tone for the merged label — semantic pairs defined in app.css.
export function mergedPublishBadgeClass(
  intent: PublishIntent,
  progress?: PublishProgress,
): string {
  if (intent !== 'planned') return 'badge';
  if (progress === 'all_published') return 'badge pv-success';
  if (progress === 'partial_published') return 'badge pv-warning';
  if (progress === 'scheduled') return 'badge pv-frost';
  if (progress === undefined) return 'badge planned';
  return 'badge';
}

export function pvStatusBadgeClass(status: PvStatus): string {
  if (status === 'published') return 'badge pv-success';
  if (status === 'scheduled') return 'badge pv-frost';
  if (status === 'cancelled') return 'badge pv-muted';
  return 'badge';
}
