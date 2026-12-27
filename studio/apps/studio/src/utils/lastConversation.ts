import { isConfirmedDeletedSession } from '../acp/sessionDeletion';

const key = 'particraft.last-conversation';

/** Remember only a conversation the user actually viewed in this window. */
export function rememberConversation(pathname: string, search: string): void {
  if (pathname !== '/pair') return;
  const sessionId = new URLSearchParams(search).get('resumeSessionId');
  if (!sessionId || isConfirmedDeletedSession(sessionId)) return;
  try {
    window.sessionStorage.setItem(key, sessionId);
  } catch { /* A blocked cache must not prevent navigation. */ }
}

export function lastConversationUrl(): string {
  try {
    const sessionId = window.sessionStorage.getItem(key);
    if (sessionId && !isConfirmedDeletedSession(sessionId)) {
      return `/pair?${new URLSearchParams({ resumeSessionId: sessionId })}`;
    }
  } catch { /* Fall back to the welcome page if this window has no saved route. */ }
  return '/';
}
