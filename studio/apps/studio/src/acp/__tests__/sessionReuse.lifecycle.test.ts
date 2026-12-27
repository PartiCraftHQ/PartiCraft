import { beforeEach, describe, expect, it, vi } from 'vitest';
import { acpChatSessionController } from '../chatSessionController';
import { acpChatSessionActions, acpChatSessionStore } from '../chatSessionStore';
import { finalizeSessionDeletion } from '../sessionDeletion';
import { acpPromptSession } from '../prompt';
import type { Message } from '../../types/message';
import { ChatState } from '../../types/chatState';

const transport = vi.hoisted(() => ({
  request: vi.fn(),
  info: vi.fn(),
  truncate: vi.fn(),
  currentDirectory: '/old-conversation',
}));
vi.mock('../acpConnection', () => ({
  getAcpClient: async () => ({
    connection: { agent: { request: transport.request } },
    particraft: {
      sessionInfo_unstable: transport.info,
      sessionConversationTruncate_unstable: transport.truncate,
    },
  }),
}));
vi.mock('../../utils/extensionErrorUtils', () => ({ showExtensionLoadResults: vi.fn() }));
vi.mock('../permissionRequests', () => ({ cancelAcpPermissionRequestsForSession: vi.fn() }));
vi.mock('../elicitationRequests', () => ({ cancelAcpElicitationRequestsForSession: vi.fn() }));
vi.mock('../prompt', () => ({ acpPromptSession: vi.fn(), acpCancelPrompt: vi.fn() }));

function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason: Error) => void;
  const promise = new Promise<T>((yes, no) => {
    resolve = yes;
    reject = no;
  });
  return { promise, resolve, reject };
}

let sequence = 0;
let sessionId: string;
let loads: ReturnType<typeof deferred<Record<string, unknown>>>[];
beforeEach(() => {
  sessionId = `reused-backend-session-${++sequence}`;
  transport.currentDirectory = '/old-conversation';
  transport.truncate.mockReset().mockResolvedValue(undefined);
  vi.mocked(acpPromptSession).mockReset().mockResolvedValue({ stopReason: 'cancelled' });
  loads = [];
  transport.info.mockReset().mockImplementation(async () => ({
    session: {
      sessionId,
      cwd: transport.currentDirectory,
      title: 'same backend ID',
      updatedAt: '2026-10-19T00:00:00Z',
    },
  }));
  transport.request.mockReset().mockImplementation(async (method: string) => {
    if (method === 'session/new') return { sessionId };
    if (method === 'session/load') {
      const load = deferred<Record<string, unknown>>();
      loads.push(load);
      return load.promise;
    }
    throw new Error(`Unexpected public ACP request: ${method}`);
  });
});

async function replaceDeletedSession() {
  finalizeSessionDeletion(sessionId);
  transport.currentDirectory = '/new-conversation';
  await acpChatSessionController.createSession('/new-conversation', []);
  expect(acpChatSessionStore.getSnapshot(sessionId)?.session?.working_dir).toBe(
    '/new-conversation'
  );
}

describe('same backend ID across confirmed delete and new ACK', () => {
  it('does not finish an old create after its acknowledged ID is deleted and created again', async () => {
    const firstInfo = deferred<{ session: { sessionId: string; cwd: string; title: string } }>();
    transport.info.mockImplementationOnce(() => firstInfo.promise);
    const originalCreate = acpChatSessionController
      .createSession('/old-conversation', [])
      .catch((error: unknown) => error);
    await vi.waitFor(() => expect(transport.info).toHaveBeenCalledOnce());
    await replaceDeletedSession();
    firstInfo.resolve({ session: { sessionId, cwd: '/old-conversation', title: 'old create' } });
    await originalCreate;
    expect(acpChatSessionStore.getSnapshot(sessionId)?.session?.working_dir).toBe(
      '/new-conversation'
    );
  });

  it('retains ordinary same-lifetime restore deduplication', async () => {
    const first = acpChatSessionController.restoreSession(sessionId);
    const second = acpChatSessionController.restoreSession(sessionId);
    await vi.waitFor(() => expect(loads).toHaveLength(1));
    loads[0].resolve({});
    await Promise.all([first, second]);
    expect(loads).toHaveLength(1);
    expect(acpChatSessionStore.getSnapshot(sessionId)?.session?.working_dir).toBe(
      '/old-conversation'
    );
  });

  it('does not send an old-directory load after its first session-info lookup crosses deletion', async () => {
    const initialInfo = deferred<{ session: { sessionId: string; cwd: string; title: string } }>();
    transport.info.mockImplementationOnce(() => initialInfo.promise);
    const old = acpChatSessionController.restoreSession(sessionId);
    await vi.waitFor(() => expect(transport.info).toHaveBeenCalledOnce());
    await replaceDeletedSession();
    initialInfo.resolve({ session: { sessionId, cwd: '/old-conversation', title: 'old' } });
    await old;
    expect(loads).toHaveLength(0);
    expect(acpChatSessionStore.getSnapshot(sessionId)?.session?.working_dir).toBe(
      '/new-conversation'
    );
  });

  it('ignores an old restore success instead of overwriting the new conversation directory', async () => {
    const old = acpChatSessionController.restoreSession(sessionId);
    await vi.waitFor(() => expect(loads).toHaveLength(1));
    await replaceDeletedSession();
    loads[0].resolve({ _meta: { workingDir: '/old-conversation' } });
    await old;
    expect(acpChatSessionStore.getSnapshot(sessionId)?.session?.working_dir).toBe(
      '/new-conversation'
    );
  });

  it('ignores an old restore failure instead of marking the new conversation failed', async () => {
    const old = acpChatSessionController.restoreSession(sessionId);
    await vi.waitFor(() => expect(loads).toHaveLength(1));
    await replaceDeletedSession();
    loads[0].reject(new Error('old conversation load failed'));
    await old;
    expect(acpChatSessionStore.getSnapshot(sessionId)?.sessionLoadError).toBeUndefined();
    expect(acpChatSessionStore.getSnapshot(sessionId)?.session?.working_dir).toBe(
      '/new-conversation'
    );
  });

  it('starts a new restore instead of joining the old lifetime in-flight promise', async () => {
    const old = acpChatSessionController.restoreSession(sessionId);
    await vi.waitFor(() => expect(loads).toHaveLength(1));
    await replaceDeletedSession();
    const current = acpChatSessionController.restoreSession(sessionId);
    try {
      await vi.waitFor(() => expect(loads).toHaveLength(2));
    } finally {
      for (const [index, load] of loads.entries())
        load.resolve({
          _meta: { workingDir: index === 0 ? '/old-conversation' : '/new-conversation' },
        });
      await Promise.all([old, current]);
    }
    expect(acpChatSessionStore.getSnapshot(sessionId)?.session?.working_dir).toBe(
      '/new-conversation'
    );
  });
});

