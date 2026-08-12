import { useEffect, useState } from 'react';
import { fetchMe } from './api';
import type { MeResponse } from './api';
import { isNetworkFailure } from './errors';
import { listInbox } from './inboxApi';
import { fetchOverview, listNotifications } from './scheduleApi';
import { clear as clearPrefetch, prime as primePrefetch } from './prefetch';
import { parseHash, parsePrintRoute, useHash } from './router';
import LoginPage from './LoginPage';
import AppShell from './AppShell';
import StoryboardPrintPage from './StoryboardPrintPage';

type SessionState =
  | { kind: 'loading' }
  | { kind: 'error'; message: string }
  // Reopened on 现场模式 with no signal. The session probe cannot answer, and
  // the page below it does not need it to draw.
  | { kind: 'offline-field' }
  | { kind: 'anonymous' }
  | { kind: 'authenticated'; me: MeResponse };

function App() {
  const [state, setState] = useState<SessionState>({ kind: 'loading' });
  // The standalone print page lives outside AppShell (spec v0.8 §4). Subscribe
  // to hashchange so App.tsx re-renders when the fragment moves in or out of
  // the print URL, otherwise a back button from the print view would leave the
  // browser on the print URL while React kept rendering AppShell.
  const hash = useHash();
  const printRoute = parsePrintRoute(hash);

  useEffect(() => {
    let cancelled = false;
    // Before: session probe → shell mount → block effects each fire their own
    // fetch, three sequential authenticated round-trips over ~700ms of TTFB.
    // Now: the probe and the landing-page data fire in the same tick, so the
    // blocks pick up an in-flight promise on mount instead of starting from
    // zero. Only for Overview — that is the default and where an empty /
    // unknown hash canonicalizes, so it is the near-universal cold-load
    // destination. Other tabs land into a normal fetch, no worse than before.
    const meP = fetchMe();
    const initialTab = parseHash().tab;
    if (initialTab === 'overview') {
      primePrefetch('inbox:pending', listInbox('pending'));
      primePrefetch('upnext:overview', fetchOverview());
      primePrefetch('upnext:notifications', listNotifications({ unread: true }));
    }
    (async () => {
      try {
        const me = await meP;
        if (cancelled) return;
        if (!me) {
          // Session probe came back anonymous, which means the prefetches
          // above (fired before we knew) landed as 401s. Drop them so a
          // successful login below falls back to a fresh fetch instead of
          // consuming a stale 401 into the inbox / up-next blocks.
          clearPrefetch();
          setState({ kind: 'anonymous' });
        } else {
          setState({ kind: 'authenticated', me });
        }
      } catch (err) {
        if (cancelled) return;
        // PRD 7.2: 已加载的分镜清单断网后可继续查看. That promise is void if the
        // session probe stops the app at the door, which is exactly what a
        // reopened tab in airplane mode hits — so on the 现场模式 route alone a
        // network failure falls through to the shell and the page renders from
        // its local snapshot. Every other route still stops here, per 评估 Q11:
        // 其余页面在线要求，断网明确报错. Note the two conditions: only a
        // status-0 failure, and only this route. A 401/500 still stops.
        if (isNetworkFailure(err) && parseHash().fieldMode) {
          // The prefetches (if any) are unusable offline; discard them so a
          // later online reload starts clean rather than consuming failed
          // slots.
          clearPrefetch();
          setState({ kind: 'offline-field' });
          return;
        }
        clearPrefetch();
        const message = err instanceof Error ? err.message : String(err);
        setState({ kind: 'error', message });
      }
    })();
    return () => {
      cancelled = true;
    };
  }, []);

  if (state.kind === 'loading') {
    return (
      <div className="page-center">
        <p className="muted">正在唤醒执行台…</p>
      </div>
    );
  }

  if (state.kind === 'error') {
    return (
      <div className="page-center">
        <div className="card">
          <h1 className="brand">Yoru 创作执行台</h1>
          <p className="error">无法连接到后端服务</p>
          <p className="muted small">{state.message}</p>
          <button className="btn" onClick={() => window.location.reload()}>重新连接</button>
        </div>
      </div>
    );
  }

  if (state.kind === 'offline-field') {
    return <AppShell onLoggedOut={() => setState({ kind: 'anonymous' })} />;
  }

  if (state.kind === 'anonymous') {
    return <LoginPage onLoggedIn={(me) => setState({ kind: 'authenticated', me })} />;
  }

  // Authenticated. The print URL takes precedence over the tab shell: it is
  // the whole point of the route — nothing chrome-like should sit above the
  // sheet Ctrl+P will render.
  if (printRoute !== null) {
    return <StoryboardPrintPage subId={printRoute.subId} />;
  }

  return <AppShell onLoggedOut={() => setState({ kind: 'anonymous' })} />;
}

export default App;
