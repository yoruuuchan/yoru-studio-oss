import { useCallback, useEffect, useState } from 'react';
import type { FormEvent } from 'react';
import { Plus, Zap } from 'lucide-react';
import { navigate } from './router';
import { describeError } from './errors';
import LoadErrorRetry from './LoadErrorRetry';
import Modal, { OptionRow } from './Modal';
import FastTrackDialog from './FastTrackDialog';
import { createProject, listProjects } from './projectsApi';
import type {
  Category,
  MotherLifecycle,
  ProjectCreatePayload,
  ProjectDetail,
  ProjectListItem,
  ProjectListResponse,
} from './projectsApi';
import {
  CATEGORY_LABELS,
  CONTENT_COLUMN_LABELS,
  CONTENT_COLUMN_OPTIONS,
  MOTHER_CREATE_DEFS,
  MOTHER_DOT_VARS,
  MOTHER_LIFECYCLE_LABELS,
  OFFICIAL_CATEGORIES,
} from './labels';
import { timeAgo } from './timeAgo';

type Filter = 'all' | MotherLifecycle | 'unclassified';

// Chip order is fixed by the spec: 全部 / 推进中 / 待整理 / 待分类 / 暂停 /
// 已结束 / 已归档. 待分类 filters by category, the rest by lifecycle.
const FILTERS: { key: Filter; label: string }[] = [
  { key: 'all', label: '全部' },
  { key: 'active', label: '推进中' },
  { key: 'unsorted', label: '待整理' },
  { key: 'unclassified', label: '待分类' },
  { key: 'paused', label: '暂停' },
  { key: 'ended', label: '已结束' },
  { key: 'archived', label: '已归档' },
];

function ProjectsPage() {
  const [filter, setFilter] = useState<Filter>('all');
  const [data, setData] = useState<ProjectListResponse | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [dialog, setDialog] = useState<'new' | 'fast' | null>(null);

  const reload = useCallback(async () => {
    try {
      const params =
        filter === 'all'
          ? undefined
          : filter === 'unclassified'
            ? { category: 'unclassified' as const }
            : { lifecycle: filter };
      const resp = await listProjects(params);
      setData(resp);
      setError(null);
    } catch (err) {
      setError(describeError(err, '读取失败'));
    }
  }, [filter]);

  // Keep the previous list on screen while a filter switch loads — counts
  // are full-scope, so the chips never flicker.
  useEffect(() => {
    void reload();
  }, [reload]);

  const counts = data?.counts ?? null;
  function chipCount(key: Filter): number | null {
    if (counts === null) return null;
    if (key === 'all') {
      return (
        counts.unsorted + counts.active + counts.paused + counts.ended + counts.archived
      );
    }
    if (key === 'unclassified') return counts.unclassified;
    return counts[key];
  }

  return (
    <>
      <header className="page-head">
        <div className="page-head-text">
          <p className="eyebrow">projects · 项目</p>
          {data && (
            <p className="page-sub">
              推进中母项目 {data.concurrency.active_mothers} · 活跃子项目{' '}
              {data.concurrency.active_subs}
            </p>
          )}
        </div>
        <div className="page-head-actions">
          <button type="button" className="btn ghost" onClick={() => setDialog('fast')}>
            <Zap aria-hidden="true" />
            快速创建
          </button>
          <button type="button" className="btn" onClick={() => setDialog('new')}>
            <Plus aria-hidden="true" />
            新建项目
          </button>
        </div>
      </header>

      <div className="chip-row chip-row-fill">
        {FILTERS.map(({ key, label }) => {
          const n = chipCount(key);
          return (
            <button
              key={key}
              type="button"
              className={`filter-chip${filter === key ? ' on' : ''}`}
              aria-pressed={filter === key}
              onClick={() => setFilter(key)}
            >
              {label}
              {n !== null && <span className="filter-chip-count">{n}</span>}
            </button>
          );
        })}
      </div>

      {error && (
        <LoadErrorRetry message={error} onRetry={() => void reload()} />
      )}

      {data === null ? (
        !error && <p className="block-loading">读取中</p>
      ) : data.items.length === 0 ? (
        <div className="empty-page">
          {filter === 'all'
            ? '还没有项目——从收件箱转一个，或点右上角新建。'
            : '这个筛选下还没有项目。'}
        </div>
      ) : (
        <div className="project-list">
          {data.items.map((p) => (
            <ProjectCard key={p.id} project={p} />
          ))}
        </div>
      )}

      {dialog === 'new' && (
        <NewProjectDialog
          onClose={() => setDialog(null)}
          onCreated={(detail) => navigate(`#/projects/${detail.id}`)}
        />
      )}
      {dialog === 'fast' && (
        <FastTrackDialog
          mode="standalone"
          onClose={() => {
            setDialog(null);
            void reload();
          }}
          onDone={(result, continued) => {
            if (continued) {
              void reload();
            } else {
              navigate(
                `#/projects/${result.mother_project.id}/subs/${result.sub_project.id}`,
              );
            }
          }}
        />
      )}
    </>
  );
}

