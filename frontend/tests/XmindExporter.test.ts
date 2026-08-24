import { describe, expect, it } from 'vitest';
import JSZip from 'jszip';
import {
  NoXmindContentError,
  generateProjectXmind,
  projectXmindFilename,
} from '../src/xmindExporter';
import {
  graphSource,
  projectDetail,
  shot,
  subDetail,
  subSource,
} from './studioGraphFixture';

describe('Xmind exporter', () => {
  it('generates a non-empty ZIP-based Xmind artifact from rich Unicode input', { timeout: 20000 }, async () => {
    const longTitle = `中文项目 😀 "引号" [括号] ${'很长的标题'.repeat(30)}`;
    const source = graphSource({
      project: projectDetail({ name: longTitle }),
      subs: [
        subSource(51, {
          detail: subDetail(51, {
            name: '视频子项目 🎬',
            sort_order: 0,
            checklist: [
              {
                id: 401,
                title: '脚本（第一版）',
                is_done: true,
                done_at: '2026-08-24T00:00:00Z',
                sort_order: 0,
                revision: 1,
              },
            ],
            platform_versions: [
              {
                id: 701,
                platform: 'Bilibili',
                status: 'draft',
                title: '长版 [无删减]',
                publish_at: null,
                link: null,
                revision: 1,
                updated_at: '2026-08-24T00:00:00Z',
              },
            ],
          }),
          shots: [shot(501, { description: '开场 "推门" 😀' })],
        }),
        subSource(52, {
          detail: subDetail(52, {
            name: '空清单与空分镜也能导出',
            sub_type: 'article',
            sort_order: 1,
          }),
        }),
      ],
    });

    const artifact = await generateProjectXmind(source);
    const signature = new Uint8Array(artifact.buffer.slice(0, 4));
    const archive = await JSZip.loadAsync(artifact.buffer);
    const content = JSON.parse(
      await archive.file('content.json')!.async('string'),
    ) as Array<{
      rootTopic: {
        title: string;
        children: { attached: Array<{ title: string }> };
      };
    }>;
    const metadata = JSON.parse(
      await archive.file('metadata.json')!.async('string'),
    ) as { dataStructureVersion: string };
    const manifest = JSON.parse(
      await archive.file('manifest.json')!.async('string'),
    ) as { 'file-entries': Record<string, unknown> };

    expect(artifact.buffer.byteLength).toBeGreaterThan(1000);
    expect(Array.from(signature)).toEqual([0x50, 0x4b, 0x03, 0x04]);
    expect(content[0].rootTopic.title).toBe(longTitle);
    expect(content[0].rootTopic.children.attached.map((topic) => topic.title)).toEqual([
      '视频子项目 🎬',
      '空清单与空分镜也能导出',
    ]);
    expect(metadata.dataStructureVersion).toBe('2');
    expect(Object.keys(manifest['file-entries'])).toEqual(
      expect.arrayContaining(['content.json', 'metadata.json']),
    );
    expect(artifact.filename).toMatch(/\.xmind$/);
    expect(Array.from(artifact.filename.replace(/\.xmind$/, '')).length).toBeLessThanOrEqual(120);
    expect(artifact.filename).toContain('中文项目 😀');
  });

  it('rejects a mother-only project with a clear domain error', async () => {
    await expect(generateProjectXmind(graphSource())).rejects.toBeInstanceOf(
      NoXmindContentError,
    );
    await expect(generateProjectXmind(graphSource())).rejects.toThrow(
      '还没有可导出的子项目、日程或执行记录',
    );
  });

  it('sanitizes operating-system filename characters without damaging Unicode', () => {
    expect(projectXmindFilename('  中文 😀 <A>/B:*? "C".  ')).toBe(
      '中文 😀 _A__B___ _C_.xmind',
    );
    expect(projectXmindFilename('CON')).toBe('_CON.xmind');
    expect(projectXmindFilename('...')).toBe('yoru-studio-project.xmind');
  });
});
