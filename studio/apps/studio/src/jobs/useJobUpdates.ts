import { useSyncExternalStore } from 'react';
import type { JobUpdate } from './types';
let current: JobUpdate = { active_count: 0, connected: true, completed: [] };
const listeners = new Set<() => void>();
let stop: (() => void) | undefined;
function subscribe(listener: () => void) {
  listeners.add(listener);
  if (!stop && window.electron?.jobs)
    stop = window.electron.jobs.subscribe((update) => {
      current = update;
      listeners.forEach((fn) => fn());
    });
  return () => {
    listeners.delete(listener);
    if (!listeners.size) {
      stop?.();
      stop = undefined;
    }
  };
}
export function useJobUpdates() {
  return useSyncExternalStore(subscribe, () => current);
}
