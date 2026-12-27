import type { Message } from '../types/message';

export interface WorkTiming {
  startedAt: number;
  completedAt: number;
  assistantMessageIds?: string[];
}
const prefix = 'particraft.work-timing.v1:';
export function compactWorkDuration(milliseconds: number): string {
  const seconds = Math.max(0, Math.floor(milliseconds / 1000));
  return seconds < 120 ? `${seconds}s` : `${Number((seconds / 60).toFixed(1))}min`;
}

export function isTurnInput(message: Message): boolean {
  return (
    message.role === 'user' &&
    message.metadata.userVisible !== false &&
    !message.metadata.steer &&
    message.content.some((content) => content.type !== 'toolResponse')
  );
}
export function readWorkTimings(sessionId: string): Record<string, WorkTiming> {
  try {
    const parsed: unknown = JSON.parse(localStorage.getItem(prefix + sessionId) ?? '{}');
    if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) return {};
    return Object.fromEntries(
      Object.entries(parsed)
        .filter(
          ([, value]) =>
            value &&
            Number.isFinite(value.startedAt) &&
            Number.isFinite(value.completedAt) &&
            value.completedAt >= value.startedAt
        )
        .map(([key, value]) => [
          key,
          {
            startedAt: value.startedAt,
            completedAt: value.completedAt,
            ...(Array.isArray(value.assistantMessageIds)
              ? {
                  assistantMessageIds: [
                    ...new Set<string>(
                      value.assistantMessageIds.filter(
                        (id: unknown): id is string => typeof id === 'string' && id.length > 0
                      )
                    ),
                  ],
                }
              : {}),
          },
        ])
    );
  } catch {
    return {};
  }
}

function assistantMessageIds(messages: readonly Message[]): string[] {
  return messages
    .filter(
      (message) =>
        message.role === 'assistant' &&
        message.metadata.userVisible !== false &&
        message.id &&
        // Status and approval rows have client-only IDs and cannot anchor history.
        message.content.some(
          (content) =>
            content.type === 'text' || content.type === 'image' || content.type === 'toolRequest'
        )
    )
    .map((message) => message.id!);
}

/** Exact transcript identities survive the optimistic user ID becoming a
 * canonical SQLite ID. Neither timestamps nor similar text identify a turn. */
export function createWorkTimingLookup(
  timings: Record<string, WorkTiming>
): (messages: readonly Message[]) => WorkTiming | undefined {
  const byAssistant = new Map<string, WorkTiming | null>();
  for (const timing of Object.values(timings))
    for (const id of timing.assistantMessageIds ?? []) {
      byAssistant.set(id, byAssistant.has(id) && byAssistant.get(id) !== timing ? null : timing);
    }
  return (messages) => {
    const input = messages.find(isTurnInput);
    if (input?.id && Object.hasOwn(timings, input.id)) return timings[input.id];
    let match: WorkTiming | undefined;
    for (const id of assistantMessageIds(messages)) {
      const candidate = byAssistant.get(id);
      if (candidate === null || (candidate && match && candidate !== match)) return undefined;
      if (candidate) match = candidate;
    }
    return match;
  };
}
/** Record wall time at prompt completion, including tool execution and waiting. */
export function finishWorkTiming(sessionId: string, messages: Message[]): void {
  const inputIndex = messages.map(isTurnInput).lastIndexOf(true);
  const input = messages[inputIndex];
  const timings = readWorkTimings(sessionId);
  const turn = inputIndex >= 0 ? messages.slice(inputIndex) : messages;
  const previous = createWorkTimingLookup(timings)(turn);
  const previousKey = previous && Object.keys(timings).find((key) => timings[key] === previous);
  const key = input?.id ?? previousKey;
  if (!key || (!previous && !input)) return;
  if (previousKey && previousKey !== key) delete timings[previousKey];
  timings[key] = {
    startedAt: previous?.startedAt ?? input!.created * 1000,
    completedAt: Date.now(),
    assistantMessageIds: [
      ...new Set([...(previous?.assistantMessageIds ?? []), ...assistantMessageIds(turn)]),
    ],
  };
  try {
    localStorage.setItem(
      prefix + sessionId,
      JSON.stringify(Object.fromEntries(Object.entries(timings).slice(-2000)))
    );
  } catch {
    /* A full/disabled local store must not interrupt a conversation. */
  }
}
export function clockDuration(milliseconds: number): string {
  const seconds = Math.max(0, Math.floor(milliseconds / 1000));
  const minutes = Math.floor(seconds / 60);
  return minutes >= 60
    ? `${Math.floor(minutes / 60)}:${String(minutes % 60).padStart(2, '0')}:${String(seconds % 60).padStart(2, '0')}`
    : `${minutes}:${String(seconds % 60).padStart(2, '0')}`;
}
