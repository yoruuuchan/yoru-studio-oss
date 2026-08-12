import { useState } from 'react';
import type { FormEvent } from 'react';
import Modal, { OptionRow } from './Modal';
import { describeError } from './errors';
import { convertInboxItem } from './projectsApi';
import type { Category, ProjectDetail } from './projectsApi';
import { CATEGORY_LABELS, OFFICIAL_CATEGORIES } from './labels';

// 「转项目」— a pending inbox item becomes a mother project (PRD 9.1).
// Name is prefilled from the item title; the category must be one of the
// three official ones. On success the parent navigates to the new detail.
interface ConvertDialogProps {
  itemId: number;
  initialName: string;
  onClose: () => void;
  onDone: (mother: ProjectDetail) => void;
}

function ConvertDialog({ itemId, initialName, onClose, onDone }: ConvertDialogProps) {
  const [name, setName] = useState(initialName);
  const [category, setCategory] = useState<Category | null>(null);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const canSubmit = !submitting && name.trim().length > 0 && category !== null;

  async function onSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!canSubmit || category === null) return;
    setSubmitting(true);
    setError(null);
    try {
      const { mother_project } = await convertInboxItem(itemId, {
        category,
        name: name.trim(),
      });
      onDone(mother_project);
    } catch (err) {
      setError(describeError(err, '转化失败'));
      setSubmitting(false);
    }
  }

  return (
    <Modal title="转为项目" onClose={onClose}>
      <form className="dialog-form" onSubmit={onSubmit}>
        <div className="field">
          <label className="field-label" htmlFor="cv-name">
            项目名称
          </label>
          <input
            id="cv-name"
            type="text"
            className="input"
            value={name}
            onChange={(e) => setName(e.target.value)}
            maxLength={500}
            autoComplete="off"
            disabled={submitting}
          />
        </div>

        <div className="field">
          <span className="field-label">项目分类</span>
          <div className="option-list">
            {OFFICIAL_CATEGORIES.map((c) => (
              <OptionRow
                key={c}
                selected={category === c}
                onSelect={() => setCategory(c)}
                label={CATEGORY_LABELS[c]}
                disabled={submitting}
              />
            ))}
          </div>
        </div>

        {error && <p className="composer-error">{error}</p>}

        <div className="modal-actions">
          <button
            type="button"
            className="btn ghost"
            onClick={onClose}
            disabled={submitting}
          >
            取消
          </button>
          <button type="submit" className="btn" disabled={!canSubmit}>
            {submitting ? '转化中' : '转为项目'}
          </button>
        </div>
      </form>
    </Modal>
  );
}

export default ConvertDialog;
