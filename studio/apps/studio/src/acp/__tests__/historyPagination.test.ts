import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { createAcpSessionNotificationAdapter } from '../sessionNotificationAdapter';
import { agentHistoryPage } from '../agentHistory';
import { acpLoadSession, ensureAcpSessionActivated } from '../sessions';
import { loadEarlierHistory, loadHistoryThroughMessage } from '../historyPagination';
import {
  acpChatSessionActions as actions,
  acpChatSessionStore as store,
} from '../chatSessionStore';
import { handleAcpSessionNotification } from '../chatNotifications';
import { ChatState } from '../../types/chatState';
import type { HistoryPage } from '../../sessionHistory';
import type { Message } from '../../types/message';

const transport = vi.hoisted(() => ({ request: vi.fn(), info: vi.fn(), page: vi.fn() }));
const client = {
  connection: { agent: { request: transport.request } },
  particraft: { sessionInfo_unstable: transport.info },
};
vi.mock('../acpConnection', () => ({ getAcpClient: async () => client }));
let sessionId: string;
let sequence = 0;
const message = (id: string): Message => ({
  id,
  created: 1,
  role: 'assistant',
  content: [{ type: 'text', text: id }],
  metadata: { userVisible: true, agentVisible: true },
});
const page = (ids: string[], more = true): HistoryPage => ({
  messages: ids.map(message),
  bytes: 500,
  oversized: false,
  nextCursor: more ? { created: 1, rowId: 10, snapshotMaxId: 100 } : null,
});

beforeEach(() => {
  sessionId = `history-${++sequence}`;
  Object.assign(window.electron, { sessionHistory: { page: transport.page } });
  transport.page.mockReset();
  transport.request.mockReset();
  transport.info.mockReset().mockResolvedValue({ session: { sessionId, cwd: '/qa', title: 'QA' } });
});
afterEach(() => {
  delete (window.electron as Partial<typeof window.electron>).sessionHistory;
  actions.deleteSnapshot(sessionId);
});

describe('paged display and independent Agent restoration', () => {
  it('does not request a full ACP replay on switch and restores the Agent once before use without replacing displayed rows', async () => {
    transport.page.mockResolvedValue(page(['recent']));
    const result = await acpLoadSession(sessionId);
    expect(transport.request).not.toHaveBeenCalled();
    expect(result.historyPage?.messages[0].id).toBe('recent');
    actions.applyHistoryPage(sessionId, result.historyPage!);
    transport.request.mockImplementation(async () => {
      await handleAcpSessionNotification({
        sessionId,
        update: {
          sessionUpdate: 'agent_message_chunk',
          content: { type: 'text', text: 'old replay' },
          _meta: { particraft: { messageId: 'old' } },
        },
      });
      return {};
    });
    await Promise.all([ensureAcpSessionActivated(sessionId), ensureAcpSessionActivated(sessionId)]);
    await ensureAcpSessionActivated(sessionId);
    expect(transport.request).toHaveBeenCalledTimes(1);
    expect(transport.request).toHaveBeenCalledWith('session/load', {
      sessionId,
      cwd: '/qa',
      mcpServers: [],
      _meta: { replayTail: 1 },
    });
    expect(store.getSnapshot(sessionId)?.messages.map((m) => m.id)).toEqual(['recent']);
  });

  it('keeps remote history on its own ACP authority', async () => {
    transport.page.mockResolvedValue(null);
    transport.request.mockResolvedValue({});
    const result = await acpLoadSession(sessionId);
    expect(result.historyPage).toBeUndefined();
    expect(transport.request).toHaveBeenCalledWith('session/load', {
      sessionId,
      cwd: '/qa',
      mcpServers: [],
    });
  });

  it('coalesces requests and preserves live appends and updated duplicates while prepending', async () => {
    actions.applyHistoryPage(sessionId, page(['recent']));
    let resolve!: (page: HistoryPage) => void;
    transport.page.mockImplementation(
      () =>
        new Promise<HistoryPage>((yes) => {
          resolve = yes;
        })
    );
    const pending = loadEarlierHistory(sessionId);
    const alsoPending = loadEarlierHistory(sessionId);
    actions.setMessages(sessionId, [message('recent'), message('live')]);
    resolve(page(['old', 'recent'], false));
    await Promise.all([pending, alsoPending]);
    expect(transport.page).toHaveBeenCalledTimes(1);
    expect(store.getSnapshot(sessionId)?.messages.map((m) => m.id)).toEqual([
      'old',
      'recent',
      'live',
    ]);
    expect(store.getSnapshot(sessionId)?.history?.nextCursor).toBeNull();
  });

  it('keeps all ten ID-less calls, their replies and the STEP receipt across overlapping pages', async () => {
    const updates = Array.from({ length: 10 }, (_, n) => {
      const toolCallId = 'call-' + n;
      return [
        { sessionUpdate: 'tool_call', title: 'build', toolCallId, status: 'in_progress' },
        {
          sessionUpdate: 'tool_call_update',
          toolCallId,
          status: n === 2 ? 'failed' : 'completed',
          rawOutput: n === 9 ? { deliverable_files: [{ path: 'models/part.step' }] } : {},
        },
      ];
    }).flat();
    const rows = agentHistoryPage({
      sessionId,
      cwd: '/qa',
      _meta: { historyPage: { updates, bytes: 500, oversized: false, nextCursor: null } },
    })!.messages;
    expect(rows).toHaveLength(20);
    expect(rows.every((row) => !row.id)).toBe(true);
    const history = [{ ...message('question'), role: 'user' as const }, ...rows, message('answer')];
    const overlapping = (start: number, end?: number) =>
      history.slice(start, end).map((row) =>
        row.id ? row : { ...row, id: '', created: row.created + 1 }
      );
    actions.applyHistoryPage(sessionId, { ...page([]), messages: history.slice(17) });
    transport.page
      .mockResolvedValueOnce({ ...page([]), messages: overlapping(7) })
      .mockResolvedValueOnce({ ...page([], false), messages: history.slice(0, 12) });
    await loadEarlierHistory(sessionId);
    await loadEarlierHistory(sessionId);
    const merged = store.getSnapshot(sessionId)!.messages;
    expect(merged).toHaveLength(22);
    expect(merged.map((row) => row.content)).toEqual(history.map((row) => row.content));
    expect(merged[20].content[0]).toMatchObject({
      type: 'toolResponse',
      id: 'call-9',
      metadata: { rawOutput: { deliverable_files: [{ path: 'models/part.step' }] } },
    });
    expect(merged[20].created).toBe(rows[19].created);
  });

  it('keeps unrelated anonymous messages even when their text and timestamps match', () => {
    const anonymous = { ...message('same'), id: null };
    actions.applyHistoryPage(sessionId, { ...page([]), messages: [anonymous] });
    actions.applyHistoryPage(sessionId, { ...page([]), messages: [anonymous] }, true);
    expect(store.getSnapshot(sessionId)?.messages).toHaveLength(2);
  });

  it('discards an old page after a transcript reset and allows explicit search to reach the beginning', async () => {
    actions.applyHistoryPage(sessionId, page(['recent']));
    let resolve!: (page: HistoryPage) => void;
    transport.page.mockImplementationOnce(
      () =>
        new Promise<HistoryPage>((yes) => {
          resolve = yes;
        })
    );
    const pending = loadEarlierHistory(sessionId);
    actions.setMessages(sessionId, []);
    resolve(page(['obsolete'], false));
    await pending;
    expect(store.getSnapshot(sessionId)?.messages).toEqual([]);
    actions.applyHistoryPage(sessionId, page(['recent']));
    transport.page
      .mockResolvedValueOnce(page(['middle']))
      .mockResolvedValueOnce(page(['first'], false));
    await loadHistoryThroughMessage(sessionId, 'first');
    expect(store.getSnapshot(sessionId)?.messages.map((m) => m.id)).toEqual([
      'first',
      'middle',
      'recent',
    ]);
    expect(store.getSnapshot(sessionId)?.chatState).toBe(ChatState.Idle);
  });
});

