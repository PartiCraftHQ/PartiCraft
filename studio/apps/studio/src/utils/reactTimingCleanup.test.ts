import { describe, expect, it, vi } from 'vitest';
import { installReactTimingCleanup } from './reactTimingCleanup';

function entry(name: string, detail?: unknown, entryType = 'measure') {
  return { name, detail, entryType } as PerformanceMeasure;
}
const component = (name: string) => entry(name, { devtools: { track: 'Components ⚛' } });
const scheduler = (name: string) => entry(name, { devtools: { trackGroup: 'Scheduler ⚛' } });

function harness(initial: PerformanceEntry[] = [], rejectObserve = false) {
  let buffer = [...initial];
  let callback: PerformanceObserverCallback;
  const observe = vi.fn(() => {
    if (rejectObserve) throw Error('Unsupported');
  });
  const disconnect = vi.fn();
  class Observer {
    constructor(cb: PerformanceObserverCallback) {
      callback = cb;
    }
    observe = observe;
    disconnect = disconnect;
  }
  const clearMeasures = vi.fn((name?: string) => {
    buffer = buffer.filter((x) => x.name !== name);
  });
  const getEntriesByName = vi.fn((name: string, type?: string) =>
    buffer.filter((x) => x.name === name && (!type || x.entryType === type))
  );
  const cleanup = installReactTimingCleanup(
    { clearMeasures, getEntriesByName },
    Observer as unknown as typeof PerformanceObserver
  );
  return {
    cleanup,
    observe,
    disconnect,
    clearMeasures,
    buffer: () => buffer,
    flush(entries = buffer) {
      callback!(
        { getEntries: () => entries } as PerformanceObserverEntryList,
        {} as PerformanceObserver
      );
    },
    append(entries: PerformanceEntry[]) {
      buffer.push(...entries);
      this.flush(entries);
    },
  };
}

describe('React development timing buffer', () => {
  it('clears buffered component and scheduler entries without changing application measures', () => {
    const app = entry('solver-result-decode', { count: 523984 });
    const h = harness([component('\u200bMessageList'), scheduler('Render'), app]);
    expect(h.observe).toHaveBeenCalledWith({ type: 'measure', buffered: true });
    h.flush();
    expect(h.buffer()).toEqual([app]);
    expect(h.clearMeasures).toHaveBeenCalledTimes(2);
  });

  it('preserves application entries whose name collides with a React track', () => {
    const ordinary = entry('Render', { operation: 'export' });
    const react = scheduler('Render');
    const h = harness([react, ordinary, component('\u200bButton')]);
    h.flush();
    expect(h.buffer()).toEqual([react, ordinary]);
    expect(h.clearMeasures).not.toHaveBeenCalledWith('Render');
  });

  it('does not treat unrelated devtools metadata or a mark as React measures', () => {
    const ordinary = [
      entry('trace', { devtools: { track: 'Components' } }),
      entry('mark', { devtools: { track: 'Components ⚛' } }, 'mark'),
      entry('plain'),
      entry('primitive', 'Components ⚛'),
    ];
    const h = harness(ordinary);
    h.flush();
    expect(h.buffer()).toEqual(ordinary);
    expect(h.clearMeasures).not.toHaveBeenCalled();
  });

  it('releases repeated render batches instead of retaining their props clones', () => {
    const h = harness();
    for (let batch = 0; batch < 20; batch++) {
      h.append(Array.from({ length: 5000 }, (_, i) => component(`\u200bComponent${i % 8}`)));
      expect(h.buffer()).toHaveLength(0);
    }
    expect(h.clearMeasures).toHaveBeenCalledTimes(160);
  });

  it('disconnects when the renderer entry is replaced during HMR', () => {
    const h = harness();
    h.cleanup();
    expect(h.disconnect).toHaveBeenCalledOnce();
  });

  it('remains optional on a runtime without the observer API', () => {
    const clearMeasures = vi.fn();
    installReactTimingCleanup({ clearMeasures, getEntriesByName: vi.fn() }, undefined)();
    expect(clearMeasures).not.toHaveBeenCalled();
  });

  it('does not prevent renderer startup if observing measures is unsupported', () => {
    const h = harness([], true);
    expect(h.disconnect).toHaveBeenCalledOnce();
    expect(() => h.cleanup()).not.toThrow();
  });
});
