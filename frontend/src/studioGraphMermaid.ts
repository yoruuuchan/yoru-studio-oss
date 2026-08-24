import type {
  StudioGraph,
  StudioGraphNodeKind,
  StudioGraphRelationship,
} from './studioGraph';

const EDGE_LABELS: Partial<Record<StudioGraphRelationship, string>> = {
  publishes_as: '发布为',
  next: '下一步',
  scheduled: '排期',
  evidence: '执行证据',
  review: '复盘',
};

const MERMAID_ENTITY: Record<string, string> = {
  '&': '&amp;',
  '"': '&quot;',
  '<': '&lt;',
  '>': '&gt;',
  '#': '&#35;',
  ';': '&#59;',
};

export function escapeMermaidLabel(label: string): string {
  return label
    .replace(/\r\n?|\n/g, ' ')
    .replace(/[&"<>#;]/g, (character) => MERMAID_ENTITY[character]);
}

function nodeAlias(id: string): string {
  return id.replace(/[^a-zA-Z0-9_]/g, '_');
}

function nodeClass(kind: StudioGraphNodeKind): string {
  return `studio-${kind}`;
}

export function studioGraphToMermaid(
  graph: StudioGraph,
  direction: 'LR' | 'TD',
): string {
  const aliases = new Map<string, string>();
  const usedAliases = new Set<string>();
  const lines = [`flowchart ${direction}`];

  for (const node of graph.nodes) {
    const alias = nodeAlias(node.id);
    if (usedAliases.has(alias)) {
      throw new Error(`duplicate Mermaid node alias: ${alias}`);
    }
    aliases.set(node.id, alias);
    usedAliases.add(alias);
    lines.push(`  ${alias}["${escapeMermaidLabel(node.label)}"]`);
    lines.push(`  class ${alias} ${nodeClass(node.kind)}`);
  }

  for (const edge of graph.edges) {
    const from = aliases.get(edge.from);
    const to = aliases.get(edge.to);
    if (!from || !to) {
      throw new Error(`edge references a missing node: ${edge.from} -> ${edge.to}`);
    }
    const label = EDGE_LABELS[edge.rel];
    const arrow = edge.rel === 'next' ? '-.->' : '-->';
    lines.push(
      label
        ? `  ${from} ${arrow}|${escapeMermaidLabel(label)}| ${to}`
        : `  ${from} ${arrow} ${to}`,
    );
  }

  return `${lines.join('\n')}\n`;
}
