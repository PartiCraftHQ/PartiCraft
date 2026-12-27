// Backend session IDs may be reused. An asynchronous owner keeps the generation
// it captured, so deletion and a later real creation cannot revive its work.
const lifecycles = new Map<string, { generation: number; deleted: boolean }>();

export function captureSessionLifecycle(sessionId: string | null): number {
  return sessionId ? (lifecycles.get(sessionId)?.generation ?? 0) : 0;
}

export function isSessionLifecycleDeleted(sessionId: string): boolean {
  return lifecycles.get(sessionId)?.deleted ?? false;
}

export function isCurrentSessionLifecycle(sessionId: string | null, generation: number): boolean {
  return (
    !isSessionLifecycleDeleted(sessionId ?? '') &&
    generation === captureSessionLifecycle(sessionId)
  );
}

/** Only an acknowledged deletion closes the current lifecycle; cleanup is idempotent. */
export function confirmSessionLifecycleDeleted(sessionId: string): void {
  if (isSessionLifecycleDeleted(sessionId)) return;
  lifecycles.set(sessionId, { generation: captureSessionLifecycle(sessionId) + 1, deleted: true });
}

/** Called from the backend new-session acknowledgement, never a local UI event. */
export function confirmSessionLifecycleCreated(sessionId: string): void {
  if (!isSessionLifecycleDeleted(sessionId)) return;
  lifecycles.set(sessionId, { generation: captureSessionLifecycle(sessionId) + 1, deleted: false });
}
