// dnd-kit accessibility strings, in Chinese. The library's own defaults are
// English and speak to a screen-reader user in phrases like "Draggable item
// 3 was dropped over droppable area 5" — inside a Chinese UI that is jarring
// and also unhelpful (raw ids are not names). This file replaces both the
// standing instructions and the per-event announcements.
//
// A sortable's over.data.current always carries { sortable: { index, items } }
// — index is 0-based, items is the current ordered list — so we can announce
// concrete positions ("移到第 3 位，共 9 位") instead of ids. Non-sortable
// consumers still get sensible fallback text.

import type { Announcements, ScreenReaderInstructions } from '@dnd-kit/core';

export const SCREEN_READER_INSTRUCTIONS: ScreenReaderInstructions = {
  draggable:
    '按空格键拿起项目，用方向键移动，再按空格键放下；按 Esc 键取消。',
};

interface SortableSlice {
  index: number;
  items: unknown[];
}

// Sortable pins { sortable: { index, items, containerId } } to over.data.current.
// Every other data shape falls back to a bare "已放到新位置" — we never invent
// a fake index.
function sortableFromOver(over: unknown): SortableSlice | null {
  if (!over || typeof over !== 'object') return null;
  const data = (over as { data?: { current?: unknown } }).data?.current;
  if (!data || typeof data !== 'object') return null;
  const slice = (data as { sortable?: unknown }).sortable;
  if (!slice || typeof slice !== 'object') return null;
  const { index, items } = slice as { index?: unknown; items?: unknown };
  if (typeof index !== 'number' || !Array.isArray(items)) return null;
  return { index, items };
}

function positionText(over: unknown): string {
  const slice = sortableFromOver(over);
  if (!slice) return '已放到新位置。';
  return `已放到第 ${slice.index + 1} 位，共 ${slice.items.length} 位。`;
}

function hoverText(over: unknown): string {
  const slice = sortableFromOver(over);
  if (!slice) return '悬停在可放置区域。';
  return `悬停在第 ${slice.index + 1} 位。`;
}

export const ANNOUNCEMENTS: Announcements = {
  onDragStart() {
    return '已拿起项目。';
  },
  onDragOver({ over }) {
    if (over) return hoverText(over);
    return '离开了可放置区域。';
  },
  onDragEnd({ over }) {
    if (over) return positionText(over);
    return '已放回原位。';
  },
  onDragCancel() {
    return '已取消移动，项目回到原位。';
  },
};
