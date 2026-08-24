import type {
  MarkerId,
  TopicBuilder,
} from 'xmind-generator';
import type { ExecutionRecord } from './executionRecordsApi';
import type { PlatformVersionSummary } from './platformVersionsApi';
import type { ChecklistEntry, SubDetail } from './projectsApi';
import type { Review } from './reviewApi';
import type { ScheduleEvent } from './scheduleApi';
import type { Shot } from './storyboardApi';
import type { StudioGraphSource, StudioGraphSubSource } from './studioGraph';

export interface XmindArtifact {
  buffer: ArrayBuffer;
  filename: string;
}

export interface XmindDownloadResult {
  filename: string;
  byteLength: number;
}

export class NoXmindContentError extends Error {
  constructor() {
    super('这个母项目还没有可导出的子项目、日程或执行记录。');
    this.name = 'NoXmindContentError';
  }
}

type XmindModule = typeof import('xmind-generator');

const SUB_TYPE_LABELS: Record<SubDetail['sub_type'], string> = {
  video: '视频',
  xhs_post: '小红书图文',
  article: '公众号文章',
  asset_delivery: '资产交付',
  other: '其他',
};

const SHOT_STATUS_LABELS: Record<Shot['shot_status'], string> = {
  pending: '未拍',
  done: '完成',
  retake: '需补拍',
  failed: '失败',
  cancelled: '取消',
};

const EVENT_STATUS_LABELS: Record<ScheduleEvent['status'], string> = {
  planned: '计划中',
  done: '已完成',
  cancelled: '已取消',
  missed: '已错过',
  superseded: '已顺延',
};

