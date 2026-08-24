import { afterEach, describe, expect, it } from 'vitest';
import { navigate, parseHash } from '../src/router';

afterEach(() => {
  window.location.hash = '';
});

describe('project graph route', () => {
  it('parses a refreshable mother-project graph hash', () => {
    expect(parseHash('#/projects/12/graph')).toEqual({
      tab: 'projects',
      motherId: 12,
      projectView: 'graph',
    });
  });

  it('builds the graph hash through normal navigation', () => {
    navigate({ tab: 'projects', motherId: 12, projectView: 'graph' });
    expect(window.location.hash).toBe('#/projects/12/graph');
  });
});
