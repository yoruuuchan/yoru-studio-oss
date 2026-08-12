// Locked Chinese label maps for the review unit (PRD 8.4), plus the two field
// lists the read view and the edit dialog share. 复盘状态 is not here: its
// labels already live in labels.ts (REVIEW_STATUS_LABELS / _OPTIONS) because
// the column belongs to sub_projects, not to this table.

import type { ReviewFullField, ReviewKind, ReviewLightField } from './reviewApi';

export const REVIEW_KIND_LABELS: Record<ReviewKind, string> = {
  light: '轻复盘',
  full: '完整复盘',
};

export const REVIEW_KIND_OPTIONS: ReviewKind[] = ['light', 'full'];

// PRD 8.4 轻复盘, in the order she answers them. Rendering order for both the
// read view and the dialog comes from these two arrays only.
export const LIGHT_FIELDS: ReadonlyArray<{
  key: ReviewLightField;
  label: string;
}> = [
  { key: 'satisfaction', label: '主观满意度' },
  { key: 'intent_realized', label: '是否实现创作意图' },
  { key: 'biggest_problem', label: '最大问题' },
  { key: 'next_adjustment', label: '下次调整' },
  { key: 'reusable_assets_note', label: '可复用资产' },
];

// PRD 8.4 完整复盘 — the six extras, shown on top of the light five.
export const FULL_FIELDS: ReadonlyArray<{
  key: ReviewFullField;
  label: string;
}> = [
  { key: 'production_time_note', label: '制作时间' },
  { key: 'publish_data_note', label: '发布数据' },
  { key: 'platform_diff_note', label: '各平台差异' },
  { key: 'packaging_note', label: '标题、封面、开场表现' },
  { key: 'workflow_issues', label: '工作流问题' },
  { key: 'derived_content_note', label: '后续派生内容' },
];
