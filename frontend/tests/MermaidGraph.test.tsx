import { act, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import MermaidGraph from '../src/MermaidGraph';
import { projectStudioGraph } from '../src/studioGraph';
import { graphSource, projectDetail, subSource } from './studioGraphFixture';

const initialize = vi.fn();
const renderMermaid = vi.fn();

vi.mock('mermaid', () => ({
  default: {
    initialize,
    render: renderMermaid,
  },
}));

beforeEach(() => {
  initialize.mockReset();
  renderMermaid.mockReset();
});

describe('MermaidGraph async rendering', () => {
  it('never paints an old graph after a rapid source switch', async () => {
    const resolvers: Array<(value: { svg: string }) => void> = [];
    renderMermaid.mockImplementation(
      () => new Promise<{ svg: string }>((resolve) => resolvers.push(resolve)),
    );
    const first = projectStudioGraph(
      graphSource({ project: projectDetail({ name: '旧项目' }), subs: [subSource(51)] }),
      'structure',
    );
    const second = projectStudioGraph(
      graphSource({ project: projectDetail({ name: '新项目' }), subs: [subSource(52)] }),
      'structure',
    );
    const rendered = render(<MermaidGraph graph={first} direction="LR" />);
    await waitFor(() => expect(renderMermaid).toHaveBeenCalledTimes(1));

    rendered.rerender(<MermaidGraph graph={second} direction="LR" />);
    await waitFor(() => expect(renderMermaid).toHaveBeenCalledTimes(2));

    await act(async () => {
      resolvers[0]({ svg: '<svg><text>旧图</text></svg>' });
    });
    expect(screen.queryByText('旧图')).toBeNull();
    expect(screen.getByText('正在绘制图谱…')).toBeInTheDocument();

    await act(async () => {
      resolvers[1]({ svg: '<svg><text>新图</text></svg>' });
    });
    expect(screen.getByText('新图')).toBeInTheDocument();
    expect(screen.queryByText('旧图')).toBeNull();
  });

  it('uses strict Mermaid security and surfaces a diagnostic render error', async () => {
    renderMermaid.mockRejectedValue(new Error('Parse error near line 3'));
    const graph = projectStudioGraph(
      graphSource({ subs: [subSource(51)] }),
      'structure',
    );

    render(<MermaidGraph graph={graph} direction="LR" />);

    expect(await screen.findByRole('alert')).toHaveTextContent('图谱渲染失败');
    expect(screen.getByText('Parse error near line 3')).toBeInTheDocument();
    expect(initialize).toHaveBeenCalledWith(
      expect.objectContaining({
        startOnLoad: false,
        securityLevel: 'strict',
      }),
    );
  });

  it('removes Mermaid temporary nodes created after the component unmounts', async () => {
    let resolveRender: ((value: { svg: string }) => void) | undefined;
    renderMermaid.mockImplementation(
      (renderId: string) =>
        new Promise<{ svg: string }>((resolve) => {
          resolveRender = (value) => {
            const temporary = document.createElement('div');
            temporary.id = `d${renderId}`;
            document.body.append(temporary);
            resolve(value);
          };
        }),
    );
    const graph = projectStudioGraph(
      graphSource({ subs: [subSource(51)] }),
      'structure',
    );
    const rendered = render(<MermaidGraph graph={graph} direction="LR" />);
    await waitFor(() => expect(renderMermaid).toHaveBeenCalledTimes(1));

    rendered.unmount();
    await act(async () => {
      resolveRender?.({ svg: '<svg />' });
    });

    expect(document.querySelector('[id^="dstudio-graph-"]')).toBeNull();
  });
});
