// Theme state: `akari` (light) or `yoru` (dark).
//
// Without a stored preference we track the OS via prefers-color-scheme; the
// first time the user clicks the toggle we pin the choice in localStorage
// and stop listening to the OS. React components subscribe through
// `useTheme()` — the store lives outside React so `initTheme()` can run
// before mount (avoids a first-paint flash from a wrong theme).

const KEY = 'studio-theme';

export type Theme = 'akari' | 'yoru';

const listeners = new Set<(t: Theme) => void>();
let current: Theme = 'akari';
let initialized = false;

function readStored(): Theme | null {
  try {
    const v = localStorage.getItem(KEY);
    if (v === 'akari' || v === 'yoru') return v;
  } catch {
    // Some sandboxes throw on localStorage access — behave as if unset.
  }
  return null;
}

function writeStored(t: Theme): void {
  try {
    localStorage.setItem(KEY, t);
  } catch {
    // Storage unavailable; the in-memory `current` still drives this session.
  }
}

function systemTheme(): Theme {
  if (typeof window === 'undefined' || !window.matchMedia) return 'akari';
  return window.matchMedia('(prefers-color-scheme: dark)').matches ? 'yoru' : 'akari';
}

// Apply the theme to the DOM. `animate` gates the transition class so the
// initial paint and silent OS follow-along don't cross-fade — only explicit
// user toggles do.
function apply(t: Theme, animate: boolean): void {
  if (typeof document === 'undefined') return;
  const html = document.documentElement;
  if (animate) {
    html.classList.add('theme-transitioning');
    window.setTimeout(() => html.classList.remove('theme-transitioning'), 320);
  }
  html.dataset.theme = t;
}

function notify(t: Theme): void {
  listeners.forEach((fn) => fn(t));
}

export function initTheme(): void {
  if (initialized) return;
  initialized = true;

  const stored = readStored();
  if (stored) {
    current = stored;
    apply(stored, false);
    return;
  }

  current = systemTheme();
  apply(current, false);

  if (typeof window !== 'undefined' && window.matchMedia) {
    const media = window.matchMedia('(prefers-color-scheme: dark)');
    const onChange = () => {
      // If the user has since made an explicit choice, stop following the OS.
      if (readStored()) return;
      const next = systemTheme();
      if (next === current) return;
      current = next;
      apply(next, false);
      notify(next);
    };
    media.addEventListener('change', onChange);
  }
}

export function getTheme(): Theme {
  return current;
}

export function setTheme(t: Theme): void {
  writeStored(t);
  if (t === current) return;
  current = t;
  apply(t, true);
  notify(t);
}

export function toggleTheme(): Theme {
  const next: Theme = current === 'akari' ? 'yoru' : 'akari';
  setTheme(next);
  return next;
}

export function subscribeTheme(fn: (t: Theme) => void): () => void {
  listeners.add(fn);
  return () => {
    listeners.delete(fn);
  };
}
