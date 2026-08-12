import { useEffect } from 'react';
import type { ReactNode } from 'react';

// Modal in the console vocabulary: a bottom sheet on mobile (slides up,
// rounded top corners, drag handle) and a centered pop surface on desktop
// (>=980px). Surface is bg-elevated + shadow-pop; content scrolls inside.
// Escape and a scrim tap both close.
interface ModalProps {
  title: string;
  onClose: () => void;
  children: ReactNode;
  // Optional surface variant, e.g. "modal-wide" for the image viewer.
  className?: string;
}

function Modal({ title, onClose, children, className }: ModalProps) {
  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if (event.key === 'Escape') onClose();
    };
    window.addEventListener('keydown', onKey);
    // Lock the page scroll while the sheet is up.
    const previous = document.body.style.overflow;
    document.body.style.overflow = 'hidden';
    return () => {
      window.removeEventListener('keydown', onKey);
      document.body.style.overflow = previous;
    };
  }, [onClose]);

  return (
    <div className="modal-scrim" onClick={onClose}>
      <div
        className={`modal${className ? ` ${className}` : ''}`}
        role="dialog"
        aria-modal="true"
        aria-label={title}
        onClick={(event) => event.stopPropagation()}
      >
        <div className="modal-handle" aria-hidden="true" />
        <h3 className="modal-title">{title}</h3>
        {children}
      </div>
    </div>
  );
}

// Selectable option row — README selected state: keep the surface flat,
// add a subtle inset + 1.5px primary stroke + a small primary indicator.
// Never a tinted background.
interface OptionRowProps {
  selected: boolean;
  onSelect: () => void;
  label: string;
  hint?: string;
  disabled?: boolean;
}

export function OptionRow({ selected, onSelect, label, hint, disabled }: OptionRowProps) {
  return (
    <button
      type="button"
      className={`option-row${selected ? ' selected' : ''}`}
      onClick={onSelect}
      disabled={disabled}
      aria-pressed={selected}
    >
      <span className={`option-dot${selected ? ' show' : ''}`} aria-hidden="true" />
      <span className="option-label">{label}</span>
      {hint && <span className="option-hint">{hint}</span>}
    </button>
  );
}

export default Modal;
