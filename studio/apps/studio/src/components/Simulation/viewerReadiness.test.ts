import { describe, expect, it } from 'vitest';
import { frameRequestKey, isRenderedFrameCurrent } from './viewerReadiness';

describe('viewer frame identity', () => {
  it('requires job, phase and frame to match the rendered source', () => {
    const selected = frameRequestKey('job-a', 'all', 4);
    expect(isRenderedFrameCurrent(4, 4, selected, selected)).toBe(true);
    expect(
      isRenderedFrameCurrent(4, 4, frameRequestKey('job-a', 'water', 4), selected)
    ).toBe(false);
    expect(
      isRenderedFrameCurrent(4, 4, frameRequestKey('job-b', 'all', 4), selected)
    ).toBe(false);
    expect(isRenderedFrameCurrent(3, 4, selected, selected)).toBe(false);
  });
});
