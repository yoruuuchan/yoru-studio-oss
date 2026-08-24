import { describe, expect, it } from 'vitest';
import {
  graphHasProjectContent,
  projectStudioGraph,
} from '../src/studioGraph';
import {
  escapeMermaidLabel,
  studioGraphToMermaid,
} from '../src/studioGraphMermaid';
import {
  graphSource,
  projectDetail,
  shot,
  subDetail,
  subSource,
} from './studioGraphFixture';

describe('StudioGraph projection', () => {
  it('projects a mother with multiple sub-projects and platform versions', () => {
    const source = graphSource({
      project: projectDetail({ name: '中文母项目' }),
      subs: [
        subSource(51, {
          detail: subDetail(51, {
            name: '视频 A',
            sort_order: 0,
            platform_versions: [
              {
                id: 701,
                platform: 'Bilibili',
                status: 'draft',
                title: '长版 [首发]',
                publish_at: null,
                link: null,
                revision: 3,
                updated_at: '2026-08-24T00:00:00Z',
              },
            ],
          }),
        }),
        subSource(52, {
          detail: subDetail(52, {
            name: '图文 B',
            sub_type: 'xhs_post',
            sort_order: 1,
          }),
        }),
      ],
    });

    const graph = projectStudioGraph(source, 'structure');

    expect(graph.version).toBe(1);
    expect(graph.root).toEqual({ id: 'mother:12', kind: 'mother' });
    expect(graph.nodes.map((node) => node.id)).toEqual([
      'mother:12',
      'sub:51',
      'platform:701',
      'sub:52',
    ]);
    expect(graph.edges).toEqual([
      { from: 'mother:12', to: 'sub:51', rel: 'contains' },
      { from: 'sub:51', to: 'platform:701', rel: 'publishes_as' },
      { from: 'mother:12', to: 'sub:52', rel: 'contains' },
    ]);
    expect(graph.nodes.find((node) => node.id === 'platform:701')).toMatchObject({
      label: 'Bilibili · 长版 [首发]',
      revision: 3,
      href: '#/projects/12/subs/51',
    });
  });

  it('uses stable business ids instead of array indexes', () => {
    const first = projectStudioGraph(
      graphSource({ subs: [subSource(51), subSource(99)] }),
      'structure',
    );
    const second = projectStudioGraph(
      graphSource({ subs: [subSource(99), subSource(51)] }),
      'structure',
    );

    expect(new Set(first.nodes.map((node) => node.id))).toEqual(
      new Set(second.nodes.map((node) => node.id)),
    );
    expect(first.nodes.map((node) => node.id)).not.toContain('sub:0');
  });

  it('projects checklist and video shots as two ordered production sequences', () => {
    const source = graphSource({
      subs: [
        subSource(51, {
          detail: subDetail(51, {
            sort_order: 0,
            checklist: [
              {
                id: 402,
                title: '剪辑',
                is_done: false,
                done_at: null,
                sort_order: 2,
                revision: 1,
              },
              {
                id: 401,
                title: '脚本',
                is_done: true,
                done_at: '2026-08-24T00:00:00Z',
                sort_order: 1,
                revision: 2,
              },
            ],
          }),
          shots: [
            shot(502, { sort_order: 2, description: '收尾' }),
            shot(501, { sort_order: 1, description: '开场', shot_status: 'done' }),
          ],
        }),
      ],
    });

    const graph = projectStudioGraph(source, 'production');

    expect(graph.nodes.map((node) => node.id)).toEqual([
      'mother:12',
      'sub:51',
      'checklist:401',
      'checklist:402',
      'shot:501',
      'shot:502',
    ]);
    expect(graph.edges).toContainEqual({
      from: 'sub:51',
      to: 'checklist:401',
      rel: 'contains',
    });
    expect(graph.edges).toContainEqual({
      from: 'checklist:401',
      to: 'checklist:402',
      rel: 'next',
    });
    expect(graph.edges).toContainEqual({
      from: 'sub:51',
      to: 'shot:501',
      rel: 'contains',
    });
    expect(graph.edges).toContainEqual({
      from: 'shot:501',
      to: 'shot:502',
      rel: 'next',
    });
  });

  it('keeps empty checklist and storyboard out without inventing placeholder nodes', () => {
    const graph = projectStudioGraph(
      graphSource({ subs: [subSource(51)] }),
      'production',
    );

    expect(graph.nodes.map((node) => node.kind)).toEqual(['mother', 'sub']);
    expect(graph.edges).toEqual([
      { from: 'mother:12', to: 'sub:51', rel: 'contains' },
    ]);
  });

  it('keeps structure and production lenses intentionally different', () => {
    const source = graphSource({
      subs: [
        subSource(51, {
          detail: subDetail(51, {
            checklist: [
              {
                id: 401,
                title: '脚本',
                is_done: false,
                done_at: null,
                sort_order: 0,
                revision: 1,
              },
            ],
            platform_versions: [
              {
                id: 701,
                platform: '抖音',
                status: 'published',
                title: null,
                publish_at: null,
                link: 'https://example.test/video',
                revision: 1,
                updated_at: '2026-08-24T00:00:00Z',
              },
            ],
          }),
        }),
      ],
    });

    const structure = projectStudioGraph(source, 'structure');
    const production = projectStudioGraph(source, 'production');

    expect(structure.nodes.some((node) => node.kind === 'platform')).toBe(true);
    expect(structure.nodes.some((node) => node.kind === 'checklist')).toBe(false);
    expect(production.nodes.some((node) => node.kind === 'platform')).toBe(false);
    expect(production.nodes.some((node) => node.kind === 'checklist')).toBe(true);
  });

  it('reports a mother-only graph as an empty project view', () => {
    const graph = projectStudioGraph(graphSource(), 'structure');
    expect(graphHasProjectContent(graph)).toBe(false);
  });
});

describe('Mermaid source generation', () => {
  it('escapes quotes, brackets, line breaks and Mermaid control characters', () => {
    const label = '中文 😀 "quote" (圆括号) [方括号]\nA&B #tag; <script>';
    const escaped = escapeMermaidLabel(label);

    expect(escaped).toBe(
      '中文 😀 &quot;quote&quot; (圆括号) [方括号] A&amp;B &#35;tag&#59; &lt;script&gt;',
    );

    const graph = projectStudioGraph(
      graphSource({ project: projectDetail({ name: label }) }),
      'structure',
    );
    const source = studioGraphToMermaid(graph, 'LR');
    expect(source).toContain('mother_12["中文 😀 &quot;quote&quot;');
    expect(source).not.toContain('<script>');
    expect(source).not.toContain('\nA&B');
  });

  it('produces source accepted by the installed Mermaid parser', { timeout: 60000 }, async () => {
    const graph = projectStudioGraph(
      graphSource({
        project: projectDetail({ name: '中文 😀 "标题" [v1] (测试)\n第二行 #1;' }),
        subs: [subSource(51)],
      }),
      'structure',
    );
    const source = studioGraphToMermaid(graph, 'LR');
    const { default: mermaid } = await import('mermaid');
    mermaid.initialize({ startOnLoad: false, securityLevel: 'strict' });
    await expect(mermaid.parse(source)).resolves.toMatchObject({
      diagramType: expect.any(String),
    });
  });
});
