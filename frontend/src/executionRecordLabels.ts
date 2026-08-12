// Locked Chinese label maps for the execution-record unit (PRD 8.3), plus the
// field key lists the detail/edit form shares. record_type is free TEXT at the
// DB level: the six suggestions below are a shortcut, never an enum, so any
// string she types must render as-is (same spirit as contentColumnLabel in
// labels.ts).

import type { ExecutionResult } from './executionRecordsApi';

// The 「记一次执行」 chips, in PRD order. Tapping one fills the input.
export const RECORD_TYPE_SUGGESTIONS = [
  '主拍',
  '补拍',
  '录屏',
  '测试',
  '写作',
  '排版',
];

// Identity: record_type is free text, so whatever she typed is the label.
export function recordTypeLabel(value: string): string {
  return value;
}

export const RESULT_LABELS: Record<ExecutionResult, string> = {
  completed: '完成',
  partial: '部分完成',
  failed: '失败',
  cancelled: '取消',
};

export const RESULT_OPTIONS: ExecutionResult[] = [
  'completed',
  'partial',
  'failed',
  'cancelled',
];

// The clearing choice in the result option list — result is nullable, so it
// must be reachable back to "no answer yet", not just forward.
export const RESULT_EMPTY_LABEL = '未填写';

// Badge tone for the result — the semantic 100/700 pairs the platform-version
// unit already defines; .badge.pv-error is the one this unit adds.
export function resultBadgeClass(result: ExecutionResult): string {
  if (result === 'completed') return 'badge pv-success';
  if (result === 'partial') return 'badge pv-warning';
  if (result === 'failed') return 'badge pv-error';
  return 'badge pv-muted';
}

/* ---------------- field definitions ---------------- */

// Every nullable free-text column. record_type (required), actual_at (an
// instant) and result (an enum) each have their own control and are not here.
export type RecordTextField =
  | 'title'
  | 'planned_note'
  | 'actual_note'
  | 'location'
  | 'weather'
  | 'network'
  | 'equipment'
  | 'tools'
  | 'people'
  | 'props'
  | 'preparation'
  | 'problems_next';

export const RECORD_TEXT_FIELDS: RecordTextField[] = [
  'title',
  'planned_note',
  'actual_note',
  'location',
  'weather',
  'network',
  'equipment',
  'tools',
  'people',
  'props',
  'preparation',
  'problems_next',
];

// PRD 8.3's 资源与环境 block — eight optional fields she fills only when they
// mattered. They sit in the scroll; the system has no collapse widget.
export const RECORD_RESOURCE_FIELDS: RecordTextField[] = [
  'location',
  'weather',
  'network',
  'equipment',
  'tools',
  'people',
  'props',
  'preparation',
];

// Read view lists every filled text field except 标题, which is the heading.
export const RECORD_READ_ORDER: RecordTextField[] = RECORD_TEXT_FIELDS.filter(
  (key) => key !== 'title',
);

export type RecordField = RecordTextField | 'record_type' | 'actual_at' | 'result';

export const RECORD_FIELD_LABELS: Record<RecordField, string> = {
  record_type: '类型',
  title: '标题',
  planned_note: '计划备注',
  actual_at: '实际时间',
  actual_note: '实际记录',
  location: '地点',
  weather: '天气',
  network: '网络',
  equipment: '设备',
  tools: '工具',
  people: '人员',
  props: '道具',
  preparation: '准备项',
  problems_next: '问题与下一步',
  result: '结果',
};
