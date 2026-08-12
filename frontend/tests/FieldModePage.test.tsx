import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { ApiError } from '../src/api';
import FieldModePage from '../src/FieldModePage';
import {
  acknowledgeQueued,
  dropQueued,
  putQueued,
  readQueue,
} from '../src/fieldStore';
import type { QueuedEdit } from '../src/fieldStore';
import { STORAGE_UNAVAILABLE } from '../src/fieldLabels';
import { getShot, listShots, patchShot } from '../src/storyboardApi';
import type { Shot } from '../src/storyboardApi';

const fieldStoreControl = vi.hoisted(() => ({
  nextPutGate: null as Promise<void> | null,
  nextPutResult: null as boolean | null,
  failNextRead: false,
  onPutStarted: null as (() => void) | null,
}));

vi.mock('../src/api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../src/api')>();
  return {
    ...actual,
    fetchMe: vi.fn().mockResolvedValue(null),
    getSessionCsrfToken: vi.fn(() => 'test-csrf'),
  };
});

vi.mock('../src/storyboardApi', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../src/storyboardApi')>();
  return {
    ...actual,
    getShot: vi.fn(),
    listShots: vi.fn(),
    patchShot: vi.fn(),
  };
});

vi.mock('../src/fieldStore', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../src/fieldStore')>();
  return {
    ...actual,
    putQueued: async (edit: QueuedEdit) => {
      const gate = fieldStoreControl.nextPutGate;
      if (gate !== null) {
        fieldStoreControl.nextPutGate = null;
        fieldStoreControl.onPutStarted?.();
        await gate;
      }
      if (fieldStoreControl.nextPutResult !== null) {
        const result = fieldStoreControl.nextPutResult;
        fieldStoreControl.nextPutResult = null;
        return result;
      }
      return actual.putQueued(edit);
    },
    readQueue: async (subId: number) => {
      if (fieldStoreControl.failNextRead) {
        fieldStoreControl.failNextRead = false;
        return { ok: false as const, rows: [] };
      }
      return actual.readQueue(subId);
    },
  };
});

vi.mock('../src/router', () => ({ navigate: vi.fn() }));

function shot(id: number, subId: number, overrides: Partial<Shot> = {}): Shot {
  return {
    id,
    sub_project_id: subId,
    sort_order: 0,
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

function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason?: unknown) => void;
  const promise = new Promise<T>((resolvePromise, rejectPromise) => {
    resolve = resolvePromise;
    reject = rejectPromise;
  });
  return { promise, resolve, reject };
}

beforeEach(() => {
  vi.mocked(getShot).mockReset();
  vi.mocked(listShots).mockReset();
  vi.mocked(patchShot).mockReset();
  fieldStoreControl.nextPutGate = null;
  fieldStoreControl.nextPutResult = null;
  fieldStoreControl.failNextRead = false;
  fieldStoreControl.onPutStarted = null;
});

async function queuedRows(subId: number): Promise<QueuedEdit[]> {
  const result = await readQueue(subId);
  expect(result.ok).toBe(true);
  return result.rows;
}

