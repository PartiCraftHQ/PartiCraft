import type { Message } from './types/message';
import type { TokenState } from './types/chat';
import type { Recipe } from './recipe';

export const HISTORY_PAGE_TURNS = 3;
export const HISTORY_PAGE_BYTES = 256 * 1024;

export interface HistoryCursor {
  created: number;
  rowId: number;
  snapshotMaxId: number;
}

export interface HistoryPage {
  messages: Message[];
  nextCursor: HistoryCursor | null;
  bytes: number;
  oversized: boolean;
  requiresActivation?: boolean;
  meta?: { recipe?: Recipe | null; userRecipeValues?: Record<string, string> | null };
  tokenState?: Partial<TokenState>;
}

export interface SessionHistoryAPI {
  page(sessionId: string, before?: HistoryCursor): Promise<HistoryPage | null>;
}

export function isUserTurnBoundary(message: Message): boolean {
  if (message.role !== 'user' || message.metadata.userVisible === false) {
    return false;
  }
  if (message.content.length === 0) {
    return false;
  }
  return !message.content.every(
    (item) => item.type === 'toolResponse' || item.type === 'actionRequired'
  );
}

// A cached page ends immediately before the currently mounted slice.
export function historyStart(messages: Message[], end = messages.length): number {
  let turns = 0;
  for (let i = end - 1; i >= 0; i--) {
    if (isUserTurnBoundary(messages[i]) && ++turns === HISTORY_PAGE_TURNS) return i;
  }
  return 0;
}
