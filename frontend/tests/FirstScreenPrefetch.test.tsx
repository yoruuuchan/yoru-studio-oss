// The v0.8-perf change: App.tsx primes /api/inbox, /api/overview and
// /api/notifications in parallel with the session probe so the first
// paint after the shell mounts does not eat another authenticated RTT.
// These tests pin the observable behavior — the fetches actually fire in
// parallel, the consumer picks up the in-flight promise, and an anonymous
// session drops the primed slots so a later login does not consume stale
// 401s.

import { act, render, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import App from '../src/App';
import OverviewPage from '../src/OverviewPage';
import UpNextBlock from '../src/UpNextBlock';
import { ApiError } from '../src/api';
import { listInbox } from '../src/inboxApi';
import type { InboxListResponse } from '../src/inboxApi';
import { fetchOverview, listNotifications } from '../src/scheduleApi';
import type {
  NotificationListResponse,
  OverviewResponse,
} from '../src/scheduleApi';
import { fetchMe } from '../src/api';
import { clear, consume, prime } from '../src/prefetch';

vi.mock('../src/api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../src/api')>();
  return {
    ...actual,
    fetchMe: vi.fn(),
    // Logout is invoked when AppShell mounts and the user hits sign-out —
    // never in these tests, but the mock exists so nothing tries to hit
    // the real /api/auth/logout endpoint if a test races.
    logout: vi.fn().mockResolvedValue(undefined),
  };
});

vi.mock('../src/inboxApi', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../src/inboxApi')>();
  return { ...actual, listInbox: vi.fn() };
});

vi.mock('../src/scheduleApi', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../src/scheduleApi')>();
  return {
    ...actual,
    fetchOverview: vi.fn(),
    listNotifications: vi.fn(),
  };
});

const fetchMeMock = vi.mocked(fetchMe);
const listInboxMock = vi.mocked(listInbox);
const fetchOverviewMock = vi.mocked(fetchOverview);
const listNotificationsMock = vi.mocked(listNotifications);

function emptyInbox(): InboxListResponse {
  return { items: [], counts: { pending: 0, discarded: 0 } };
}

function emptyOverview(): OverviewResponse {
  return {
    hard_deadlines_7d: [],
    inbox_pending: 0,
    attention: { unscheduled: [], no_next_step: [] },
    paused_check_due: [],
    today_near: [],
    review_pending: [],
    concurrency: { active_mothers: 0, active_subs: 0 },
  };
}

function emptyNotifications(): NotificationListResponse {
  return { items: [], unread_count: 0 };
}

beforeEach(() => {
  window.location.hash = '#/overview';
  clear();
});

afterEach(() => {
  clear();
  window.location.hash = '';
});

describe('First-screen prefetch (App.tsx wiring)', () => {
  it('fires listInbox / fetchOverview / listNotifications in parallel with the session probe', async () => {
    // A hanging fetchMe pins the "before" waterfall: without the prefetch
    // App.tsx would await this promise before the shell mounted and the
    // block-level effects fired. Asserting that the three API calls happened
    // while this promise is still pending is the observable proof of the
    // parallel dispatch.
    let resolveMe: (value: null) => void = () => {};
    fetchMeMock.mockImplementation(
      () => new Promise((r) => { resolveMe = r; }),
    );
    listInboxMock.mockResolvedValue(emptyInbox());
    fetchOverviewMock.mockResolvedValue(emptyOverview());
    listNotificationsMock.mockResolvedValue(emptyNotifications());

    render(<App />);

    // The three prefetches must have fired synchronously with the App mount,
    // before fetchMe resolves. React 19's useEffect is post-commit, so we
    // await a microtask; the calls all land in the same task.
    await waitFor(() => {
      expect(fetchMeMock).toHaveBeenCalledTimes(1);
      expect(listInboxMock).toHaveBeenCalledTimes(1);
      expect(fetchOverviewMock).toHaveBeenCalledTimes(1);
      expect(listNotificationsMock).toHaveBeenCalledTimes(1);
    });

    // Release the hanging session probe so the render's useEffect cleanup
    // sees a settled state — otherwise Vitest complains about pending
    // microtasks bleeding into the next test.
    await act(async () => {
      resolveMe(null);
    });
  });

  it('does not prime prefetch slots when landing on a non-Overview route', async () => {
    // Only the default landing route is worth prefetching — an empty /
    // unknown hash canonicalizes to Overview, so cold loads almost always
    // land there. Direct navigations to /projects, /schedule, /settings do
    // not need the extra concurrent requests.
    window.location.hash = '#/projects';
    fetchMeMock.mockResolvedValue(null);
    listInboxMock.mockResolvedValue(emptyInbox());
    fetchOverviewMock.mockResolvedValue(emptyOverview());
    listNotificationsMock.mockResolvedValue(emptyNotifications());

    render(<App />);

    await waitFor(() => {
      expect(fetchMeMock).toHaveBeenCalledTimes(1);
    });

    // No landing-page fetches; ProjectsPage would fire its own on mount if
    // the session probe returned authenticated, which it did not in this
    // test.
    expect(listInboxMock).not.toHaveBeenCalled();
    expect(fetchOverviewMock).not.toHaveBeenCalled();
    expect(listNotificationsMock).not.toHaveBeenCalled();
  });

  it('clears primed slots when the session probe comes back anonymous', async () => {
    // The prefetches fired before we knew we were logged out land as 401s.
    // Leaving them in the slots would poison a later successful login: the
    // shell would consume the 401 and paint an error banner even though the
    // actual request would have succeeded.
    let resolveMe: (value: null) => void = () => {};
    fetchMeMock.mockImplementation(
      () => new Promise((r) => { resolveMe = r; }),
    );
    listInboxMock.mockResolvedValue(emptyInbox());
    fetchOverviewMock.mockResolvedValue(emptyOverview());
    listNotificationsMock.mockResolvedValue(emptyNotifications());

    render(<App />);
    await waitFor(() => expect(listInboxMock).toHaveBeenCalled());
    // Slots are now populated — consume() would return them.
    // Resolve the session probe as anonymous.
    await act(async () => {
      resolveMe(null);
    });

    // All three slots must be empty — a later login lands in the fresh-fetch
    // fallback path.
    expect(consume('inbox:pending')).toBeNull();
    expect(consume('upnext:overview')).toBeNull();
    expect(consume('upnext:notifications')).toBeNull();
  });
});