function message(id: string): Message {
  return {
    id,
    role: 'user',
    created: 123,
    content: [{ type: 'text', text: id }],
    metadata: { userVisible: true, agentVisible: true },
  };
}

describe('same-ID editing and prompt completion ownership', () => {
  it('does not replace new messages or submit a new prompt when an old edit truncate finishes', async () => {
    await acpChatSessionController.createSession('/old-conversation', []);
    acpChatSessionActions.setMessages(sessionId, [message('old-message')]);
    const original = acpChatSessionStore.getSnapshot(sessionId);
    const truncated = deferred<void>();
    transport.truncate.mockReturnValueOnce(truncated.promise);
    const edit = acpChatSessionController.updateMessage(
      sessionId,
      'old-message',
      'edited old content',
      'edit',
      [],
      { getCurrentSnapshot: () => original, onFinish: vi.fn() }
    );
    await vi.waitFor(() => expect(transport.truncate).toHaveBeenCalledOnce());
    await replaceDeletedSession();
    acpChatSessionActions.setMessages(sessionId, [message('new-message')]);
    truncated.resolve();
    await edit;
    expect(acpChatSessionStore.getSnapshot(sessionId)?.messages.map((item) => item.id)).toEqual([
      'new-message',
    ]);
    expect(acpChatSessionStore.getSnapshot(sessionId)?.chatState).toBe(ChatState.Idle);
    expect(acpPromptSession).not.toHaveBeenCalled();
  });

  it('keeps ordinary same-lifetime editing and submission working', async () => {
    await acpChatSessionController.createSession('/old-conversation', []);
    acpChatSessionActions.setMessages(sessionId, [message('old-message')]);
    const original = acpChatSessionStore.getSnapshot(sessionId);
    await acpChatSessionController.updateMessage(
      sessionId,
      'old-message',
      'normal edited content',
      'edit',
      [],
      { getCurrentSnapshot: () => original, onFinish: vi.fn() }
    );
    expect(transport.truncate).toHaveBeenCalledOnce();
    expect(acpPromptSession).toHaveBeenCalledOnce();
  });

  it('does not finish an old prompt against the new same-ID snapshot', async () => {
    await acpChatSessionController.createSession('/old-conversation', []);
    const pending = deferred<Awaited<ReturnType<typeof acpPromptSession>>>();
    vi.mocked(acpPromptSession).mockReturnValueOnce(pending.promise);
    const onFinish = vi.fn();
    const old = acpChatSessionController.submitMessage(sessionId, message('old-message'), {
      getCurrentSnapshot: () => acpChatSessionStore.getSnapshot(sessionId),
      onFinish,
    });
    await vi.waitFor(() => expect(acpPromptSession).toHaveBeenCalledOnce());
    await replaceDeletedSession();
    acpChatSessionActions.setMessages(sessionId, [message('new-message')]);
    pending.resolve({ stopReason: 'cancelled' });
    await old;
    expect(acpChatSessionStore.getSnapshot(sessionId)?.messages.map((item) => item.id)).toEqual([
      'new-message',
    ]);
    expect(onFinish).not.toHaveBeenCalled();
  });
});
