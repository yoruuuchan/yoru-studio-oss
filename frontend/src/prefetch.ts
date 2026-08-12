// One-shot cross-component handoff for the "first-screen" API calls that
// App.tsx starts in parallel with the session probe.
//
// Waterfall this fixes:
//   before → HTML → session probe (/api/auth/me, ~1 RTT) → mount shell →
//            block-level effects each fire their fetch (~1 RTT) → paint.
//   after  → HTML → session probe fires AND landing-page fetches fire in
//            the same tick → mount shell → blocks consume the in-flight
//            promises instead of starting a fresh one → paint one RTT
//            earlier for the most-common cold-load route (Overview).
//
// Design constraints:
//   - Not a cache. Once consumed the slot is cleared, so switching views
//     or re-mounting the same block issues a fresh request; this file
//     never returns a stale answer to a later navigation.
//   - Not a store either. Values do not persist across page loads.
//   - Errors are folded into a settled tag so an in-flight promise that
//     nobody consumes (e.g. the shell decided to show the login page
//     instead) never surfaces as an unhandled rejection. The consumer
//     sees the same success/failure shape as a normal fetch.
//   - `clear()` runs when we know the primed requests were pointless
//     (session probe came back anonymous), so a later successful login
//     falls back to a plain fetch instead of consuming 401 leftovers.

export type Settled<T> =
  | { ok: true; data: T }
  | { ok: false; error: unknown };

function settle<T>(promise: Promise<T>): Promise<Settled<T>> {
  return promise.then(
    (data) => ({ ok: true as const, data }),
    (error) => ({ ok: false as const, error }),
  );
}

const slots = new Map<string, Promise<Settled<unknown>>>();

export function prime<T>(key: string, promise: Promise<T>): void {
  slots.set(key, settle(promise));
}

export function consume<T>(key: string): Promise<Settled<T>> | null {
  const slot = slots.get(key);
  if (slot === undefined) return null;
  slots.delete(key);
  return slot as Promise<Settled<T>>;
}

export function clear(): void {
  slots.clear();
}