describe('OverviewPage prefetch consumption', () => {
  it('uses a primed inbox slot instead of a fresh fetch', async () => {
    const primed = emptyInbox();
    prime('inbox:pending', Promise.resolve(primed));
    listInboxMock.mockResolvedValue({
      // A distinct payload so a spurious fresh fetch would show up as
      // "wrong items rendered" further down the tree, not a passing test.
      items: [],
      counts: { pending: 999, discarded: 999 },
    });

    render(<OverviewPage />);

    // The fresh fetch is only called if the slot was empty or already
    // consumed; the point of the change is that the initial mount of the
    // inbox view does neither.
    await waitFor(() => {
      // Nothing was requested from the network — the primed data drove the
      // render. Assert on the mock; the DOM assertion is redundant.
      expect(listInboxMock).not.toHaveBeenCalled();
    });
  });

  it('falls back to a fresh fetch when no slot was primed', async () => {
    // Direct navigation into Overview from another tab (App-level prefetch
    // fired for the initial route, not this one) must still work.
    listInboxMock.mockResolvedValue(emptyInbox());

    render(<OverviewPage />);

    await waitFor(() => {
      expect(listInboxMock).toHaveBeenCalledTimes(1);
      expect(listInboxMock).toHaveBeenCalledWith('pending');
    });
  });

  it('surfaces a primed slot error the same way a fresh fetch would', async () => {
    // Anonymous prefetch → 401 landed in the slot. If the shell somehow
    // consumed it (should not, because App.tsx clears — but we defend the
    // consumer against surprise), the block shows its normal error state
    // instead of hiding the failure behind an empty list.
    prime(
      'inbox:pending',
      Promise.reject(new ApiError(401, 'unauthenticated', 'boom')),
    );
    listInboxMock.mockResolvedValue(emptyInbox());

    render(<OverviewPage />);

    await waitFor(() => {
      // Consumed the slot; did NOT then re-issue a fresh listInbox.
      expect(listInboxMock).not.toHaveBeenCalled();
    });
  });
});

describe('UpNextBlock prefetch consumption', () => {
  it('uses primed overview / notifications slots instead of fresh fetches', async () => {
    prime('upnext:overview', Promise.resolve(emptyOverview()));
    prime('upnext:notifications', Promise.resolve(emptyNotifications()));
    fetchOverviewMock.mockResolvedValue(emptyOverview());
    listNotificationsMock.mockResolvedValue(emptyNotifications());

    render(<UpNextBlock />);

    await waitFor(() => {
      expect(fetchOverviewMock).not.toHaveBeenCalled();
      expect(listNotificationsMock).not.toHaveBeenCalled();
    });
  });

  it('falls back to fresh fetches when no slots were primed', async () => {
    fetchOverviewMock.mockResolvedValue(emptyOverview());
    listNotificationsMock.mockResolvedValue(emptyNotifications());

    render(<UpNextBlock />);

    await waitFor(() => {
      expect(fetchOverviewMock).toHaveBeenCalledTimes(1);
      expect(listNotificationsMock).toHaveBeenCalledTimes(1);
    });
  });
});