const INVALID_FILENAME_CHARACTER = /[<>:"/\\|?*]/;

const REVIEW_FIELDS: ReadonlyArray<
  readonly [label: string, key: keyof Review]
> = [
  ['满意度', 'satisfaction'],
  ['意图实现', 'intent_realized'],
  ['最大问题', 'biggest_problem'],
  ['下次调整', 'next_adjustment'],
  ['可复用资产', 'reusable_assets_note'],
  ['制作时间', 'production_time_note'],
  ['发布数据', 'publish_data_note'],
  ['平台差异', 'platform_diff_note'],
  ['包装表现', 'packaging_note'],
  ['工作流问题', 'workflow_issues'],
  ['派生方向', 'derived_content_note'],
];

function branch(
  xmind: XmindModule,
  title: string,
  children: TopicBuilder[],
): TopicBuilder | null {
  return children.length > 0 ? xmind.Topic(title).children(children) : null;
}

function optionalLabels(topic: TopicBuilder, labels: string[]): TopicBuilder {
  return labels.length > 0 ? topic.labels(labels) : topic;
}

function checklistTopics(
  xmind: XmindModule,
  items: ChecklistEntry[],
): TopicBuilder[] {
  return [...items]
    .sort(
      (left, right) =>
        left.sort_order - right.sort_order || left.id - right.id,
    )
    .map((item) => {
      const marker: MarkerId = item.is_done
        ? xmind.Marker.Task.done
        : xmind.Marker.Task.start;
      return xmind.Topic(item.title).markers([marker]);
    });
}

function shotNote(shot: Shot): string | null {
  const fields: Array<[string, string | null]> = [
    ['景别', shot.shot_size],
    ['机位', shot.camera_position],
    ['运动', shot.movement],
    ['器材', shot.equipment],
    ['地点', shot.location],
    ['道具', shot.props],
    ['声音', shot.sound],
    ['现场备注', shot.field_note],
  ];
  const lines = fields
    .filter((entry): entry is [string, string] => Boolean(entry[1]))
    .map(([label, value]) => `${label}：${value}`);
  return lines.length > 0 ? lines.join('\n') : null;
}

function shotTopics(xmind: XmindModule, shots: Shot[]): TopicBuilder[] {
  return [...shots]
    .sort(
      (left, right) =>
        left.sort_order - right.sort_order || left.id - right.id,
    )
    .map((shot, index) => {
      let topic = xmind
        .Topic(`镜头 ${index + 1} · ${shot.description}`)
        .labels([SHOT_STATUS_LABELS[shot.shot_status]]);
      const note = shotNote(shot);
      if (note) topic = topic.note(note);
      return topic;
    });
}

function platformTopics(
  xmind: XmindModule,
  versions: PlatformVersionSummary[],
): TopicBuilder[] {
  return versions.map((version) => {
    const title = version.title
      ? `${version.platform} · ${version.title}`
      : version.platform;
    const labels: string[] = [version.status];
    if (version.publish_at) labels.push(version.publish_at);
    return xmind.Topic(title).labels(labels);
  });
}

function eventTime(event: ScheduleEvent): string | null {
  if (event.time_mode === 'datetime') return event.starts_at;
  if (event.time_mode === 'all_day') return event.local_date;
  if (event.fuzzy_type && event.fuzzy_anchor) {
    return `${event.fuzzy_type} · ${event.fuzzy_anchor}`;
  }
  return null;
}

function scheduleTopics(
  xmind: XmindModule,
  events: ScheduleEvent[],
): TopicBuilder[] {
  return events.map((event) => {
    const labels = [EVENT_STATUS_LABELS[event.status]];
    const time = eventTime(event);
    if (time) labels.push(time);
    let topic = xmind.Topic(event.title).labels(labels);
    if (event.note) topic = topic.note(event.note);
    return topic;
  });
}

function executionTopics(
  xmind: XmindModule,
  records: ExecutionRecord[],
): TopicBuilder[] {
  return records.map((record) => {
    const title = record.title || record.record_type;
    const labels = [record.record_type];
    if (record.result) labels.push(record.result);
    let topic = optionalLabels(xmind.Topic(title), labels);
    const note = record.problems_next || record.actual_note || record.planned_note;
    if (note) topic = topic.note(note);
    return topic;
  });
}

function reviewTopics(xmind: XmindModule, review: Review | null): TopicBuilder[] {
  if (!review) return [];
  return REVIEW_FIELDS.flatMap(([label, key]) => {
    const value = review[key];
    return typeof value === 'string' && value.trim()
      ? [xmind.Topic(`${label} · ${value}`)]
      : [];
  });
}

function subTopic(
  xmind: XmindModule,
  source: StudioGraphSubSource,
): TopicBuilder {
  const children = [
    branch(xmind, '任务清单', checklistTopics(xmind, source.detail.checklist)),
    branch(xmind, '分镜', shotTopics(xmind, source.shots)),
    branch(
      xmind,
      '平台版本',
      platformTopics(xmind, source.detail.platform_versions ?? []),
    ),
    branch(xmind, '日程', scheduleTopics(xmind, source.schedule)),
    branch(xmind, '执行记录', executionTopics(xmind, source.executionRecords)),
    branch(xmind, '复盘', reviewTopics(xmind, source.review)),
  ].filter((topic): topic is TopicBuilder => topic !== null);

  let topic = xmind
    .Topic(source.detail.name)
    .labels([
      SUB_TYPE_LABELS[source.detail.sub_type],
      source.detail.lifecycle,
    ]);
  if (children.length > 0) topic = topic.children(children);
  return topic;
}

export function projectHasXmindContent(source: StudioGraphSource): boolean {
  return (
    source.subs.length > 0 ||
    source.schedule.length > 0 ||
    source.executionRecords.length > 0
  );
}

export function projectXmindFilename(projectName: string): string {
  let base = Array.from(projectName)
    .map((character) =>
      character.charCodeAt(0) < 32 || INVALID_FILENAME_CHARACTER.test(character)
        ? '_'
        : character,
    )
    .join('')
    .replace(/\s+/g, ' ')
    .trim()
    .replace(/[. ]+$/g, '');
  if (!base) base = 'yoru-studio-project';
  if (/^(con|prn|aux|nul|com[1-9]|lpt[1-9])(?:\..*)?$/i.test(base)) {
    base = `_${base}`;
  }
  base = Array.from(base).slice(0, 120).join('').replace(/[. ]+$/g, '');
  return `${base || 'yoru-studio-project'}.xmind`;
}

export async function generateProjectXmind(
  source: StudioGraphSource,
): Promise<XmindArtifact> {
  if (!projectHasXmindContent(source)) throw new NoXmindContentError();

  const xmind = await import('xmind-generator');
  const rootChildren: TopicBuilder[] = [...source.subs]
    .sort(
      (left, right) =>
        left.detail.sort_order - right.detail.sort_order ||
        left.detail.id - right.detail.id,
    )
    .map((sub) => subTopic(xmind, sub));

  const motherSchedule = branch(
    xmind,
    '母项目日程',
    scheduleTopics(xmind, source.schedule),
  );
  if (motherSchedule) rootChildren.push(motherSchedule);
  const motherExecution = branch(
    xmind,
    '母项目执行记录',
    executionTopics(xmind, source.executionRecords),
  );
  if (motherExecution) rootChildren.push(motherExecution);

  const root = xmind
    .RootTopic(source.project.name)
    .sheetTitle('Yoru Studio 项目图谱')
    .labels([source.project.lifecycle, source.project.category])
    .children(rootChildren);
  const workbook = xmind.Workbook(root);
  const buffer = await workbook.archive();
  return {
    buffer,
    filename: projectXmindFilename(source.project.name),
  };
}

export async function exportProjectToXmind(
  source: StudioGraphSource,
): Promise<XmindDownloadResult> {
  const artifact = await generateProjectXmind(source);
  const blob = new Blob([artifact.buffer], {
    type: 'application/vnd.xmind.workbook',
  });
  const url = URL.createObjectURL(blob);
  const link = document.createElement('a');
  link.href = url;
  link.download = artifact.filename;
  link.style.display = 'none';
  document.body.append(link);
  link.click();
  link.remove();
  window.setTimeout(() => URL.revokeObjectURL(url), 0);
  return {
    filename: artifact.filename,
    byteLength: artifact.buffer.byteLength,
  };
}
