// Chinese labels for the settings page (PRD 7.3): the export summary counts
// and the backup-status panel's unknown reasons.

// The manifest counts every content table in the live schema, including ones
// she has no word for — activity_log, asset_links, users. This is the subset
// she would recognise, in the order she thinks about them, with the measure
// word each one takes. Anything not listed here is simply not spoken aloud;
// the table is still inside the zip, it just has no line in the panel.
export const EXPORT_COUNT_LABELS: ReadonlyArray<{
  table: string;
  measure: string;
  label: string;
}> = [
  { table: 'mother_projects', measure: '个', label: '项目' },
  { table: 'sub_projects', measure: '个', label: '子项目' },
  { table: 'schedule_events', measure: '条', label: '日程' },
  { table: 'execution_records', measure: '条', label: '执行记录' },
  { table: 'storyboard_shots', measure: '个', label: '分镜' },
  { table: 'review_records', measure: '次', label: '复盘' },
  { table: 'attachments', measure: '张', label: '素材' },
];

// 「12 个项目 · 38 个子项目 · 156 张素材」. Zeroes are dropped rather than
// printed: a fresh install would otherwise read as a wall of 0, which says
// nothing except that the counting worked. Returns '' when every count she
// has a word for is zero, and the caller renders no line at all.
export function exportCountLine(tables: Record<string, number>): string {
  return EXPORT_COUNT_LABELS.filter(({ table }) => (tables[table] ?? 0) > 0)
    .map(({ table, measure, label }) => `${tables[table]} ${measure}${label}`)
    .join(' · ');
}

// Reason codes from studio/backups.py's status readers, in her words. A code
// this map has never heard of falls back to the generic line — the panel
// still says 状态未知 rather than crashing or guessing.
const BACKUP_UNKNOWN_REASON_LABELS: Record<string, string> = {
  no_rows: '还没有备份记录',
  not_configured: '没有配置备份状态目录',
  file_missing: '容量状态文件不存在',
  unreadable: '容量状态文件读取失败',
  invalid_json: '容量状态文件解析失败',
  unrecognized_schema: '容量状态文件的格式不认识',
};

export function backupUnknownReason(reason: string | null): string {
  return (reason && BACKUP_UNKNOWN_REASON_LABELS[reason]) || '原因未知';
}
