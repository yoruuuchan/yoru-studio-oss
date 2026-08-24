import type { ExecutionRecord } from '../src/executionRecordsApi';
import type { ProjectDetail, SubDetail } from '../src/projectsApi';
import type { Review } from '../src/reviewApi';
import type { ScheduleEvent } from '../src/scheduleApi';
import type { Shot } from '../src/storyboardApi';
import type {
  StudioGraphSource,
  StudioGraphSubSource,
} from '../src/studioGraph';

export function projectDetail(
  overrides: Partial<ProjectDetail> = {},
): ProjectDetail {
  return {
    id: 12,
    name: '真实母项目',
    category: 'creation_spread',
    lifecycle: 'active',
    end_reason: null,
    end_note: null,
    pause_reason: null,
    next_check_at: null,
    topic: null,
    creative_intent: null,
    core_view: null,
    target_audience: null,
    narrative_direction: null,
    default_column: null,
    source_info: null,
    test_environment: null,
    conclusions: null,
    risks: null,
    uncertainties: null,
    version_region: null,
    next_step: null,
    revision: 4,
    created_at: '2026-08-01T00:00:00Z',
    updated_at: '2026-08-24T00:00:00Z',
    subs: [],
    ...overrides,
  };
}

export function subDetail(
  id: number,
  overrides: Partial<SubDetail> = {},
): SubDetail {
  return {
    id,
    mother_project_id: 12,
    name: `子项目 ${id}`,
    sub_type: 'video',
    lifecycle: 'active',
    publish_intent: 'planned',
    content_column: 'AI 工具实测',
    goal: null,
    completion_criteria: null,
    target_reader: null,
    content_structure: null,
    next_step: null,
    review_status: 'none',
    pause_reason: null,
    next_check_at: null,
    abandon_reason: null,
    sort_order: id,
    revision: 2,
    created_at: '2026-08-01T00:00:00Z',
    updated_at: '2026-08-24T00:00:00Z',
    checklist: [],
    mother: {
      id: 12,
      name: '真实母项目',
      lifecycle: 'active',
      category: 'creation_spread',
      default_column: null,
    },
    platform_versions: [],
    publish_progress: 'none',
    ...overrides,
  };
}

export function shot(id: number, overrides: Partial<Shot> = {}): Shot {
  return {
    id,
    sub_project_id: 51,
    sort_order: id,
    description: `镜头 ${id}`,
    shot_size: null,
    camera_position: null,
    movement: null,
    equipment: null,
    location: null,
    props: null,
    sound: null,
    field_note: null,
    shot_status: 'pending',
    image_count: 0,
    cover_attachment_id: null,
    revision: 1,
    created_at: '2026-08-01T00:00:00Z',
    updated_at: '2026-08-24T00:00:00Z',
    ...overrides,
  };
}

export function subSource(
  id: number,
  overrides: Partial<StudioGraphSubSource> = {},
): StudioGraphSubSource {
  return {
    detail: subDetail(id),
    shots: [],
    schedule: [],
    executionRecords: [],
    review: null,
    ...overrides,
  };
}

export function graphSource(
  overrides: Partial<StudioGraphSource> = {},
): StudioGraphSource {
  return {
    project: projectDetail(),
    schedule: [],
    executionRecords: [],
    subs: [],
    ...overrides,
  };
}

// Type anchors used by exporter tests when filling richer branches.
export type FixtureSchedule = ScheduleEvent;
export type FixtureExecution = ExecutionRecord;
export type FixtureReview = Review;