/* ---------------- project card ---------------- */

function ProjectCard({ project }: { project: ProjectListItem }) {
  const { sub_counts } = project;
  return (
    <button
      type="button"
      className="project-card"
      onClick={() => navigate(`#/projects/${project.id}`)}
    >
      <div className="project-card-top">
        <span className="project-card-name">{project.name}</span>
        <span className="project-card-time">{timeAgo(project.updated_at)}</span>
      </div>
      <div className="project-card-sub">
        <span
          className="status-dot"
          style={{ background: MOTHER_DOT_VARS[project.lifecycle] }}
          aria-hidden="true"
        />
        <span>{MOTHER_LIFECYCLE_LABELS[project.lifecycle]}</span>
        <span className="sep">·</span>
        <span>{CATEGORY_LABELS[project.category]}</span>
        <span className="sep">·</span>
        <span>
          {sub_counts.total === 0
            ? '还没有子项目'
            : `${sub_counts.total} 个子项目${
                sub_counts.active > 0 ? ` · ${sub_counts.active} 活跃` : ''
              }`}
        </span>
      </div>
      {project.next_step && (
        <p className="project-card-next">下一步：{project.next_step}</p>
      )}
    </button>
  );
}

/* ---------------- new project dialog ---------------- */

// PRD 2.2 progressive disclosure: only name + category are required; the
// optional description fields live behind a 更多信息 fold.
interface NewProjectDialogProps {
  onClose: () => void;
  onCreated: (detail: ProjectDetail) => void;
}

function NewProjectDialog({ onClose, onCreated }: NewProjectDialogProps) {
  const [name, setName] = useState('');
  const [category, setCategory] = useState<Category | null>(null);
  const [extras, setExtras] = useState<Record<string, string>>({});
  const [showMore, setShowMore] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const canSubmit = !submitting && name.trim().length > 0 && category !== null;

  function setExtra(key: string, value: string) {
    setExtras((prev) => ({ ...prev, [key]: value }));
  }

  async function onSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!canSubmit || category === null) return;
    setSubmitting(true);
    setError(null);
    try {
      const payload: ProjectCreatePayload = { name: name.trim(), category };
      for (const { key } of MOTHER_CREATE_DEFS) {
        const value = (extras[key] ?? '').trim();
        if (value) payload[key] = value;
      }
      const detail = await createProject(payload);
      onCreated(detail);
    } catch (err) {
      setError(describeError(err, '创建失败'));
      setSubmitting(false);
    }
  }

  return (
    <Modal title="新建项目" onClose={onClose}>
      <form className="dialog-form" onSubmit={onSubmit}>
        <div className="field">
          <label className="field-label" htmlFor="np-name">
            名称
          </label>
          <input
            id="np-name"
            type="text"
            className="input"
            placeholder="这个项目叫什么"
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

        {showMore &&
          MOTHER_CREATE_DEFS.map(({ key, label, kind }) => (
            <div className="field" key={key}>
              <label className="field-label" htmlFor={`np-${key}`}>
                {label}
              </label>
              {kind === 'column' ? (
                <select
                  id={`np-${key}`}
                  className="input"
                  value={extras[key] ?? ''}
                  onChange={(e) => setExtra(key, e.target.value)}
                  disabled={submitting}
                >
                  <option value="">不设置</option>
                  {CONTENT_COLUMN_OPTIONS.map((c) => (
                    <option key={c} value={c}>
                      {CONTENT_COLUMN_LABELS[c]}
                    </option>
                  ))}
                </select>
              ) : kind === 'textarea' ? (
                <textarea
                  id={`np-${key}`}
                  className="input textarea"
                  rows={2}
                  value={extras[key] ?? ''}
                  onChange={(e) => setExtra(key, e.target.value)}
                  disabled={submitting}
                />
              ) : (
                <input
                  id={`np-${key}`}
                  type="text"
                  className="input"
                  value={extras[key] ?? ''}
                  onChange={(e) => setExtra(key, e.target.value)}
                  autoComplete="off"
                  disabled={submitting}
                />
              )}
            </div>
          ))}

        <button
          type="button"
          className="btn ghost sm more-toggle"
          onClick={() => setShowMore((v) => !v)}
        >
          <Plus aria-hidden="true" />
          {showMore ? '收起更多信息' : '更多信息'}
        </button>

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
            {submitting ? '创建中' : '创建'}
          </button>
        </div>
      </form>
    </Modal>
  );
}

export default ProjectsPage;
