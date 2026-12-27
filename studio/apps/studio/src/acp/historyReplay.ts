// A lazy Agent activation still restores its complete history on the server.
// Its replay must not replace the independently paged display transcript.
const activating = new Set<string>();

export function beginHistoryActivation(sessionId: string): () => void {
  activating.add(sessionId);
  return () => activating.delete(sessionId);
}

export function isHistoryActivation(sessionId: string): boolean {
  return activating.has(sessionId);
}
