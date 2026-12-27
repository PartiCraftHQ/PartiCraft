/* global DOMRect */
import { describe, expect, it } from 'vitest';
import { captureHistoryScrollAnchor } from './historyScrollAnchor';

describe('history prepend scroll anchoring', () => {
  it('keeps the visible message fixed when earlier content arrives and browser anchoring has already moved the scroll', () => {
    const viewport = document.createElement('div');
    const row = document.createElement('div');
    row.dataset.messageId = 'visible';
    viewport.append(row);
    let height = 1000,
      rowTop = 18;
    Object.defineProperties(viewport, {
      scrollHeight: { get: () => height },
      clientHeight: { value: 300 },
    });
    viewport.getBoundingClientRect = () => ({ top: 0 }) as DOMRect;
    row.getBoundingClientRect = () =>
      ({ top: rowTop, bottom: rowTop + 100, height: 100 }) as DOMRect;
    viewport.scrollTop = 60;
    const anchor = captureHistoryScrollAnchor(viewport);
    expect(viewport.style.overflowAnchor).toBe('none');
    height += 500;
    rowTop += 450;
    viewport.scrollTop += 50;
    expect(anchor.restore()).toBe(560);
    expect(viewport.scrollTop).toBe(560);
    expect(viewport.style.overflowAnchor).toBe('');
  });
  it('reports the clamped top when a short page barely fills the viewport', () => {
    const viewport = document.createElement('div');
    let height = 300;
    let top = 0;
    Object.defineProperties(viewport, {
      scrollHeight: { get: () => height },
      scrollTop: {
        get: () => top,
        set: (value: number) => { top = Math.min(value, Math.max(0, height - 500)); },
      },
    });
    const anchor = captureHistoryScrollAnchor(viewport);
    height = 510;
    expect(anchor.restore()).toBe(10);
  });

  it('falls back to height delta if a collapsed process replaces its anchor', () => {
    const viewport = document.createElement('div');
    let height = 500;
    Object.defineProperty(viewport, 'scrollHeight', { get: () => height });
    viewport.scrollTop = 20;
    const anchor = captureHistoryScrollAnchor(viewport);
    height = 900;
    expect(anchor.restore()).toBe(420);
  });
});
