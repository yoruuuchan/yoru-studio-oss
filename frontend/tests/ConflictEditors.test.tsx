import { useState } from 'react';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { ApiError } from '../src/api';
import { EditMotherDialog } from '../src/ProjectDetailPage';
import { EditSubDialog } from '../src/SubProjectPage';
import EventFormDialog from '../src/EventFormDialog';
import { PvEditDialog } from '../src/PlatformVersionDetailDialog';
import { ShotForm } from '../src/StoryboardBlock';
import { patchProject, patchSubProject } from '../src/projectsApi';
import type { ProjectDetail, SubDetail } from '../src/projectsApi';
import { patchEvent } from '../src/scheduleApi';
import type { ScheduleEventDetail } from '../src/scheduleApi';
import { patchPlatformVersion } from '../src/platformVersionsApi';
import type { PlatformVersionDetail } from '../src/platformVersionsApi';
import { patchShot } from '../src/storyboardApi';
import type { Shot } from '../src/storyboardApi';
import { listAttachments } from '../src/attachmentsApi';

vi.mock('../src/projectsApi', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../src/projectsApi')>();
  return {
    ...actual,
    patchProject: vi.fn(),
    patchSubProject: vi.fn(),
  };
});

vi.mock('../src/scheduleApi', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../src/scheduleApi')>();
  return { ...actual, patchEvent: vi.fn() };
});

vi.mock('../src/platformVersionsApi', async (importOriginal) => {
  const actual = await importOriginal<
    typeof import('../src/platformVersionsApi')
  >();
  return { ...actual, patchPlatformVersion: vi.fn() };
});

vi.mock('../src/storyboardApi', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../src/storyboardApi')>();
  return { ...actual, patchShot: vi.fn() };
});

vi.mock('../src/attachmentsApi', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../src/attachmentsApi')>();
  return { ...actual, listAttachments: vi.fn() };
});

function conflict(current?: unknown): ApiError {
  return new ApiError(
    409,
    'revision conflict',
    'PATCH rejected',
    { code: 'revision_conflict', current },
  );
}

function mother(revision: number, name = '服务器母项目'): ProjectDetail {
  return {
    id: 11,
    name,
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
    revision,
    created_at: '2026-08-01T00:00:00Z',
    updated_at: '2026-08-01T00:00:00Z',
    subs: [],
  };
}

function sub(revision: number, name = '服务器子项目'): SubDetail {
  return {
    id: 22,
    mother_project_id: 11,
    name,
    sub_type: 'video',
    lifecycle: 'active',
    publish_intent: 'undecided',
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
    sort_order: 0,
    revision,
    created_at: '2026-08-01T00:00:00Z',
    updated_at: '2026-08-01T00:00:00Z',
    checklist: [],
    mother: {
      id: 11,
      name: '母项目',
      lifecycle: 'active',
      category: 'personal',
      default_column: null,
    },
  };
}

function scheduleEvent(
  revision: number,
  title = '服务器事件',
): ScheduleEventDetail {
  return {
    id: 33,
    event_type: 'execution',
    title,
    mother_project_id: 11,
    sub_project_id: null,
    time_mode: 'all_day',
    starts_at: null,
    local_date: '2026-08-12',
    timezone: 'Asia/Tokyo',
    fuzzy_type: null,
    fuzzy_anchor: null,
    status: 'planned',
    is_hard: null,
    deadline_type: null,
    deadline_reason: null,
    consequence_note: null,
    missed_reason: null,
    supersedes_id: null,
    note: null,
    revision,
    created_at: '2026-08-01T00:00:00Z',
    updated_at: '2026-08-01T00:00:00Z',
    is_overdue: false,
    owner: { kind: 'mother', id: 11, name: '母项目' },
    reminders: [],
    superseded_by_id: null,
  };
}

