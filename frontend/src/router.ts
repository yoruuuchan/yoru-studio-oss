// Hand-rolled hash router — zero dependencies on purpose (npm install is
// off-limits on this machine). The URL fragment is the single source of
// truth for navigation:
//
//   #/overview              → { tab: 'overview' }
//   #/projects              → { tab: 'projects' }
//   #/projects/3            → { tab: 'projects', motherId: 3 }
//   #/projects/3/graph      → …plus { projectView: 'graph' }
//   #/projects/3/subs/7     → { tab: 'projects', motherId: 3, subId: 7 }
//   #/projects/3/subs/7/field → …plus { fieldMode: true }
//   #/schedule #/settings — flat, no sub-paths.
//
// One standalone route sits outside the four-tab shell:
//
//   #/sub/7/storyboard/print → { print: 'storyboard', subId: 7 }
//
// It exists so Ctrl+P has a whole-page target with no tab bar or sidenav —
// see StoryboardPrintPage. The router recognises it as a valid route (so
// useRoute() does not canonicalize it away), but AppShell never mounts on
// it; App.tsx routes it to the standalone page directly.
//
// An empty hash or unknown route is canonicalized to #/overview via
// location.replace (no history entry left behind). A malformed id segment
// ("abc", "0", "-1") drops itself and everything after it, degrading to
// the nearest valid level — #/projects/abc renders the projects list.

import { useEffect, useSyncExternalStore } from 'react';

export type TabKey = 'overview' | 'projects' | 'schedule' | 'settings';

export interface Route {
  tab: TabKey;
  motherId?: number;
  subId?: number;
  projectView?: 'graph';
  // 现场模式 (PRD 7.2) is a fourth segment on the sub-project path, not a tab:
  // it belongs to one sub-project, and a TabKey of its own would put it in the
  // tab bar.
  fieldMode?: true;
}

// Standalone routes rendered outside AppShell. Currently just the storyboard
// print view (spec v0.8 §4). Kept as its own type so callers that care about
// tabs cannot accidentally receive a print route from useRoute().
export interface PrintRoute {
  print: 'storyboard';
  subId: number;
}

const TAB_KEYS = ['overview', 'projects', 'schedule', 'settings'] as const;

function isTab(value: string): value is TabKey {
  return (TAB_KEYS as readonly string[]).includes(value);
}

// Canonical positive integer only — rejects "0", "-1", "3.5", "03", "1e2".
function parseId(segment: string | undefined): number | undefined {
  return segment !== undefined && /^[1-9]\d*$/.test(segment)
    ? Number(segment)
    : undefined;
}

// Core parser. Returns null when the tab segment is missing or unknown —
// useRoute turns that into a location.replace to #/overview, while
// parseHash falls back to overview without touching the URL.
function tryParseHash(hash: string): Route | null {
  const segments = hash.replace(/^#\/?/, '').split('/');
  const tab = segments[0] ?? '';
  if (!isTab(tab)) return null;
  // Only /projects has drill-down levels; extra segments on flat tabs are
  // ignored the same way malformed id segments are.
  if (tab !== 'projects') return { tab };
  const motherId = parseId(segments[1]);
  if (motherId === undefined) return { tab };
  if (segments[2] === 'graph') return { tab, motherId, projectView: 'graph' };
  if (segments[2] !== 'subs') return { tab, motherId };
  const subId = parseId(segments[3]);
  if (subId === undefined) return { tab, motherId };
  // Same degradation rule parseId follows: an unrecognized fourth segment
  // drops itself rather than 404ing, so #/…/subs/7/typo is the sub page.
  if (segments[4] === 'field') return { tab, motherId, subId, fieldMode: true };
  return { tab, motherId, subId };
}

// Parse the standalone-page routes. Kept separate from tryParseHash so
// useRoute() never accidentally returns a PrintRoute where callers expect a
// tab-based one — every current consumer of useRoute reads route.tab, and a
// print route has none.
function tryParsePrintRoute(hash: string): PrintRoute | null {
  const segments = hash.replace(/^#\/?/, '').split('/');
  if (
    segments[0] !== 'sub' ||
    segments[2] !== 'storyboard' ||
    segments[3] !== 'print'
  ) {
    return null;
  }
  const subId = parseId(segments[1]);
  return subId === undefined ? null : { print: 'storyboard', subId };
}

export function parseHash(hash: string = window.location.hash): Route {
  return tryParseHash(hash) ?? { tab: 'overview' };
}

export function parsePrintRoute(
  hash: string = window.location.hash,
): PrintRoute | null {
  return tryParsePrintRoute(hash);
}

export function storyboardPrintHash(subId: number): string {
  return `#/sub/${subId}/storyboard/print`;
}

function buildHash(route: Route): string {
  if (route.tab !== 'projects' || route.motherId === undefined) {
    return `#/${route.tab}`;
  }
  if (route.projectView === 'graph') {
    return `#/projects/${route.motherId}/graph`;
  }
  if (route.subId === undefined) return `#/projects/${route.motherId}`;
  const sub = `#/projects/${route.motherId}/subs/${route.subId}`;
  return route.fieldMode ? `${sub}/field` : sub;
}

// Push-navigate: assigning location.hash adds a history entry, so the
// browser back button walks between tabs. Accepts a Route object or a raw
// hash string like '#/projects/3'. Navigating to the current hash is a
// browser-level no-op (no entry, no hashchange).
export function navigate(target: Route | string): void {
  window.location.hash = typeof target === 'string' ? target : buildHash(target);
}

function subscribe(onStoreChange: () => void): () => void {
  window.addEventListener('hashchange', onStoreChange);
  return () => window.removeEventListener('hashchange', onStoreChange);
}

// useSyncExternalStore needs a stable snapshot reference between store
// changes (a fresh object every call would loop the render), so cache the
// parsed route keyed by the raw hash string.
let cachedHash: string | null = null;
let cachedRoute: Route = { tab: 'overview' };

function getSnapshot(): Route {
  const hash = window.location.hash;
  if (hash !== cachedHash) {
    cachedHash = hash;
    cachedRoute = parseHash(hash);
  }
  return cachedRoute;
}

// Current route, re-rendering the caller on every hashchange. Also
// canonicalizes bad URLs after render: empty hash or unknown tab →
// location.replace('#/overview'), so a broken hash never becomes a
// history entry the back button could land on. Print routes are valid too
// (they resolve outside AppShell), so canonicalization skips them — a
// print URL should stay a print URL even when AppShell happens to render
// in the transition frame between App.tsx picking the standalone page.
export function useRoute(): Route {
  const route = useSyncExternalStore(subscribe, getSnapshot);
  useEffect(() => {
    const hash = window.location.hash;
    if (
      tryParseHash(hash) === null &&
      tryParsePrintRoute(hash) === null
    ) {
      window.location.replace('#/overview');
    }
  });
  return route;
}

// Subscribe to hashchange without decoding the URL. App.tsx uses it to
// re-render when the fragment moves between a print URL and a tab URL, so
// AppShell mounts/unmounts around the standalone page correctly.
export function useHash(): string {
  return useSyncExternalStore(subscribe, () => window.location.hash);
}
