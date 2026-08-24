import type { ExecutionRecord } from './executionRecordsApi';
import type {
  ChecklistEntry,
  ProjectDetail,
  SubDetail,
} from './projectsApi';
import type { Review } from './reviewApi';
import type { ScheduleEvent } from './scheduleApi';
import type { Shot } from './storyboardApi';

export type StudioGraphLens = 'structure' | 'production';

export type StudioGraphNodeKind =
  | 'mother'
  | 'sub'
  | 'checklist'
  | 'shot'
  | 'platform'
  | 'schedule'
  | 'execution'
  | 'review';

export type StudioGraphRelationship =
  | 'contains'
  | 'publishes_as'
  | 'next'
  | 'scheduled'
  | 'evidence'
  | 'review';

export interface StudioGraphNode {
  id: string;
  kind: StudioGraphNodeKind;
  label: string;
  status?: string;
  href?: string;
  revision?: number;
  metadata?: Record<string, unknown>;
}

export interface StudioGraphEdge {
  from: string;
  to: string;
  rel: StudioGraphRelationship;
}

export interface StudioGraph {
  version: 1;
  root: {
    id: string;
    kind: 'mother';
  };
  nodes: StudioGraphNode[];
  edges: StudioGraphEdge[];
}

export interface StudioGraphSubSource {
  detail: SubDetail;
  shots: Shot[];
  schedule: ScheduleEvent[];
  executionRecords: ExecutionRecord[];
  review: Review | null;
}

export interface StudioGraphSource {
  project: ProjectDetail;
  schedule: ScheduleEvent[];
  executionRecords: ExecutionRecord[];
  subs: StudioGraphSubSource[];
}

export function studioNodeId(
  kind: StudioGraphNodeKind,
  id: number,
): string {
  return `${kind}:${id}`;
}

function subHash(motherId: number, subId: number): string {
  return `#/projects/${motherId}/subs/${subId}`;
}

function sortedChecklist(items: ChecklistEntry[]): ChecklistEntry[] {
  return [...items].sort(
    (left, right) => left.sort_order - right.sort_order || left.id - right.id,
  );
}

function sortedShots(items: Shot[]): Shot[] {
  return [...items].sort(
    (left, right) => left.sort_order - right.sort_order || left.id - right.id,
  );
}

function addSequence(
  graph: StudioGraph,
  ownerId: string,
  nodes: StudioGraphNode[],
): void {
  if (nodes.length === 0) return;
  graph.nodes.push(...nodes);
  graph.edges.push({ from: ownerId, to: nodes[0].id, rel: 'contains' });
  for (let index = 1; index < nodes.length; index += 1) {
    graph.edges.push({
      from: nodes[index - 1].id,
      to: nodes[index].id,
      rel: 'next',
    });
  }
}

export function projectStudioGraph(
  source: StudioGraphSource,
  lens: StudioGraphLens,
): StudioGraph {
  const motherId = studioNodeId('mother', source.project.id);
  const graph: StudioGraph = {
    version: 1,
    root: { id: motherId, kind: 'mother' },
    nodes: [
      {
        id: motherId,
        kind: 'mother',
        label: source.project.name,
        status: source.project.lifecycle,
        href: `#/projects/${source.project.id}`,
        revision: source.project.revision,
        metadata: { category: source.project.category },
      },
    ],
    edges: [],
  };

  const subs = [...source.subs].sort(
    (left, right) =>
      left.detail.sort_order - right.detail.sort_order ||
      left.detail.id - right.detail.id,
  );

  for (const sub of subs) {
    const detail = sub.detail;
    const subId = studioNodeId('sub', detail.id);
    const href = subHash(source.project.id, detail.id);
    graph.nodes.push({
      id: subId,
      kind: 'sub',
      label: detail.name,
      status: detail.lifecycle,
      href,
      revision: detail.revision,
      metadata: {
        sub_type: detail.sub_type,
        publish_intent: detail.publish_intent,
      },
    });
    graph.edges.push({ from: motherId, to: subId, rel: 'contains' });

    if (lens === 'structure') {
      for (const platform of detail.platform_versions ?? []) {
        const platformId = studioNodeId('platform', platform.id);
        graph.nodes.push({
          id: platformId,
          kind: 'platform',
          label: platform.title
            ? `${platform.platform} · ${platform.title}`
            : platform.platform,
          status: platform.status,
          href,
          revision: platform.revision,
          metadata: {
            platform: platform.platform,
            sub_project_id: detail.id,
          },
        });
        graph.edges.push({
          from: subId,
          to: platformId,
          rel: 'publishes_as',
        });
      }
      continue;
    }

    const checklistNodes = sortedChecklist(detail.checklist).map((item) => ({
      id: studioNodeId('checklist', item.id),
      kind: 'checklist' as const,
      label: item.title,
      status: item.is_done ? 'done' : 'pending',
      href,
      revision: item.revision,
      metadata: {
        sub_project_id: detail.id,
        sort_order: item.sort_order,
      },
    }));
    addSequence(graph, subId, checklistNodes);

    const shotNodes = sortedShots(sub.shots).map((shot, index) => ({
      id: studioNodeId('shot', shot.id),
      kind: 'shot' as const,
      label: `镜头 ${index + 1} · ${shot.description}`,
      status: shot.shot_status,
      href,
      revision: shot.revision,
      metadata: {
        sub_project_id: detail.id,
        sort_order: shot.sort_order,
      },
    }));
    addSequence(graph, subId, shotNodes);
  }

  return graph;
}

export function graphHasProjectContent(graph: StudioGraph): boolean {
  return graph.edges.length > 0;
}
