import { useEffect, useMemo, useRef, useState } from 'react';
import type { StudioGraph } from './studioGraph';
import { studioGraphToMermaid } from './studioGraphMermaid';

interface Props {
  graph: StudioGraph;
  direction: 'LR' | 'TD';
}

interface RenderResult {
  source: string;
  svg?: string;
  error?: string;
}

let graphInstanceSequence = 0;

function messageFrom(error: unknown): string {
  return error instanceof Error ? error.message : String(error);
}

function removeTemporaryRenderNodes(renderId: string): void {
  document.getElementById(`d${renderId}`)?.remove();
  document.getElementById(renderId)?.remove();
}

function MermaidGraph({ graph, direction }: Props) {
  const source = useMemo(
    () => studioGraphToMermaid(graph, direction),
    [direction, graph],
  );
  const instanceId = useRef(++graphInstanceSequence);
  const renderRun = useRef(0);
  const [result, setResult] = useState<RenderResult | null>(null);

  useEffect(() => {
    let disposed = false;
    const run = ++renderRun.current;
    const renderId = `studio-graph-${instanceId.current}-${run}`;

    void (async () => {
      try {
        const { default: mermaid } = await import('mermaid');
        if (disposed || run !== renderRun.current) return;
        mermaid.initialize({
          startOnLoad: false,
          securityLevel: 'strict',
          theme: 'base',
          flowchart: {
            htmlLabels: false,
            useMaxWidth: false,
            curve: 'basis',
          },
        });
        const rendered = await mermaid.render(renderId, source);
        if (disposed || run !== renderRun.current) {
          removeTemporaryRenderNodes(renderId);
          return;
        }
        setResult({ source, svg: rendered.svg });
      } catch (error) {
        removeTemporaryRenderNodes(renderId);
        if (disposed || run !== renderRun.current) return;
        setResult({ source, error: messageFrom(error) });
      }
    })();

    return () => {
      disposed = true;
      removeTemporaryRenderNodes(renderId);
    };
  }, [source]);

  if (result?.source !== source) {
    return <p className="graph-loading">正在绘制图谱…</p>;
  }

  if (result.error) {
    return (
      <div className="graph-render-error" role="alert">
        <p>图谱渲染失败</p>
        <code>{result.error}</code>
      </div>
    );
  }

  return (
    <div
      className="graph-svg"
      aria-label="项目关系图"
      dangerouslySetInnerHTML={{ __html: result.svg ?? '' }}
    />
  );
}

export default MermaidGraph;
