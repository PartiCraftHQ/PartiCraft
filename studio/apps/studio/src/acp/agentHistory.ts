import type { SessionInfo, SessionNotification } from '@agentclientprotocol/sdk';
import {
  HISTORY_PAGE_BYTES,
  HISTORY_PAGE_TURNS,
  type HistoryCursor,
  type HistoryPage,
} from '../sessionHistory';
import { createAcpSessionNotificationAdapter } from './sessionNotificationAdapter';

export function historyRequest(sessionId: string, before?: HistoryCursor) {
  return {
    sessionId,
    _meta: {
      historyWindow: { turns: HISTORY_PAGE_TURNS, bytes: HISTORY_PAGE_BYTES, before },
    },
  };
}

// The local Agent groups complete turns, including tool updates, in chronological
// order. Older hosts ignore the request extension and retain normal ACP replay.
export function agentHistoryPage(info: SessionInfo): HistoryPage | null {
  const page = info._meta?.historyPage as
    (Omit<HistoryPage, 'messages'> & { updates: SessionNotification['update'][] }) | undefined;
  if (!page) return null;
  const { updates, ...header } = page;
  const adapter = createAcpSessionNotificationAdapter();
  for (const update of updates) {
    for (const change of adapter.apply({ sessionId: info.sessionId, update })) {
      if (change.type === 'tokenState')
        header.tokenState = { ...header.tokenState, ...change.tokenState };
    }
  }
  return { ...header, messages: adapter.getMessages() };
}