it('bounds independent Agent replay and uses its cursor for one older page', async () => {
  vi.stubGlobal('appConfig', { get: () => true });
  try {
    const updates = Array.from({ length: 10000 }, (_, i) => ({
      sessionUpdate: i % 2 ? ('agent_message_chunk' as const) : ('user_message_chunk' as const),
      content: { type: 'text' as const, text: String(i) },
      _meta: { particraft: { messageId: String(i) } },
    }));
    const baseline = createAcpSessionNotificationAdapter();
    const start = performance.now();
    for (const update of updates) baseline.apply({ sessionId, update });
    const count = baseline.getMessages().length;
    const replayMs = performance.now() - start;
    expect(count).toBe(10000);
    transport.info.mockImplementation(({ _meta }) => {
      const { turns, before } = _meta.historyWindow;
      expect(turns).toBe(3);
      expect(_meta.historyWindow).not.toHaveProperty('messages');
      const messages = turns * 2;
      const end = before?.rowId ?? updates.length;
      return {
        session: {
          sessionId,
          cwd: '/qa',
          _meta: {
            historyPage: {
              updates: updates.slice(end - messages, end),
              bytes: 8000,
              oversized: false,
              nextCursor: { created: 1, rowId: end - messages, snapshotMaxId: updates.length },
            },
          },
        },
      };
    });
    const opened = performance.now();
    const result = await acpLoadSession(sessionId);
    const openMs = performance.now() - opened;
    expect(result.historyPage?.messages).toHaveLength(6);
    expect(result.historyPage?.messages[0].id).toBe('9994');
    expect(transport.request).not.toHaveBeenCalled();
    actions.applyHistoryPage(sessionId, result.historyPage!);
    const scroll = performance.now();
    await Promise.all([loadEarlierHistory(sessionId), loadEarlierHistory(sessionId)]);
    console.info(
      JSON.stringify({ count, replayMs, first: 6, openMs, prependMs: performance.now() - scroll })
    );
    expect(transport.info).toHaveBeenCalledTimes(2);
    expect(store.getSnapshot(sessionId)?.messages[0].id).toBe('9988');
    expect(store.getSnapshot(sessionId)?.messages).toHaveLength(12);
    await loadHistoryThroughMessage(sessionId, '9980');
    expect(transport.info).toHaveBeenCalledTimes(4);
    expect(store.getSnapshot(sessionId)?.messages[0].id).toBe('9976');
  } finally {
    vi.unstubAllGlobals();
  }
});
