import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, expect, it, vi } from 'vitest';
import { ApiError } from '../src/api';
import ProjectDetailPage from '../src/ProjectDetailPage';
import { getProject, patchProject } from '../src/projectsApi';
import type { ProjectDetail } from '../src/projectsApi';

vi.mock('../src/projectsApi', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../src/projectsApi')>();
  return {
    ...actual,
    getProject: vi.fn(),
    patchProject: vi.fn(),
  };
});

// The parent conflict path is the subject here. These self-loading blocks are
// unrelated and would otherwise start their own API requests after the parent
// detail arrives.
vi.mock('../src/AttachmentsBlock', () => ({
  default: () => null,
  DEFAULT_ATTACHMENTS_EYEBROW: { en: 'shared materials', zh: '共享素材' },
  ImageViewerDialog: () => null,
}));
vi.mock('../src/ExecutionRecordsBlock', () => ({ default: () => null }));
vi.mock('../src/ProjectScheduleBlock', () => ({ default: () => null }));
vi.mock('../src/router', () => ({ navigate: vi.fn() }));

function project(): ProjectDetail {
  return {
    id: 11,
    name: '服务器母项目',
    category: 'personal',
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
    lifecycle: 'active',
    end_reason: null,
    end_note: null,
    pause_reason: null,
    next_check_at: null,
    revision: 1,
    created_at: '2026-08-01T00:00:00Z',
    updated_at: '2026-08-01T00:00:00Z',
    subs: [],
  };
}

beforeEach(() => {
  vi.mocked(getProject).mockReset();
  vi.mocked(patchProject).mockReset();
});

it('parent fallback reload 失败时不把旧 revision 假装成已刷新', async () => {
  vi.mocked(getProject)
    .mockResolvedValueOnce(project())
    .mockRejectedValueOnce(new ApiError(0, 'offline', 'GET failed'));
  vi.mocked(patchProject).mockRejectedValueOnce(
    new ApiError(409, 'revision conflict', 'PATCH rejected', {
      code: 'revision_conflict',
      // Deliberately absent: this exercises the parent's fallback GET rather
      // than the normal fast path that adopts current directly.
    }),
  );

  const user = userEvent.setup();
  render(<ProjectDetailPage motherId={11} />);
  await user.click(await screen.findByRole('button', { name: '编辑' }));
  const name = screen.getByLabelText('名称');
  await user.clear(name);
  await user.type(name, '不能丢的母项目草稿');
  await user.click(screen.getByRole('button', { name: '保存' }));

  await screen.findByText(/请关闭后重新打开项目再试/);
  expect(name).toHaveValue('不能丢的母项目草稿');
  expect(screen.getByRole('button', { name: '保存' })).toBeEnabled();
  expect(
    screen.queryByRole('button', { name: '保留本地草稿并重试' }),
  ).not.toBeInTheDocument();
  await waitFor(() => expect(getProject).toHaveBeenCalledTimes(2));
});
