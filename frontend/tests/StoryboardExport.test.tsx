import { render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import StoryboardBlock from '../src/StoryboardBlock';
import StoryboardPrintPage from '../src/StoryboardPrintPage';
import { getSubProject } from '../src/projectsApi';
import type { SubDetail } from '../src/projectsApi';
import { listShots } from '../src/storyboardApi';
import type { Shot } from '../src/storyboardApi';

vi.mock('../src/storyboardApi', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../src/storyboardApi')>();
  return {
    ...actual,
    listShots: vi.fn(),
  };
});

vi.mock('../src/projectsApi', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../src/projectsApi')>();
  return {
    ...actual,
    getSubProject: vi.fn(),
  };
});

vi.mock('../src/router', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../src/router')>();
  return {
    ...actual,
    navigate: vi.fn(),
  };
});

function shot(id: number, overrides: Partial<Shot> = {}): Shot {
  return {
    id,
    sub_project_id: 22,
    sort_order: id - 1,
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
    created_at: '2026-08-09T00:00:00Z',
    updated_at: '2026-08-09T00:00:00Z',
    ...overrides,
  };
}

function subDetail(overrides: Partial<SubDetail> = {}): SubDetail {
  return {
    id: 22,
    mother_project_id: 11,
    name: '第一支重启',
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
    revision: 1,
    created_at: '2026-08-01T00:00:00Z',
    updated_at: '2026-08-01T00:00:00Z',
    checklist: [],
    mother: {
      id: 11,
      name: '母项目名',
      lifecycle: 'active',
      category: 'personal',
      default_column: null,
    },
    ...overrides,
  };
}

beforeEach(() => {
  vi.mocked(listShots).mockReset();
  vi.mocked(getSubProject).mockReset();
});

describe('StoryboardBlock export entries', () => {
  it('hides both entries when the storyboard is empty', async () => {
    vi.mocked(listShots).mockResolvedValue({ items: [] });

    render(<StoryboardBlock detail={subDetail()} />);

    // Wait for the load to settle so the empty state renders.
    await waitFor(() =>
      expect(
        screen.getByText(/还没有分镜/),
      ).toBeInTheDocument(),
    );

    expect(screen.queryByTestId('sb-export-xlsx')).toBeNull();
    expect(screen.queryByTestId('sb-print-link')).toBeNull();
  });

  it('shows the two entries with the correct hrefs once there is at least one shot', async () => {
    vi.mocked(listShots).mockResolvedValue({ items: [shot(1)] });

    render(<StoryboardBlock detail={subDetail()} />);

    const excel = await screen.findByTestId('sb-export-xlsx');
    const print = await screen.findByTestId('sb-print-link');

    // The Excel entry is a same-origin anchor — the session cookie rides
    // along on the navigation, deliberately not fetch-into-blob.
    expect(excel.tagName).toBe('A');
    expect(excel).toHaveAttribute(
      'href',
      '/api/sub-projects/22/storyboard/export.xlsx',
    );
    expect(excel).toHaveTextContent('导出 Excel');

    // Print entry is a hash link that App.tsx swaps for the standalone page.
    expect(print.tagName).toBe('A');
    expect(print).toHaveAttribute('href', '#/sub/22/storyboard/print');
    expect(print).toHaveTextContent('打印视图');
  });
});

describe('StoryboardPrintPage', () => {
  // The larger render (two shots × twelve fields × the whole table) is slow
  // enough under the full-suite worker to occasionally miss the 5s default;
  // give it more room, isolated runs still finish under a second.
  it('renders every column header and one row per shot', { timeout: 15000 }, async () => {
    const shots: Shot[] = [
      shot(1, {
        description: '女主推门',
        shot_size: '中景',
        camera_position: '过肩',
        movement: '手持跟',
        equipment: 'FX3',
        location: '东湖老屋',
        props: '旧门把手',
        sound: '现场同期',
        shot_status: 'done',
        field_note: '第三条最好',
      }),
      shot(2, {
        description: '空镜',
        shot_status: 'pending',
      }),
    ];
    vi.mocked(listShots).mockResolvedValue({ items: shots });
    vi.mocked(getSubProject).mockResolvedValue(subDetail());

    render(<StoryboardPrintPage subId={22} />);

    // Header row: every column label the spec lists.
    await screen.findByText('序号');
    for (const label of ['参考图', '画面描述', '拍法', '现场', '状态', '现场备注']) {
      expect(screen.getByText(label)).toBeInTheDocument();
    }

    // Sub name + mother name printed in the header block.
    expect(screen.getByText('第一支重启')).toBeInTheDocument();
    expect(screen.getByText('母项目名')).toBeInTheDocument();

    // Total shot count is in the meta line.
    expect(screen.getByText(/共 2 个镜头/)).toBeInTheDocument();

    // Row content: the filled shot is written out; 未拍 status prints on the
    // second shot per spec (纸面必须能看到未拍).
    expect(screen.getByText('女主推门')).toBeInTheDocument();
    expect(screen.getByText('空镜')).toBeInTheDocument();
    expect(screen.getByText('完成')).toBeInTheDocument();
    expect(screen.getByText('未拍')).toBeInTheDocument();

    // 拍法 / 现场 labels come from storyboardLabels.ts.
    expect(screen.getAllByText('景别').length).toBeGreaterThan(0);
    expect(screen.getAllByText('地点').length).toBeGreaterThan(0);
  });

  it('renders an empty-state note when the storyboard has no shots', async () => {
    vi.mocked(listShots).mockResolvedValue({ items: [] });
    vi.mocked(getSubProject).mockResolvedValue(subDetail());

    render(<StoryboardPrintPage subId={22} />);

    await screen.findByText(/这个子项目还没有分镜/);
  });

  it('shows a print button and a return link that navigate away', async () => {
    vi.mocked(listShots).mockResolvedValue({ items: [shot(1)] });
    vi.mocked(getSubProject).mockResolvedValue(subDetail());

    render(<StoryboardPrintPage subId={22} />);

    const printBtn = await screen.findByTestId('sb-print-btn');
    expect(printBtn).toBeInTheDocument();
    expect(printBtn).toHaveTextContent('打印 / 存为 PDF');

    // Screen-only tools: the button label is user-facing, but the class flags
    // them for @media print to hide.
    expect(printBtn.closest('.sb-print-tools')).not.toBeNull();

    expect(screen.getByRole('button', { name: '返回子项目' })).toBeInTheDocument();
  });
});