describe('现场模式队列', () => {
  it('串行发送同一镜头，并让旧 PATCH 成功只确认旧 mutation', async () => {
    const subId = 9101;
    const shotId = 91001;
    const base = shot(shotId, subId);
    const first = deferred<Shot>();
    vi.mocked(listShots).mockResolvedValue({ items: [base] });
    vi.mocked(patchShot)
      .mockImplementationOnce(() => first.promise)
      .mockResolvedValueOnce(
        shot(shotId, subId, { shot_status: 'retake', revision: 3 }),
      );

    const user = userEvent.setup();
    render(<FieldModePage motherId={1} subId={subId} />);
    await screen.findByText('镜 1');

    await user.click(screen.getByRole('button', { name: '完成' }));
    await user.click(screen.getByRole('button', { name: '需补拍' }));

    await waitFor(() => expect(patchShot).toHaveBeenCalledTimes(1));
    expect(vi.mocked(patchShot).mock.calls[0][1]).toMatchObject({
      revision: 1,
      shot_status: 'done',
    });

    await act(async () => {
      first.resolve(shot(shotId, subId, { shot_status: 'done', revision: 2 }));
      await first.promise;
    });

    await waitFor(() => expect(patchShot).toHaveBeenCalledTimes(2));
    expect(vi.mocked(patchShot).mock.calls[1][1]).toMatchObject({
      revision: 2,
      shot_status: 'retake',
    });
    await waitFor(async () => {
      expect(await queuedRows(subId)).toEqual([]);
    });
    expect(screen.getByRole('button', { name: '需补拍' })).toHaveAttribute(
      'aria-pressed',
      'true',
    );
    await dropQueued(shotId);
  });

  it('IndexedDB 确认旧 mutation 时保留并 rebase 新 mutation', async () => {
    const subId = 9102;
    const shotId = 91002;
    const older: QueuedEdit = {
      shotId,
      subId,
      mutationId: 'older',
      shot_status: 'done',
      baseRevision: 4,
      editedAt: '2026-08-09T00:00:00Z',
      state: 'pending',
    };
    const newer: QueuedEdit = {
      ...older,
      mutationId: 'newer',
      shot_status: 'retake',
      editedAt: '2026-08-09T00:00:01Z',
    };
    expect(await putQueued(older)).toBe(true);
    expect(await putQueued(newer)).toBe(true);

    expect(await acknowledgeQueued(older, 5)).toBe(true);
    expect(await queuedRows(subId)).toEqual([
      expect.objectContaining({
        mutationId: 'newer',
        shot_status: 'retake',
        baseRevision: 5,
      }),
    ]);
    await dropQueued(shotId);
  });

  it('旧 PATCH 在新 mutation 正写入 IndexedDB 时也必须等候并 rebase', async () => {
    const subId = 9105;
    const shotId = 91005;
    const first = deferred<Shot>();
    const secondPutStarted = deferred<void>();
    const releaseSecondPut = deferred<void>();
    vi.mocked(listShots).mockResolvedValue({ items: [shot(shotId, subId)] });
    vi.mocked(patchShot)
      .mockImplementationOnce(() => first.promise)
      .mockResolvedValueOnce(
        shot(shotId, subId, { shot_status: 'retake', revision: 3 }),
      );

    const user = userEvent.setup();
    render(<FieldModePage motherId={1} subId={subId} />);
    await screen.findByText('镜 1');
    await user.click(screen.getByRole('button', { name: '完成' }));
    await waitFor(() => expect(patchShot).toHaveBeenCalledTimes(1));

    fieldStoreControl.nextPutGate = releaseSecondPut.promise;
    fieldStoreControl.onPutStarted = () => secondPutStarted.resolve();
    await user.click(screen.getByRole('button', { name: '需补拍' }));
    await secondPutStarted.promise;

    await act(async () => {
      first.resolve(shot(shotId, subId, { shot_status: 'done', revision: 2 }));
      await first.promise;
    });
    expect(patchShot).toHaveBeenCalledTimes(1);

    await act(async () => {
      releaseSecondPut.resolve();
      await releaseSecondPut.promise;
    });
    await waitFor(() => expect(patchShot).toHaveBeenCalledTimes(2));
    expect(vi.mocked(patchShot).mock.calls[1][1]).toMatchObject({
      revision: 2,
      shot_status: 'retake',
    });
    await dropQueued(shotId);
  });

  it('将 PATCH 404 变成可复制、可放弃的可见 tombstone', async () => {
    const subId = 9103;
    const shotId = 91003;
    vi.mocked(listShots).mockResolvedValue({ items: [shot(shotId, subId)] });
    vi.mocked(patchShot).mockRejectedValueOnce(
      new ApiError(404, 'shot not found', 'PATCH /api/shots/91003 → 404'),
    );
    const user = userEvent.setup();
    const writeText = vi.spyOn(navigator.clipboard, 'writeText');
    const view = render(<FieldModePage motherId={1} subId={subId} />);
    await screen.findByText('镜 1');
    await user.click(screen.getByRole('button', { name: '需补拍' }));

    await screen.findByRole('heading', {
      name: '已在其他设备删除的镜头',
    });
    await waitFor(async () => {
      expect(await queuedRows(subId)).toEqual([
        expect.objectContaining({ state: 'orphaned' }),
      ]);
    });

    // Reload against the now-current server list, where the deleted shot no
    // longer exists at all. The local row must remain visible and actionable.
    view.unmount();
    vi.mocked(listShots).mockResolvedValue({ items: [] });
    render(<FieldModePage motherId={1} subId={subId} />);
    await screen.findByRole('heading', {
      name: '已在其他设备删除的镜头',
    });
    expect(screen.getByText('未同步 · 服务端已删除')).toBeInTheDocument();
    expect(screen.getByText('镜头 91003')).toBeInTheDocument();
    expect(screen.getByText(/我写的是：/).parentElement).toHaveTextContent(
      '需补拍',
    );

    await user.click(screen.getByRole('button', { name: '复制本地内容' }));
    await waitFor(() =>
      expect(writeText).toHaveBeenCalledWith(
        expect.stringContaining('本地改动：需补拍'),
      ),
    );
    fireEvent.click(screen.getByRole('button', { name: '放弃我的改动' }));
    await waitFor(() =>
      expect(
        screen.queryByRole('heading', {
          name: '已在其他设备删除的镜头',
        }),
      ).not.toBeInTheDocument(),
    );
    await waitFor(async () => {
      expect(await queuedRows(subId)).toEqual([]);
    });
  });

  it('备注不失焦也会 debounce 落盘，并可在重新挂载后恢复', async () => {
    const subId = 9104;
    const shotId = 91004;
    vi.mocked(listShots).mockResolvedValue({ items: [shot(shotId, subId)] });

    const view = render(<FieldModePage motherId={1} subId={subId} />);
    await screen.findByText('镜 1');
    fireEvent.click(screen.getByRole('button', { name: /现场备注/ }));
    const textarea = screen.getByRole('textbox');
    fireEvent.change(textarea, { target: { value: '没有 blur 也留下来的备注' } });
    expect(textarea).toHaveFocus();

    await screen.findByText('已存到本机', {}, { timeout: 1500 });
    expect(textarea).toHaveFocus();
    expect(patchShot).not.toHaveBeenCalled();
    await waitFor(async () => {
      expect(await queuedRows(subId)).toEqual([
        expect.objectContaining({ field_note: '没有 blur 也留下来的备注' }),
      ]);
    });

    view.unmount();
    render(<FieldModePage motherId={1} subId={subId} />);
    await screen.findByText('没有 blur 也留下来的备注');
    expect(screen.getByText('未同步')).toBeInTheDocument();
    await dropQueued(shotId);
  });

  it('备注在 debounce 内卸载时仍 local-only 落盘且不 PATCH', async () => {
    const subId = 9111;
    const shotId = 91011;
    vi.mocked(listShots).mockResolvedValue({ items: [shot(shotId, subId)] });

    const view = render(<FieldModePage motherId={1} subId={subId} />);
    await screen.findByText('镜 1');
    fireEvent.click(screen.getByRole('button', { name: /现场备注/ }));
    fireEvent.change(screen.getByRole('textbox'), {
      target: { value: '路由切换前最后几个字' },
    });

    // Unmount immediately, before the 300 ms timer has a chance to fire.
    view.unmount();
    await waitFor(async () => {
      expect(await queuedRows(subId)).toEqual([
        expect.objectContaining({ field_note: '路由切换前最后几个字' }),
      ]);
    });
    expect(patchShot).not.toHaveBeenCalled();
    await dropQueued(shotId);
  });

  it('切换子项目时忽略旧 load 的迟到结果，不会误改旧镜头', async () => {
    const oldSubId = 9106;
    const newSubId = 9107;
    const oldShot = shot(91006, oldSubId);
    const newShot = shot(91007, newSubId);
    const oldLoad = deferred<{ items: Shot[] }>();
    const newLoad = deferred<{ items: Shot[] }>();
    vi.mocked(listShots).mockImplementation((requestedSubId) => {
      return requestedSubId === oldSubId ? oldLoad.promise : newLoad.promise;
    });
    vi.mocked(patchShot).mockResolvedValue(
      shot(newShot.id, newSubId, { shot_status: 'retake', revision: 2 }),
    );

    const view = render(<FieldModePage motherId={1} subId={oldSubId} />);
    await waitFor(() => expect(listShots).toHaveBeenCalledWith(oldSubId));
    view.rerender(<FieldModePage motherId={1} subId={newSubId} />);
    await waitFor(() => expect(listShots).toHaveBeenCalledWith(newSubId));

    await act(async () => {
      newLoad.resolve({ items: [newShot] });
      await newLoad.promise;
    });
    expect(await screen.findByText(`镜头 ${newShot.id}`)).toBeInTheDocument();

    await act(async () => {
      oldLoad.resolve({ items: [oldShot] });
      await oldLoad.promise;
    });
    expect(screen.getByText(`镜头 ${newShot.id}`)).toBeInTheDocument();
    expect(screen.queryByText(`镜头 ${oldShot.id}`)).not.toBeInTheDocument();

    await userEvent.click(screen.getByRole('button', { name: '需补拍' }));
    await waitFor(() => expect(patchShot).toHaveBeenCalledTimes(1));
    expect(patchShot).toHaveBeenCalledWith(
      newShot.id,
      expect.objectContaining({ shot_status: 'retake' }),
    );
    await dropQueued(newShot.id);
  });

  it('IndexedDB 队列读取失败时暂停编辑，不把隐藏草稿当空队列', async () => {
    const subId = 9108;
    const shotId = 91008;
    const hidden: QueuedEdit = {
      shotId,
      subId,
      mutationId: 'hidden-draft',
      shot_status: 'done',
      baseRevision: 1,
      editedAt: '2026-08-09T00:00:00Z',
      state: 'pending',
    };
    expect(await putQueued(hidden)).toBe(true);
    fieldStoreControl.failNextRead = true;
    vi.mocked(listShots).mockResolvedValue({ items: [shot(shotId, subId)] });

    render(<FieldModePage motherId={1} subId={subId} />);
    expect(
      await screen.findByText(/无法读取这台手机上的待同步内容/),
    ).toBeInTheDocument();
    expect(screen.getByRole('button', { name: '需补拍' })).toBeDisabled();
    await userEvent.click(screen.getByRole('button', { name: '需补拍' }));
    expect(patchShot).not.toHaveBeenCalled();
    expect(await queuedRows(subId)).toEqual([
      expect.objectContaining({ mutationId: 'hidden-draft' }),
    ]);
    await dropQueued(shotId);
  });

  it('本地 put 失败时保留内存草稿但绝不 PATCH 或 rebase 磁盘旧 mutation', async () => {
    const subId = 9109;
    const shotId = 91009;
    const durable: QueuedEdit = {
      shotId,
      subId,
      mutationId: 'durable-old',
      shot_status: 'done',
      baseRevision: 1,
      editedAt: '2026-08-09T00:00:00Z',
      state: 'pending',
    };
    expect(await putQueued(durable)).toBe(true);
    vi.mocked(listShots).mockResolvedValue({ items: [shot(shotId, subId)] });
    render(<FieldModePage motherId={1} subId={subId} />);
    await screen.findByText('镜 1');

    fieldStoreControl.nextPutResult = false;
    await userEvent.click(screen.getByRole('button', { name: '需补拍' }));
    await screen.findByText(STORAGE_UNAVAILABLE);
    // A blur/repeat of the same in-memory value must not opportunistically send
    // the unsaved mutation either.
    await userEvent.click(screen.getByRole('button', { name: '需补拍' }));
    await userEvent.click(screen.getByRole('button', { name: '同步' }));
    await screen.findByText(/同步完成：成功 0 条，失败 1 条/);
    expect(patchShot).not.toHaveBeenCalled();
    expect(await queuedRows(subId)).toEqual([
      expect.objectContaining({
        mutationId: 'durable-old',
        shot_status: 'done',
        baseRevision: 1,
      }),
    ]);
    await dropQueued(shotId);
  });

  it('旧 push 排队期间新 put 失败，迟到的 push 也不能发送未落盘 mutation', async () => {
    const subId = 9110;
    const shotId = 91010;
    const firstPatch = deferred<Shot>();
    vi.mocked(listShots).mockResolvedValue({ items: [shot(shotId, subId)] });
    vi.mocked(patchShot)
      .mockImplementationOnce(() => firstPatch.promise)
      .mockResolvedValue(
        shot(shotId, subId, { shot_status: 'retake', revision: 3 }),
      );
    render(<FieldModePage motherId={1} subId={subId} />);
    await screen.findByText('镜 1');

    // Q0 is durable and its PATCH is in flight.
    await userEvent.click(screen.getByRole('button', { name: '完成' }));
    await waitFor(() => expect(patchShot).toHaveBeenCalledTimes(1));
    // Queue a second opportunistic push behind Q0. It will re-read queueRef
    // only after Q0 finishes.
    await userEvent.click(screen.getByRole('button', { name: '完成' }));

    // Q1 replaces memory but fails to replace Q0 in IndexedDB.
    fieldStoreControl.nextPutResult = false;
    await userEvent.click(screen.getByRole('button', { name: '需补拍' }));
    await screen.findByText(STORAGE_UNAVAILABLE);

    await act(async () => {
      firstPatch.resolve(
        shot(shotId, subId, { shot_status: 'done', revision: 2 }),
      );
      await firstPatch.promise;
    });

    // Explicit sync queues behind the already-enqueued push and gives us an
    // observable point where the whole chain has drained.
    await userEvent.click(screen.getByRole('button', { name: '同步' }));
    await screen.findByText(/同步完成：成功 0 条，失败 1 条/);
    expect(patchShot).toHaveBeenCalledTimes(1);
    await dropQueued(shotId);
  });
});