function platformVersion(
  revision: number,
  title = '服务器平台稿',
): PlatformVersionDetail {
  return {
    id: 44,
    sub_project_id: 22,
    platform: 'douyin',
    status: 'draft',
    title,
    description: null,
    tags: null,
    publish_at: null,
    link: null,
    publish_note: null,
    diff_note: null,
    metrics_note: null,
    cover_attachment_id: null,
    revision,
    created_at: '2026-08-01T00:00:00Z',
    updated_at: '2026-08-01T00:00:00Z',
    sub: {
      id: 22,
      name: '子项目',
      sub_type: 'video',
      publish_intent: 'undecided',
      review_status: 'none',
      mother_id: 11,
      mother_name: '母项目',
    },
    linked_events: [],
  };
}

function shot(revision: number, description = '服务器画面'): Shot {
  return {
    id: 55,
    sub_project_id: 22,
    sort_order: 0,
    description,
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
    revision,
    created_at: '2026-08-01T00:00:00Z',
    updated_at: '2026-08-01T00:00:00Z',
  };
}

beforeEach(() => {
  vi.mocked(patchProject).mockReset();
  vi.mocked(patchSubProject).mockReset();
  vi.mocked(patchEvent).mockReset();
  vi.mocked(patchPlatformVersion).mockReset();
  vi.mocked(patchShot).mockReset();
  vi.mocked(listAttachments).mockReset();
  vi.mocked(listAttachments).mockResolvedValue({ items: [] });
});

