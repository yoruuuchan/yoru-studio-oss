import { listExecutionRecords } from './executionRecordsApi';
import { getProject, getSubProject } from './projectsApi';
import { getSubReview } from './reviewApi';
import { listEvents } from './scheduleApi';
import { listShots } from './storyboardApi';
import type { StudioGraphSource, StudioGraphSubSource } from './studioGraph';

export async function loadStudioGraphSource(
  motherId: number,
): Promise<StudioGraphSource> {
  const project = await getProject(motherId);

  const [scheduleResponse, executionResponse, subs] = await Promise.all([
    listEvents({ mother_project_id: motherId }),
    listExecutionRecords({ kind: 'mother', id: motherId }),
    Promise.all(
      project.subs.map(async (summary): Promise<StudioGraphSubSource> => {
        const [detail, shotsResponse, subSchedule, subExecution, reviewResponse] =
          await Promise.all([
            getSubProject(summary.id),
            summary.sub_type === 'video'
              ? listShots(summary.id)
              : Promise.resolve({ items: [] }),
            listEvents({ sub_project_id: summary.id }),
            listExecutionRecords({ kind: 'sub', id: summary.id }),
            getSubReview(summary.id),
          ]);
        return {
          detail,
          shots: shotsResponse.items,
          schedule: subSchedule.items,
          executionRecords: subExecution.items,
          review: reviewResponse.review,
        };
      }),
    ),
  ]);

  return {
    project,
    schedule: scheduleResponse.items,
    executionRecords: executionResponse.items,
    subs,
  };
}
