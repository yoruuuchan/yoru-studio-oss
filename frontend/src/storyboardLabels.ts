// Locked Chinese label maps for the storyboard unit (PRD 7.2), plus the field
// definitions the row and the editor dialog share. The five status words are
// the PRD's own (「快速标记未拍、完成、需补拍、失败和取消」) — they are not
// rewordable.

import type { ShotStatus } from './storyboardApi';

export const SHOT_STATUS_LABELS: Record<ShotStatus, string> = {
  pending: '未拍',
  done: '完成',
  retake: '需补拍',
  failed: '失败',
  cancelled: '取消',
};

// PRD order. There is no clearing choice: shot_status is NOT NULL and every
// shot starts at 未拍.
export const SHOT_STATUS_OPTIONS: ShotStatus[] = [
  'pending',
  'done',
  'retake',
  'failed',
  'cancelled',
];

// Row dot tones — semantic tokens only, each borrowed from a precedent the app
// already sets (scheduleLabels.ts:81-86, labels.ts SUB_DOT_VARS).
// 未拍 is deliberately NOT a warning colour: a fresh storyboard is entirely
// 未拍, and amber would put twenty alarm dots on screen before she has done
// anything wrong. It is the normal starting state, so it takes frost — the
// app's neutral-informational tone — which also keeps it off ember's shoulder
// on the colour wheel. 需补拍 is the one status that should catch her eye, so
// it gets ember alone, the tone hard deadlines escalate to. 取消 is out of play
// and fades to ink-4, exactly like 归档: dimmed, but still distinguishable from
// 未拍's muted-but-present frost.
export const SHOT_STATUS_DOT: Record<ShotStatus, string> = {
  pending: 'var(--frost-500)',
  done: 'var(--success-500)',
  retake: 'var(--ember-500)',
  failed: 'var(--error-500)',
  cancelled: 'var(--ink-4)',
};

/* ---------------- views ---------------- */

// The block draws its shots one of two ways. 清单 is the default, and the
// choice is deliberately not remembered across visits: the PRD asks for no
// persisted preference and one invented here would be a setting nobody
// specified.
export type ShotView = 'list' | 'cards';

export const SHOT_VIEW_LABELS: Record<ShotView, string> = {
  list: '清单',
  cards: '故事板',
};

export const SHOT_VIEW_OPTIONS: ShotView[] = ['list', 'cards'];

/* ---------------- field definitions ---------------- */

// The seven short optional fields. description (required, a textarea),
// field_note (a textarea) and shot_status (an enum) each have their own
// control and are not here.
export type ShotShortField =
  | 'shot_size'
  | 'camera_position'
  | 'movement'
  | 'equipment'
  | 'location'
  | 'props'
  | 'sound';

export type ShotField =
  | ShotShortField
  | 'description'
  | 'field_note'
  | 'shot_status';

export const SHOT_FIELD_LABELS: Record<ShotField, string> = {
  description: '画面描述',
  shot_size: '景别',
  camera_position: '机位',
  movement: '运动',
  equipment: '设备',
  location: '地点',
  props: '道具',
  sound: '声音',
  field_note: '现场备注',
  shot_status: '状态',
};

// 拍法 is how the shot is taken, 现场 is what the day needs. The editor renders
// one compact grid per group; the row shows the filled 拍法 fields only.
export type ShotFieldGroup = 'shoot' | 'scene';

export const SHOT_GROUP_LABELS: Record<ShotFieldGroup, string> = {
  shoot: '拍法',
  scene: '现场',
};

export const SHOT_FIELDS: ReadonlyArray<{
  key: ShotShortField;
  label: string;
  group: ShotFieldGroup;
}> = [
  { key: 'shot_size', label: SHOT_FIELD_LABELS.shot_size, group: 'shoot' },
  {
    key: 'camera_position',
    label: SHOT_FIELD_LABELS.camera_position,
    group: 'shoot',
  },
  { key: 'movement', label: SHOT_FIELD_LABELS.movement, group: 'shoot' },
  { key: 'equipment', label: SHOT_FIELD_LABELS.equipment, group: 'scene' },
  { key: 'location', label: SHOT_FIELD_LABELS.location, group: 'scene' },
  { key: 'props', label: SHOT_FIELD_LABELS.props, group: 'scene' },
  { key: 'sound', label: SHOT_FIELD_LABELS.sound, group: 'scene' },
];
