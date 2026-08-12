// A one-line load-error banner with an inline 重试 button. Reads exactly like
// the plain <p className="composer-error"> it replaces, plus a small retry
// affordance so a transient failure doesn't force a full-page refresh.
// Callers already own a reload() — this component simply gives it a target.

import { RotateCw } from 'lucide-react';

interface Props {
  message: string;
  onRetry: () => void;
  // Suppress the button while the parent is already busy (avoids double
  // triggers when a mutation is in flight against the same block).
  busy?: boolean;
}

function LoadErrorRetry({ message, onRetry, busy = false }: Props) {
  return (
    <div className="load-error" role="alert">
      <span className="load-error-msg">{message}</span>
      <button
        type="button"
        className="btn ghost sm load-error-retry"
        onClick={onRetry}
        disabled={busy}
      >
        <RotateCw aria-hidden="true" />
        重试
      </button>
    </div>
  );
}

export default LoadErrorRetry;
