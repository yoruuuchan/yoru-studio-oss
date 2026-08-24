import { useEffect, useMemo, useState } from 'react';
import { Download, RefreshCw, ChevronLeft } from 'lucide-react';
import { describeError } from './errors';
import LoadErrorRetry from './LoadErrorRetry';
import MermaidGraph from './MermaidGraph';
import ProjectViewTabs from './ProjectViewTabs';
import { navigate } from './router';
import { graphHasProjectContent, projectStudioGraph } from './studioGraph';
import type { StudioGraphLens, StudioGraphSource } from './studioGraph';
import { loadStudioGraphSource } from './studioGraphApi';
import {
  exportProjectToXmind,
  projectHasXmindContent,
} from './xmindExporter';

interface Props {
  motherId: number;
}

type LoadState =
  | { motherId: number; kind: 'loading' }
  | { motherId: number; kind: 'error'; message: string }
  | { motherId: number; kind: 'loaded'; source: StudioGraphSource };

function ProjectGraphPage({ motherId }: Props) {
  const [loadRun, setLoadRun] = useState(0);
  const [state, setState] = useState<LoadState>({
    motherId,
    kind: 'loading',
  });
  const [lens, setLens] = useState<StudioGraphLens>('structure');
  const [exporting, setExporting] = useState(false);
  const [exportNotice, setExportNotice] = useState<string | null>(null);

  useEffect(() => {
    let disposed = false;
    setState({ motherId, kind: 'loading' });
    setLens('structure');
    setExportNotice(null);
    window.scrollTo(0, 0);
    void loadStudioGraphSource(motherId).then(
      (source) => {
        if (!disposed) setState({ motherId, kind: 'loaded', source });
      },
      (error: unknown) => {
        if (!disposed) {
          setState({
            motherId,
            kind: 'error',
            message: describeError(error, '读取项目图谱失败'),
          });
        }
      },
    );
    return () => {
      disposed = true;
    };
  }, [loadRun, motherId]);

  const current = state.motherId === motherId ? state : { motherId, kind: 'loading' as const };
  const loadedSource =
    current.kind === 'loaded' ? current.source : null;
  const graph = useMemo(
    () => (loadedSource ? projectStudioGraph(loadedSource, lens) : null),
    [lens, loadedSource],
  );

  async function onExport() {
    if (current.kind !== 'loaded' || exporting) return;
    setExporting(true);
    setExportNotice(null);
    try {
      const exported = await exportProjectToXmind(current.source);
      setExportNotice(
        `${exported.filename} 已生成 · ${exported.byteLength.toLocaleString()} bytes`,
      );
    } catch (error) {
      setExportNotice(describeError(error, 'Xmind 导出失败'));
    } finally {
      setExporting(false);
    }
  }

  return (
    <>
      <button
        type="button"
        className="btn link back-link"
        onClick={() => navigate('#/projects')}
      >
        <ChevronLeft aria-hidden="true" width={14} height={14} />
        返回项目列表
      </button>
      <ProjectViewTabs motherId={motherId} active="graph" />

      {current.kind === 'loading' ? (
        <p className="block-loading">正在读取项目关系…</p>
      ) : current.kind === 'error' ? (
        <LoadErrorRetry
          message={current.message}
          onRetry={() => setLoadRun((value) => value + 1)}
        />
      ) : (
        <section className="block project-graph-block">
          <header className="graph-head">
            <div className="graph-head-copy">
              <p className="eyebrow">project graph · 项目图谱</p>
              <h2 className="detail-title">{current.source.project.name}</h2>
            </div>
            <button
              type="button"
              className="btn sm"
              disabled={
                exporting || !projectHasXmindContent(current.source)
              }
              title={
                projectHasXmindContent(current.source)
                  ? undefined
                  : '还没有可导出的子项目、日程或执行记录'
              }
              onClick={() => void onExport()}
            >
              <Download aria-hidden="true" />
              {exporting ? '导出中' : '导出 Xmind'}
            </button>
          </header>

          <div className="graph-lens-tabs" aria-label="图谱 lens">
            <button
              type="button"
              className={`graph-lens-tab${lens === 'structure' ? ' active' : ''}`}
              aria-pressed={lens === 'structure'}
              onClick={() => setLens('structure')}
            >
              项目结构
            </button>
            <button
              type="button"
              className={`graph-lens-tab${lens === 'production' ? ' active' : ''}`}
              aria-pressed={lens === 'production'}
              onClick={() => setLens('production')}
            >
              制作流程
            </button>
            <button
              type="button"
              className="icon-btn compact graph-reload"
              aria-label="重新读取图谱"
              onClick={() => setLoadRun((value) => value + 1)}
            >
              <RefreshCw aria-hidden="true" />
            </button>
          </div>

          <p className="graph-caption">
            {lens === 'structure'
              ? '母项目、子项目与平台版本的组成关系。'
              : '子项目中的清单与分镜按实际顺序展开。'}
          </p>

          {exportNotice && (
            <p className="detail-notice" role="status">
              {exportNotice}
            </p>
          )}

          {!graph || !graphHasProjectContent(graph) ? (
            <p className="graph-empty">
              {lens === 'structure'
                ? '还没有可展示的项目结构。添加子项目后，关系会出现在这里。'
                : '还没有可展示的制作流程。添加子项目、任务或分镜后再来看。'}
            </p>
          ) : (
            <div className="graph-canvas" data-lens={lens}>
              <MermaidGraph
                graph={graph}
                direction={lens === 'structure' ? 'LR' : 'TD'}
              />
            </div>
          )}
        </section>
      )}
    </>
  );
}

export default ProjectGraphPage;
