/** Session/run identities prevent duplicate finish callbacks from adding badges. */
export class TaskbarCompletions {
  private readonly active = new Map<number, string | null>();
  private readonly seen = new Set<string>();
  private readonly pending = new Map<string, number>();

  get count(): number {
    let count = 0;
    for (const value of this.pending.values()) count += value;
    return count;
  }

  complete(windowId: number, sessionId: string, runId: string, focused: boolean): void {
    const key = JSON.stringify([sessionId, runId]);
    if (this.seen.has(key)) return;
    this.seen.add(key);
    if (this.seen.size > 4096) this.seen.delete(this.seen.values().next().value!);
    if (focused && this.active.get(windowId) === sessionId) return;
    this.pending.set(sessionId, (this.pending.get(sessionId) ?? 0) + 1);
  }

  view(windowId: number, sessionId: string | null, focused: boolean): void {
    this.active.set(windowId, sessionId);
    if (focused) this.focus(windowId);
  }

  focus(windowId: number): void {
    const sessionId = this.active.get(windowId);
    if (sessionId) this.pending.delete(sessionId);
  }

  close(windowId: number): void {
    this.active.delete(windowId);
  }
}
