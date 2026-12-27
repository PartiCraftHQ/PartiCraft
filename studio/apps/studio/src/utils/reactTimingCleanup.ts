type TimingPerformance = Pick<Performance, 'clearMeasures' | 'getEntriesByName'>;

function isReactTiming(entry: PerformanceEntry): boolean {
  if (entry.entryType !== 'measure') return false;
  const detail = (entry as PerformanceMeasure).detail;
  if (!detail || typeof detail !== 'object') return false;
  const tools = detail.devtools;
  return (
    !!tools &&
    typeof tools === 'object' &&
    (tools.track === 'Components ⚛' || tools.trackGroup === 'Scheduler ⚛')
  );
}

/**
 * React's development tracks retain a structured clone of changed props in
 * the User Timing buffer. Long polling sessions must not retain every render.
 * Clearing the buffer does not replace measure() or disable DevTools tracing.
 * Application measures, including names shared with React, remain untouched.
 */
export function installReactTimingCleanup(
  timing: TimingPerformance,
  Observer: typeof PerformanceObserver | undefined
): () => void {
  if (!Observer) return () => {};
  const observer = new Observer((list) => {
    const names = new Set(
      list
        .getEntries()
        .filter(isReactTiming)
        .map((entry) => entry.name)
    );
    for (const name of names) {
      // User Timing cannot delete one entry by identity. Do not clear a name
      // that is also used by application or third-party instrumentation.
      if (timing.getEntriesByName(name, 'measure').every(isReactTiming)) {
        timing.clearMeasures(name);
      }
    }
  });
  try {
    observer.observe({ type: 'measure', buffered: true });
  } catch {
    observer.disconnect();
    return () => {};
  }
  return () => observer.disconnect();
}
