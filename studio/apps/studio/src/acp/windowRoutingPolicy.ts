import { useSyncExternalStore } from 'react';
import type { RoutingPolicy } from '../types/smartRouting';

const KEY = 'particraft.window-routing-policy';
export interface WindowRoutingPolicy {
  policy: RoutingPolicy;
  providerId?: string;
}

function restore(): WindowRoutingPolicy {
  try {
    const value = JSON.parse(globalThis.sessionStorage.getItem(KEY) ?? 'null');
    if (value?.policy === 'smart' && typeof value.providerId === 'string' && value.providerId)
      return { policy: 'smart', providerId: value.providerId };
  } catch {
    /* Unavailable/malformed storage leaves existing manual behavior. */
  }
  return { policy: 'manual' };
}

let selected = restore();
const listeners = new Set<() => void>();
export const getWindowRoutingPolicy = () => selected;
export function subscribeWindowRoutingPolicy(listener: () => void) {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}
export function setWindowRoutingPolicy(value: WindowRoutingPolicy) {
  selected =
    value.policy === 'smart' && value.providerId
      ? { policy: 'smart', providerId: value.providerId }
      : { policy: 'manual' };
  try {
    globalThis.sessionStorage.setItem(KEY, JSON.stringify(selected));
  } catch {
    /* The successful server selection is still valid without storage. */
  }
  listeners.forEach((listener) => listener());
}
export function useWindowRoutingPolicy() {
  return useSyncExternalStore(subscribeWindowRoutingPolicy, getWindowRoutingPolicy);
}
