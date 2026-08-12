// Locked Chinese label maps (from the projects PRD) — do not invent new
// wording here. Also carries the status-dot color tokens and the field
// definitions the create/edit forms share.

import type {
  Category,
  EndReason,
  MotherLifecycle,
  MotherTextField,
  PublishIntent,
  ReviewStatus,
  SubLifecycle,
  SubType,
} from './projectsApi';

export const MOTHER_LIFECYCLE_LABELS: Record<MotherLifecycle, string> = {
  unsorted: '待整理',
  active: '推进中',
  paused: '暂停',
  ended: '已结束',
  archived: '已归档',
};

export const END_REASON_LABELS: Record<EndReason, string> = {
  completed: '正常完成',
  abandoned: '放弃',
  discontinued: '不再继续',
  other: '其他',
};

export const SUB_LIFECYCLE_LABELS: Record<SubLifecycle, string> = {
  candidate: '候选',
  active: '活跃',
  completed: '已完成',
  paused: '暂停',
  abandoned: '放弃',
  archived: '已归档',
};

export const PUBLISH_INTENT_LABELS: Record<PublishIntent, string> = {
  undecided: '未决定',
  planned: '计划发布',
  not_planned: '不计划发布',
};

export const REVIEW_STATUS_LABELS: Record<ReviewStatus, string> = {
  none: '未安排',
  pending: '待复盘',
  done: '已复盘',
  skipped: '已跳过',
};

export const CATEGORY_LABELS: Record<Category, string> = {
  personal: '纯个人作品',
  creation_spread: '创作兼传播',
  business: '商业或增长',
  unclassified: '待分类',
};

export const SUB_TYPE_LABELS: Record<SubType, string> = {
  video: '视频',
  xhs_post: '小红书图文',
  article: '公众号文章',
  asset_delivery: '资产交付',
  other: '其他',
};

export const CONTENT_COLUMN_LABELS: Record<string, string> = {
  ai_hotspot: 'AI 热点与新工具',
  ai_coding: 'AI·Vibe Coding 实战',
  solo_works: '一个人和 AI 做作品',
  special: '特别项目·暂不归栏',
};

// content_column is free text at the DB level; show the locked label when it
// matches a known column, otherwise the raw value.
export function contentColumnLabel(value: string | null): string {
  if (!value) return '';
  return CONTENT_COLUMN_LABELS[value] ?? value;
}

/* ---------------- option lists for forms ---------------- */

// The three official categories offered when creating/converting (the
// transitional "unclassified" is never hand-picked at creation time).
export const OFFICIAL_CATEGORIES: Category[] = [
  'personal',
  'creation_spread',
  'business',
];

export const ALL_CATEGORIES: Category[] = [
  'personal',
  'creation_spread',
  'business',
  'unclassified',
];

export const SUB_TYPE_OPTIONS: SubType[] = [
  'video',
  'xhs_post',
  'article',
  'asset_delivery',
  'other',
];

export const CONTENT_COLUMN_OPTIONS = [
  'ai_hotspot',
  'ai_coding',
  'solo_works',
  'special',
] as const;

export const END_REASON_OPTIONS: EndReason[] = [
  'completed',
  'abandoned',
  'discontinued',
  'other',
];

export const PUBLISH_INTENT_OPTIONS: PublishIntent[] = [
  'undecided',
  'planned',
  'not_planned',
];

export const REVIEW_STATUS_OPTIONS: ReviewStatus[] = [
  'none',
  'pending',
  'done',
  'skipped',
];

/* ---------------- status-dot colors ---------------- */

// Semantic tokens only (both themes resolve them): pre-active decisions are
// warning, running is success, on-ice is frost, a settled arc is primary,
// archived is quiet ink; abandoned is the one true error hue.
export const MOTHER_DOT_VARS: Record<MotherLifecycle, string> = {
  unsorted: 'var(--warning-500)',
  active: 'var(--success-500)',
  paused: 'var(--frost-500)',
  ended: 'var(--primary-500)',
  archived: 'var(--ink-4)',
};

export const SUB_DOT_VARS: Record<SubLifecycle, string> = {
  candidate: 'var(--warning-500)',
  active: 'var(--success-500)',
  completed: 'var(--primary-500)',
  paused: 'var(--frost-500)',
  abandoned: 'var(--error-500)',
  archived: 'var(--ink-4)',
};

/* ---------------- form field definitions ---------------- */

export type FieldKind = 'input' | 'textarea' | 'column';

export interface MotherFieldDef {
  key: MotherTextField;
  label: string;
  kind: FieldKind;
}

// Order matters: [0..5] is the 基本 group, [6..11] is the 共享事实 group,
// next_step is rendered on its own (prominently) everywhere.
export const MOTHER_FIELD_DEFS: MotherFieldDef[] = [
  { key: 'topic', label: '主题', kind: 'input' },
  { key: 'creative_intent', label: '创作意图', kind: 'textarea' },
  { key: 'core_view', label: '核心画面/观点', kind: 'textarea' },
  { key: 'target_audience', label: '目标受众', kind: 'input' },
  { key: 'narrative_direction', label: '叙事方向', kind: 'textarea' },
  { key: 'default_column', label: '默认栏目', kind: 'column' },
  { key: 'source_info', label: '来源信息', kind: 'textarea' },
  { key: 'test_environment', label: '测试环境', kind: 'textarea' },
  { key: 'conclusions', label: '结论', kind: 'textarea' },
  { key: 'risks', label: '风险', kind: 'textarea' },
  { key: 'uncertainties', label: '不确定性', kind: 'textarea' },
  { key: 'version_region', label: '版本与地区', kind: 'input' },
  { key: 'next_step', label: '下一步', kind: 'input' },
];

export const MOTHER_BASIC_DEFS = MOTHER_FIELD_DEFS.slice(0, 6);
export const MOTHER_FACT_DEFS = MOTHER_FIELD_DEFS.slice(6, 12);

// The subset offered in the "更多信息" fold of the create dialog (PRD 2.2's
// progressive disclosure: shared-fact fields wait until the edit form).
export const MOTHER_CREATE_DEFS: MotherFieldDef[] = [
  ...MOTHER_BASIC_DEFS,
  MOTHER_FIELD_DEFS[12],
];

export type SubTextField =
  | 'goal'
  | 'completion_criteria'
  | 'target_reader'
  | 'content_structure'
  | 'next_step';

export interface SubFieldDef {
  key: SubTextField;
  label: string;
  kind: 'input' | 'textarea';
}

export const SUB_FIELD_DEFS: SubFieldDef[] = [
  { key: 'goal', label: '目标', kind: 'textarea' },
  { key: 'completion_criteria', label: '完成标准', kind: 'textarea' },
  { key: 'target_reader', label: '目标读者', kind: 'input' },
  { key: 'content_structure', label: '内容结构', kind: 'textarea' },
  { key: 'next_step', label: '下一步', kind: 'input' },
];
