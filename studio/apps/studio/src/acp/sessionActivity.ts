import { AppEvents } from '../constants/events';
import { ChatState } from '../types/chatState';

type Activity = 'idle' | 'loading' | 'streaming' | 'error';
const activity = new Map<string, Activity>();

export function initialSessionStatuses() {
  return new Map(
    Array.from(
      activity,
      ([id, streamState]) => [id, { streamState, hasUnreadActivity: false }] as const
    )
  );
}

// The store outlives individual chat views. Only publish transitions, including
// completion of a background prompt whose view has already unmounted.
export function publishActivity(sessionId: string, state: ChatState, error?: string) {
  let streamState: Activity = 'idle';
  if (state === ChatState.LoadingConversation) streamState = 'loading';
  else if (
    state === ChatState.Streaming ||
    state === ChatState.Thinking ||
    state === ChatState.Compacting
  )
    streamState = 'streaming';
  else if (error) streamState = 'error';
  if ((activity.get(sessionId) ?? 'idle') === streamState) return;
  if (streamState === 'idle') activity.delete(sessionId);
  else activity.set(sessionId, streamState);
  if (typeof window !== 'undefined') {
    window.dispatchEvent(
      new CustomEvent(AppEvents.SESSION_STATUS_UPDATE, {
        detail: { sessionId, streamState },
      })
    );
  }
}
