import type { Message } from '../types/message';
import { acpChatSessionActions, acpChatSessionStore } from './chatSessionStore';
import { captureSessionLifecycle, isCurrentSessionLifecycle } from './sessionLifecycle';

import { getAcpClient } from './acpConnection';
import { agentHistoryPage, historyRequest } from './agentHistory';

const pendingPages = new Map<string, { generation: number; promise: Promise<void> }>();

export async function loadEarlierHistory(
  sessionId: string,
  beforePrepend?: (messages: Message[]) => void
): Promise<void> {
  const generation = captureSessionLifecycle(sessionId);
  const pending = pendingPages.get(sessionId);
  if (pending?.generation === generation) return pending.promise;
  const cursor = acpChatSessionStore.getSnapshot(sessionId)?.history?.nextCursor;
  if (!cursor) return;
  const promise = (async () => {
    let page;
    if (window.appConfig?.get('PARTICRAFT_INDEPENDENT_AGENT') === true) {
      const client = await getAcpClient();
      const { session } = await client.particraft.sessionInfo_unstable(
        historyRequest(sessionId, cursor)
      );
      page = agentHistoryPage(session);
    } else {
      page = await window.electron.sessionHistory.page(sessionId, cursor);
    }
    if (!isCurrentSessionLifecycle(sessionId, generation)) return;
    // A reset or a newer load owns the transcript now. Do not revive old rows.
    if (acpChatSessionStore.getSnapshot(sessionId)?.history?.nextCursor !== cursor) return;
    if (!page) throw new Error('Local history is no longer available');
    beforePrepend?.(page.messages);
    acpChatSessionActions.applyHistoryPage(sessionId, page, true);
  })();
  pendingPages.set(sessionId, { generation, promise });
  try {
    await promise;
  } finally {
    if (pendingPages.get(sessionId)?.promise === promise) pendingPages.delete(sessionId);
  }
}

export async function loadHistoryThroughMessage(
  sessionId: string,
  messageId?: string,
  toolId?: string
): Promise<void> {
  const generation = captureSessionLifecycle(sessionId);
  while (isCurrentSessionLifecycle(sessionId, generation)) {
    const snapshot = acpChatSessionStore.getSnapshot(sessionId);
    if (!snapshot?.history?.nextCursor) return;
    if (messageId && snapshot.messages.some((message) => message.id === messageId)) return;
    if (
      toolId &&
      snapshot.messages.some((message) =>
        message.content.some((content) => content.type === 'toolRequest' && content.id === toolId)
      )
    )
      return;
    await loadEarlierHistory(sessionId);
  }
}