describe('编辑器 revision conflict', () => {
  it('母项目保留草稿，并用刷新后的 revision 重试', async () => {
    const server = mother(2, '另一设备的母项目');
    vi.mocked(patchProject)
      .mockRejectedValueOnce(conflict(server))
      .mockResolvedValueOnce(mother(3, '我的母项目草稿'));

    function Harness() {
      const [detail, setDetail] = useState(mother(1));
      return (
        <EditMotherDialog
          detail={detail}
          onClose={() => undefined}
          onDone={() => undefined}
          onConflict={(current) => setDetail(current ?? server)}
        />
      );
    }

    const user = userEvent.setup();
    render(<Harness />);
    const name = screen.getByLabelText('名称');
    await user.clear(name);
    await user.type(name, '我的母项目草稿');
    await user.click(screen.getByRole('button', { name: '保存' }));

    await screen.findByRole('alert');
    expect(name).toHaveValue('我的母项目草稿');
    await user.click(
      screen.getByRole('button', { name: '保留本地草稿并重试' }),
    );
    await waitFor(() => expect(patchProject).toHaveBeenCalledTimes(2));
    expect(vi.mocked(patchProject).mock.calls[1][1]).toMatchObject({
      revision: 2,
      name: '我的母项目草稿',
    });
  });

  it('子项目保留草稿，并用刷新后的 revision 重试', async () => {
    const server = sub(2, '另一设备的子项目');
    vi.mocked(patchSubProject)
      .mockRejectedValueOnce(conflict(server))
      .mockResolvedValueOnce(sub(3, '我的子项目草稿'));

    function Harness() {
      const [detail, setDetail] = useState(sub(1));
      return (
        <EditSubDialog
          detail={detail}
          onClose={() => undefined}
          onDone={() => undefined}
          onConflict={(current) => setDetail(current ?? server)}
        />
      );
    }

    const user = userEvent.setup();
    render(<Harness />);
    const name = screen.getByLabelText('名称');
    await user.clear(name);
    await user.type(name, '我的子项目草稿');
    await user.click(screen.getByRole('button', { name: '保存' }));

    await screen.findByRole('alert');
    expect(name).toHaveValue('我的子项目草稿');
    await user.click(
      screen.getByRole('button', { name: '保留本地草稿并重试' }),
    );
    await waitFor(() => expect(patchSubProject).toHaveBeenCalledTimes(2));
    expect(vi.mocked(patchSubProject).mock.calls[1][1]).toMatchObject({
      revision: 2,
      name: '我的子项目草稿',
    });
  });

  it('事件保留草稿，并用刷新后的 revision 重试', async () => {
    const server = scheduleEvent(2, '另一设备的事件');
    vi.mocked(patchEvent)
      .mockRejectedValueOnce(conflict(server))
      .mockResolvedValueOnce(scheduleEvent(3, '我的事件草稿'));

    function Harness() {
      const [detail, setDetail] = useState(scheduleEvent(1));
      return (
        <EventFormDialog
          mode="edit"
          initial={detail}
          onClose={() => undefined}
          onDone={() => undefined}
          onConflict={(current) => setDetail(current ?? server)}
        />
      );
    }

    const user = userEvent.setup();
    render(<Harness />);
    const title = screen.getByLabelText('标题');
    await user.clear(title);
    await user.type(title, '我的事件草稿');
    await user.click(screen.getByRole('button', { name: '保存' }));

    await screen.findByRole('alert');
    expect(title).toHaveValue('我的事件草稿');
    await user.click(
      screen.getByRole('button', { name: '保留本地草稿并重试' }),
    );
    await waitFor(() => expect(patchEvent).toHaveBeenCalledTimes(2));
    expect(vi.mocked(patchEvent).mock.calls[1][1]).toMatchObject({
      revision: 2,
      title: '我的事件草稿',
    });
  });

  it('事件业务 409 显示服务器原因，不伪装成 revision conflict', async () => {
    const onConflict = vi.fn();
    vi.mocked(patchEvent).mockRejectedValueOnce(
      new ApiError(
        409,
        'event time has passed; use postpone',
        'PATCH rejected',
        'event time has passed; use postpone',
      ),
    );

    const user = userEvent.setup();
    render(
      <EventFormDialog
        mode="edit"
        initial={scheduleEvent(1)}
        onClose={() => undefined}
        onDone={() => undefined}
        onConflict={onConflict}
      />,
    );
    const title = screen.getByLabelText('标题');
    await user.clear(title);
    await user.type(title, '仍要保留的事件草稿');
    await user.click(screen.getByRole('button', { name: '保存' }));

    await screen.findByText(/event time has passed; use postpone/);
    expect(title).toHaveValue('仍要保留的事件草稿');
    expect(screen.getByRole('button', { name: '保存' })).toBeEnabled();
    expect(onConflict).not.toHaveBeenCalled();
    expect(
      screen.queryByRole('button', { name: '保留本地草稿并重试' }),
    ).not.toBeInTheDocument();
  });

  it('平台版本保留草稿，并用刷新后的 revision 重试', async () => {
    const server = platformVersion(2, '另一设备的平台稿');
    vi.mocked(patchPlatformVersion)
      .mockRejectedValueOnce(conflict(server))
      .mockResolvedValueOnce(platformVersion(3, '我的平台草稿'));

    function Harness() {
      const [detail, setDetail] = useState(platformVersion(1));
      return (
        <PvEditDialog
          detail={detail}
          onClose={() => undefined}
          onDone={() => undefined}
          onConflict={(current) => setDetail(current ?? server)}
        />
      );
    }

    const user = userEvent.setup();
    render(<Harness />);
    const title = screen.getByLabelText('标题');
    await user.clear(title);
    await user.type(title, '我的平台草稿');
    await user.click(screen.getByRole('button', { name: '保存' }));

    await screen.findByRole('alert');
    expect(title).toHaveValue('我的平台草稿');
    await user.click(
      screen.getByRole('button', { name: '保留本地草稿并重试' }),
    );
    await waitFor(() => expect(patchPlatformVersion).toHaveBeenCalledTimes(2));
    expect(vi.mocked(patchPlatformVersion).mock.calls[1][1]).toMatchObject({
      revision: 2,
      title: '我的平台草稿',
    });
  });

  it.each([
    {
      editor: '母项目',
      field: '名称',
      draft: '母项目离线草稿',
      prompt: /请关闭后重新打开项目再试/,
      prepare: () => vi.mocked(patchProject).mockRejectedValueOnce(conflict()),
      renderEditor: (recover: () => Promise<void>) => (
        <EditMotherDialog
          detail={mother(1)}
          onClose={() => undefined}
          onDone={() => undefined}
          onConflict={recover}
        />
      ),
    },
    {
      editor: '子项目',
      field: '名称',
      draft: '子项目离线草稿',
      prompt: /请关闭后重新打开子项目再试/,
      prepare: () => vi.mocked(patchSubProject).mockRejectedValueOnce(conflict()),
      renderEditor: (recover: () => Promise<void>) => (
        <EditSubDialog
          detail={sub(1)}
          onClose={() => undefined}
          onDone={() => undefined}
          onConflict={recover}
        />
      ),
    },
    {
      editor: '平台版本',
      field: '标题',
      draft: '平台版本离线草稿',
      prompt: /请关闭后重新打开平台版本再试/,
      prepare: () =>
        vi.mocked(patchPlatformVersion).mockRejectedValueOnce(conflict()),
      renderEditor: (recover: () => Promise<void>) => (
        <PvEditDialog
          detail={platformVersion(1)}
          onClose={() => undefined}
          onDone={() => undefined}
          onConflict={recover}
        />
      ),
    },
  ])('$editor 冲突恢复失败时保稿、解锁并提示重开', async (testCase) => {
    testCase.prepare();
    const user = userEvent.setup();
    render(
      testCase.renderEditor(async () => {
        throw new ApiError(0, 'offline', 'GET failed');
      }),
    );
    const field = screen.getByLabelText(testCase.field);
    await user.clear(field);
    await user.type(field, testCase.draft);
    await user.click(screen.getByRole('button', { name: '保存' }));

    await screen.findByText(testCase.prompt);
    expect(field).toHaveValue(testCase.draft);
    expect(screen.getByRole('button', { name: '保存' })).toBeEnabled();
  });

  it('分镜 409 后解除提交锁，并在刷新后重试本地草稿', async () => {
    const server = shot(2, '另一设备的画面');
    vi.mocked(patchShot)
      .mockRejectedValueOnce(conflict(server))
      .mockResolvedValueOnce(shot(3, '我的画面草稿'));

    function Harness() {
      const [detail, setDetail] = useState(shot(1));
      const [conflicted, setConflicted] = useState(false);
      return (
        <>
          {conflicted && <p role="alert">服务器版本已刷新</p>}
          <ShotForm
            subId={22}
            shot={detail}
            busy={false}
            onCancel={() => undefined}
            onSaved={() => undefined}
            onConflict={(current) => {
              setDetail(current ?? server);
              setConflicted(true);
            }}
            onImagesChanged={() => undefined}
          />
        </>
      );
    }

    const user = userEvent.setup();
    render(<Harness />);
    const description = screen.getByLabelText('画面描述');
    await user.clear(description);
    await user.type(description, '我的画面草稿');
    await user.click(screen.getByRole('button', { name: '保存' }));

    await screen.findByRole('alert');
    expect(description).toHaveValue('我的画面草稿');
    expect(screen.getByRole('button', { name: '保存' })).toBeEnabled();
    await user.click(screen.getByRole('button', { name: '保存' }));
    await waitFor(() => expect(patchShot).toHaveBeenCalledTimes(2));
    expect(vi.mocked(patchShot).mock.calls[1][1]).toMatchObject({
      revision: 2,
      description: '我的画面草稿',
    });
  });

  it('分镜冲突恢复失败也解除提交锁，并给出可操作提示', async () => {
    vi.mocked(patchShot).mockRejectedValueOnce(conflict());

    const user = userEvent.setup();
    render(
      <ShotForm
        subId={22}
        shot={shot(1)}
        busy={false}
        onCancel={() => undefined}
        onSaved={() => undefined}
        onConflict={async () => {
          throw new ApiError(0, 'offline', 'GET failed');
        }}
        onImagesChanged={() => undefined}
      />,
    );
    const description = screen.getByLabelText('画面描述');
    await user.clear(description);
    await user.type(description, '不能丢的本地草稿');
    await user.click(screen.getByRole('button', { name: '保存' }));

    await screen.findByText(/请关闭后重新打开镜头再试/);
    expect(description).toHaveValue('不能丢的本地草稿');
    expect(screen.getByRole('button', { name: '保存' })).toBeEnabled();
  });
});
