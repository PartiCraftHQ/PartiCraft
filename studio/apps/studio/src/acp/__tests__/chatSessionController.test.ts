import { beforeEach, describe, expect, it, vi } from 'vitest';
import { act, renderHook } from '@testing-library/react';
import { IntlTestWrapper } from '../../i18n/test-utils';
import { useChatSession } from '../../hooks/useChatSession';
import { toastError } from '../../toasts';
import { turnNotice } from '../turnNotice';
import {
  chatDraftKey, decodeDraftText, encodeDraftText, readCurrentChatDraft, writeChatDraft,
} from '../../utils/chatDraftStorage';
import type { Message } from '../../types/message';
import { ChatState } from '../../types/chatState';
import type { Session } from '../../types/session';
import { acpChatSessionController, PROMPT_CANCELLATION_TIMEOUT_MS } from '../chatSessionController';
import {
  acpChatSessionActions,
  acpChatSessionStore,
  type AcpChatSessionSnapshot,
} from '../chatSessionStore';
import { acpCancelPrompt, acpPromptSession } from '../prompt';
import { resumeEvidence } from '../evidence';
import {
  acpLoadSession,
  acpGetSessionListItem,
  acpTruncateSessionConversation,
  isAcpSessionLoadInFlight,
  ensureAcpSessionActivated,
  sessionInfoToSession,
} from '../sessions';

vi.mock('../../utils/extensionErrorUtils', () => ({
  showExtensionLoadResults: vi.fn(),
}));

vi.mock('../chatSessionStore', () => ({
  useAcpChatSessionSnapshot: vi.fn(),
  acpChatSessionStore: {
    getSnapshot: vi.fn(),
    subscribe: vi.fn(),
  },
  acpChatSessionActions: {
    applyHistoryPage: vi.fn(),
    startSessionLoad: vi.fn(),
    finishSessionLoad: vi.fn(),
    failSessionLoad: vi.fn(),
    startPromptAttempt: vi.fn(),
    finishPromptAttemptIfCurrent: vi.fn(),
    isCurrentPromptAttempt: vi.fn(),
    setMessages: vi.fn(),
    addPendingLocalSteerMessage: vi.fn(),
    clearActivePromptAttempt: vi.fn(),
    startPromptCancellation: vi.fn(),
    clearPromptCancellation: vi.fn(),
    restorePromptCancellation: vi.fn(),
    waitForPromptCancellation: vi.fn(),
    setChatState: vi.fn(),
    setSessionMetadata: vi.fn(),
    setSessionLoadError: vi.fn(),
  },
}));

vi.mock('../sessions', () => ({
  acpGetSessionListItem: vi.fn(),
  ensureAcpSessionActivated: vi.fn().mockResolvedValue(undefined),
  acpLoadSession: vi.fn(),
  isAcpSessionLoadInFlight: vi.fn(),
  sessionInfoToSession: vi.fn(),
  acpForkSession: vi.fn(),
  acpTruncateSessionConversation: vi.fn(),
}));

vi.mock('../prompt', () => ({
  acpCancelPrompt: vi.fn(),
  acpPromptSession: vi.fn(),
}));

vi.mock('../evidence', () => ({
  selectEvidence: vi.fn(),
  resumeEvidence: vi.fn().mockResolvedValue(undefined),
}));
vi.mock('../../toasts', () => ({ toastError: vi.fn() }));

const SESSION_ID = 'session-1';

function userMessage(): Message & { id: string } {
  return {
    id: 'message-1',
    role: 'user',
    created: 123,
    content: [{ type: 'text', text: 'Hello' }],
    metadata: { userVisible: true, agentVisible: true },
  };
}

function loadedSession(): Session {
  return {
    id: SESSION_ID,
    name: 'Loaded session',
    created_at: '2026-01-01T00:00:00Z',
    updated_at: '2026-01-01T00:00:00Z',
    working_dir: '/tmp',
    message_count: 0,
    extension_data: {},
    source: 'test',
  } as Session;
}

function mockLoadResult() {
  return {
    sessionInfo: {
      sessionId: SESSION_ID,
      cwd: '/tmp',
      title: 'Loaded session',
      updatedAt: '2026-01-01T00:00:00Z',
    },
    response: {},
    meta: {},
  } as Awaited<ReturnType<typeof acpLoadSession>>;
}

function snapshotWithActivePrompt(activePromptAttemptId: string | null): AcpChatSessionSnapshot {
  return {
    session: undefined,
    messages: [],
    tokenState: {
      inputTokens: 0,
      outputTokens: 0,
      totalTokens: 0,
      accumulatedInputTokens: 0,
      accumulatedOutputTokens: 0,
      accumulatedTotalTokens: 0,
    },
    notifications: [],
    progressMessage: undefined,
    chatState: activePromptAttemptId ? ChatState.Streaming : ChatState.Idle,
    sessionLoadError: undefined,
    activePromptAttemptId,
    activeRunId: activePromptAttemptId ? 'run-1' : null,
    pendingCancelPromptAttemptId: null,
  };
}

function pendingToolPermissionMessage(): Message & { id: string } {
  return {
    id: 'permission-message-1',
    role: 'assistant',
    created: 124,
    content: [
      {
        type: 'toolConfirmationRequest',
        id: 'tool-call-1',
        toolName: 'developer__shell',
        arguments: {},
        prompt: null,
      },
    ],
    metadata: { userVisible: true, agentVisible: true },
  };
}

describe('acpChatSessionController.loadSession', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(acpChatSessionStore.getSnapshot).mockReturnValue(undefined);
    vi.mocked(acpLoadSession).mockResolvedValue(mockLoadResult());
    vi.mocked(sessionInfoToSession).mockReturnValue(loadedSession());
  });

  it('starts a fresh session load before ACP replays notifications', async () => {
    vi.mocked(isAcpSessionLoadInFlight).mockReturnValue(false);

    await acpChatSessionController.loadSession(SESSION_ID);

    expect(acpChatSessionActions.startSessionLoad).toHaveBeenCalledWith(SESSION_ID);
    expect(acpLoadSession).toHaveBeenCalledWith(SESSION_ID);
    expect(acpChatSessionActions.finishSessionLoad).toHaveBeenCalledWith(
      SESSION_ID,
      loadedSession()
    );
  });

  it('does not reset replay state when joining an in-flight session load', async () => {
    vi.mocked(isAcpSessionLoadInFlight).mockReturnValue(true);

    await acpChatSessionController.loadSession(SESSION_ID);

    expect(acpChatSessionActions.startSessionLoad).not.toHaveBeenCalled();
    expect(acpLoadSession).toHaveBeenCalledWith(SESSION_ID);
    expect(acpChatSessionActions.finishSessionLoad).toHaveBeenCalledWith(
      SESSION_ID,
      loadedSession()
    );
  });

  it('retries a failed cached session load', async () => {
    vi.mocked(acpChatSessionStore.getSnapshot).mockReturnValue({
      ...snapshotWithActivePrompt(null),
      session: loadedSession(),
      sessionLoadError: 'Sign in to your provider, then try again.',
    });
    vi.mocked(isAcpSessionLoadInFlight).mockReturnValue(false);

    await acpChatSessionController.loadSession(SESSION_ID);

    expect(acpChatSessionActions.startSessionLoad).toHaveBeenCalledWith(SESSION_ID);
    expect(acpLoadSession).toHaveBeenCalledWith(SESSION_ID);
  });

  it('restores a cached session from the server', async () => {
    vi.mocked(acpChatSessionStore.getSnapshot).mockReturnValue({
      ...snapshotWithActivePrompt(null),
      session: loadedSession(),
    });
    vi.mocked(isAcpSessionLoadInFlight).mockReturnValue(false);

    await acpChatSessionController.restoreSession(SESSION_ID);

    expect(acpChatSessionActions.startSessionLoad).toHaveBeenCalledWith(SESSION_ID);
    expect(acpLoadSession).toHaveBeenCalledWith(SESSION_ID);
    expect(acpChatSessionActions.finishSessionLoad).toHaveBeenCalledWith(
      SESSION_ID,
      loadedSession()
    );
  });

  it('restores saved confirmations even if the decision is outside the visible history page', async () => {
    const historyPage = {
      messages: [],
      nextCursor: null,
      bytes: 0,
      oversized: false,
      requiresActivation: true,
    };
    vi.mocked(acpLoadSession).mockResolvedValue({ ...mockLoadResult(), historyPage });
    await acpChatSessionController.loadSession(SESSION_ID);
    expect(acpChatSessionActions.applyHistoryPage).toHaveBeenCalledWith(SESSION_ID, historyPage);
    expect(ensureAcpSessionActivated).toHaveBeenCalledWith(SESSION_ID);
  });

  it('reattaches an active run on reconnect while preserving the loaded history boundary', async () => {
    vi.mocked(acpChatSessionStore.getSnapshot).mockReturnValue({
      ...snapshotWithActivePrompt('active'),
      session: loadedSession(),
      messages: [userMessage()],
      history: { nextCursor: { created: 10, rowId: 1, snapshotMaxId: 10 } },
    });
    await acpChatSessionController.restoreSession(SESSION_ID);
    expect(acpLoadSession).toHaveBeenCalledWith(SESSION_ID, true);
    expect(acpChatSessionActions.finishSessionLoad).toHaveBeenCalledWith(
      SESSION_ID,
      loadedSession(),
      {
        firstMessageId: 'message-1',
        nextCursor: { created: 10, rowId: 1, snapshotMaxId: 10 },
      }
    );
  });
});

describe('acpChatSessionController.stop', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(acpCancelPrompt).mockResolvedValue(undefined);
  });

  it('marks cancellation pending while clearing visible prompt activity', () => {
    vi.mocked(acpChatSessionStore.getSnapshot).mockReturnValue(
      snapshotWithActivePrompt('attempt-1')
    );

    acpChatSessionController.stop(SESSION_ID);

    expect(acpChatSessionActions.startPromptCancellation).toHaveBeenCalledWith(
      SESSION_ID,
      'attempt-1'
    );
    expect(acpCancelPrompt).toHaveBeenCalledWith(SESSION_ID);
  });
});

describe('acpChatSessionController.submitMessage', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(acpChatSessionStore.getSnapshot).mockReturnValue(snapshotWithActivePrompt(null));
    vi.mocked(acpPromptSession).mockResolvedValue({ stopReason: 'cancelled' } as never);
    vi.mocked(acpChatSessionActions.clearPromptCancellation).mockReturnValue(undefined);
    vi.mocked(acpChatSessionActions.finishPromptAttemptIfCurrent).mockReturnValue(true);
  });

  it('requests archive sync for the completed turn’s workspace without waiting for disk I/O', async () => {
    const original = window.electron.projects;
    const autoSyncArchive = vi.fn(() => new Promise<void>(() => {}));
    window.electron.projects = { ...original, autoSyncArchive };
    try {
      const before = { ...snapshotWithActivePrompt(null), session: loadedSession() };
      vi.mocked(acpChatSessionStore.getSnapshot).mockReturnValue(before);
      vi.mocked(acpPromptSession).mockResolvedValueOnce({ stopReason: 'end_turn' } as never);
      await acpChatSessionController.submitMessage(SESSION_ID, userMessage(), {
        getCurrentSnapshot: () => before,
        onFinish: vi.fn(),
      });
      expect(autoSyncArchive).toHaveBeenCalledExactlyOnceWith(before.session.working_dir);
    } finally {
      window.electron.projects = original;
    }
  });

  it('permanently revokes both preflight and final authorization even after the barrier clears', async () => {
    let finish!: () => void;
    const pending = new Promise<void>(resolve => { finish = resolve; });
    vi.mocked(acpPromptSession).mockImplementationOnce(async () => {
      await pending;
      return { stopReason: 'cancelled' } as never;
    });
    vi.mocked(acpChatSessionActions.isCurrentPromptAttempt).mockReturnValue(true);
    const request = acpChatSessionController.submitMessage(SESSION_ID, userMessage(), {
      isFirstTurn: true, getCurrentSnapshot: () => undefined, onFinish: vi.fn(),
    });
    const [, attempt] = vi.mocked(acpChatSessionActions.startPromptAttempt).mock.calls[0];
    const [, , , validate, options] = vi.mocked(acpPromptSession).mock.calls[0];
    vi.mocked(acpChatSessionStore.getSnapshot).mockReturnValue(snapshotWithActivePrompt(attempt));
    expect(await validate!()).toBe(true);
    acpChatSessionController.stop(SESSION_ID);
    vi.mocked(acpChatSessionStore.getSnapshot).mockReturnValue(snapshotWithActivePrompt('new'));
    expect(await validate!()).toBe(false);
    expect(await options!.authorizeDispatch!()).toBe(false);
    finish();
    await request;
  });

  it('clears a pending cancellation barrier when the original prompt settles', async () => {
    vi.mocked(acpChatSessionActions.clearPromptCancellation).mockReturnValueOnce(
      snapshotWithActivePrompt(null)
    );
    const onFinish = vi.fn();

    await acpChatSessionController.submitMessage(SESSION_ID, userMessage(), {
      getCurrentSnapshot: () => snapshotWithActivePrompt(null),
      onFinish,
    });

    expect(acpChatSessionActions.clearPromptCancellation).toHaveBeenCalledWith(
      SESSION_ID,
      expect.any(String)
    );
    expect(acpChatSessionActions.finishPromptAttemptIfCurrent).not.toHaveBeenCalled();
    expect(onFinish).not.toHaveBeenCalled();
  });

  it('shows a diagnostic when a completed prompt has no visible agent output', async () => {
    const before = snapshotWithActivePrompt(null);
    const after = {
      ...before,
      messages: [
        {
          id: 'assistant-message-1',
          role: 'assistant' as const,
          created: 124,
          content: [{ type: 'thinking' as const, signature: 'test', thinking: 'hidden' }],
          metadata: { userVisible: true, agentVisible: true },
        },
      ],
    };
    vi.mocked(acpChatSessionStore.getSnapshot).mockReturnValue(before);
    vi.mocked(acpPromptSession).mockImplementation(async () => {
      vi.mocked(acpChatSessionStore.getSnapshot).mockReturnValue(after);
      return { stopReason: 'end_turn' } as never;
    });
    vi.mocked(acpChatSessionActions.finishPromptAttemptIfCurrent).mockReturnValue(true);
    const onFinish = vi.fn();

    await acpChatSessionController.submitMessage(SESSION_ID, userMessage(), {
      getCurrentSnapshot: () => after,
      onFinish,
    });

    expect(acpChatSessionActions.setMessages).toHaveBeenCalledWith(
      SESSION_ID,
      expect.arrayContaining([
        expect.objectContaining({
          content: [
            expect.objectContaining({
              notificationType: 'turnError',
              msg: expect.stringMatching(/未收到完整回复|reply was incomplete/i),
            }),
          ],
        }),
      ])
    );
    expect(onFinish).toHaveBeenCalledExactlyOnceWith(expect.any(String), expect.stringMatching(/回复意外中断|Response interrupted/));
  });

  it('rejects while a cancellation barrier is pending', async () => {
    vi.mocked(acpChatSessionStore.getSnapshot).mockReturnValue({
      ...snapshotWithActivePrompt(null),
      pendingCancelPromptAttemptId: 'attempt-1',
    });

    await expect(
      acpChatSessionController.submitMessage(SESSION_ID, userMessage(), {
        getCurrentSnapshot: () => snapshotWithActivePrompt(null),
        onFinish: vi.fn(),
      })
    ).rejects.toThrow('Cannot submit while prompt cancellation is pending');

    expect(acpChatSessionActions.startPromptAttempt).not.toHaveBeenCalled();
    expect(acpPromptSession).not.toHaveBeenCalled();
  });

  function assistant(id: string, content: Message['content']): Message {
    return {
      id,
      role: 'assistant',
      content,
      created: 124,
      metadata: { userVisible: true, agentVisible: true },
    };
  }

  async function finishWith(
    messages: Message[],
    stopReason = 'end_turn',
    stale?: AcpChatSessionSnapshot,
    onComplete = vi.fn()
  ) {
    const after = { ...snapshotWithActivePrompt(null), messages };
    vi.mocked(acpPromptSession).mockImplementation(async () => {
      vi.mocked(acpChatSessionStore.getSnapshot).mockReturnValue(after);
      return { stopReason } as never;
    });
    await acpChatSessionController.submitMessage(SESSION_ID, userMessage(), {
      getCurrentSnapshot: () => stale ?? after,
      onFinish: vi.fn(),
      onComplete,
      incompleteResponseMessage: '未收到完整回复。',
    });
    return after;
  }

  const probe = () =>
    assistant('probe', [
      {
        type: 'toolRequest',
        id: 'probe-call',
        toolCall: { status: 'success', value: { name: 'run_native_geometry', arguments: {} } },
      },
    ]);
  const reasoning = () =>
    assistant('reasoning', [{ type: 'thinking', signature: '', thinking: 'Continue modeling' }]);
  const commentary = () => {
    const message = assistant('public-progress', [
      { type: 'text', text: '已读取模型，正在核对尺寸。\nPROGRESS-END' },
    ]);
    message.metadata.messageChannel = 'commentary';
    return message;
  };

  it('reports a completed reply once using the prompt identity', async () => {
    const onComplete = vi.fn();
    await finishWith(
      [probe(), assistant('answer', [{ type: 'text', text: '已保存模型。' }])],
      'end_turn',
      undefined,
      onComplete
    );
    expect(onComplete).toHaveBeenCalledExactlyOnceWith(expect.any(String));
  });

  it.each(['cancelled', 'max_tokens', 'refusal'])(
    'does not mark %s as complete',
    async (reason) => {
      const onComplete = vi.fn();
      await finishWith(
        [assistant('answer', [{ type: 'text', text: '未完成。' }])],
        reason,
        undefined,
        onComplete
      );
      expect(onComplete).not.toHaveBeenCalled();
    }
  );

  it.each(['error', 'commentary', 'reasoning', 'no-output'] as const)(
    'does not badge %s output',
    async (kind) => {
      const onComplete = vi.fn();
      const error = assistant('failure', [{ type: 'text', text: '请求失败。' }]);
      error.metadata.messageError = true;
      const messages =
        kind === 'error'
          ? [error]
          : kind === 'commentary'
            ? [commentary()]
            : kind === 'reasoning'
              ? [probe(), reasoning()]
              : [];
      await finishWith(messages, 'end_turn', undefined, onComplete);
      expect(onComplete).not.toHaveBeenCalled();
    }
  );

  it('diagnoses explicit commentary-only completion while preserving work and never retrying', async () => {
    await finishWith([commentary(), probe()]);
    expect(acpChatSessionActions.setMessages).toHaveBeenCalledWith(SESSION_ID, [
      commentary(),
      probe(),
      expect.objectContaining({
        content: [expect.objectContaining({ msg: '未收到完整回复。' })],
      }),
    ]);
    expect(acpPromptSession).toHaveBeenCalledTimes(1);
  });

  it.each([undefined, 'final'] as const)(
    'preserves %s public text without inferring incomplete from its wording',
    async (channel) => {
      const reply = commentary();
      reply.metadata.messageChannel = channel;
      await finishWith([probe(), reply]);
      expect(acpChatSessionActions.setMessages).not.toHaveBeenCalled();
    }
  );

  it('does not report incomplete when an explicit final follows public commentary', async () => {
    const final = assistant('public-final', [{ type: 'text', text: '全部检查完成。\nFINAL-END' }]);
    final.metadata.messageChannel = 'final';
    await finishWith([commentary(), probe(), final]);
    expect(acpChatSessionActions.setMessages).not.toHaveBeenCalled();
  });

  it('does not add a missing-final notice over a typed public error', async () => {
    const error = commentary();
    error.metadata.messageError = true;
    await finishWith([probe(), error]);
    expect(acpChatSessionActions.setMessages).not.toHaveBeenCalled();
  });

  it.each(['error', 'isError'] as const)(
    'does not duplicate a displayed %s tool failure',
    async (kind) => {
      const receipt: Message = {
        ...userMessage(),
        id: 'failed-receipt',
        content: [
          {
            type: 'toolResponse',
            id: 'probe-call',
            toolResult:
              kind === 'error'
                ? { status: 'error', error: '实际工具失败。' }
                : {
                    status: 'success',
                    value: { isError: true, content: [{ type: 'text', text: '实际工具失败。' }] },
                  },
          },
        ],
      };
      await finishWith([probe(), receipt, commentary()]);
      expect(acpChatSessionActions.setMessages).not.toHaveBeenCalled();
    }
  );

  it('keeps a single quota card when the terminal event precedes RPC rejection', async () => {
    const turnStatus = { userMessageId: 'message-1', runId: 'r', state: 'failed', reason: 'credits_exhausted' };
    const card: Message = { ...userMessage(), id: 'turn-notice-r', role: 'assistant',
      content: [{ type: 'systemNotification', notificationType: 'creditsExhausted', msg: 'Quota' }] };
    const current = { ...snapshotWithActivePrompt(null), messages: [userMessage(), card] };
    vi.mocked(acpChatSessionActions.isCurrentPromptAttempt).mockReturnValue(true);
    vi.mocked(acpPromptSession).mockImplementation(async () => {
      vi.mocked(acpChatSessionStore.getSnapshot).mockReturnValue(current);
      throw { message: 'Credits exhausted', data: { reason: 'credits_exhausted', turnStatus } };
    });
    await acpChatSessionController.submitMessage(SESSION_ID, userMessage(), {
      getCurrentSnapshot: () => current, onFinish: vi.fn(),
    });
    expect(acpChatSessionActions.setMessages).toHaveBeenCalledWith(SESSION_ID, [
      userMessage(), expect.objectContaining({ id: 'turn-notice-r' }),
    ]);
  });

  it.each(['stream_disconnected', 'stream_incomplete', 'rpc', 'failed', 'cancelled'])(
    'reports a live %s once, including a terminal event before RPC settlement', async (reason) => {
      let current = { ...snapshotWithActivePrompt(null), session: loadedSession() };
      vi.mocked(acpChatSessionStore.getSnapshot).mockImplementation(() => current);
      vi.mocked(acpPromptSession).mockImplementation(async (_, user) => {
        if (reason === 'rpc') throw new Error('Connection closed');
        const turnStatus = { runId: 'live', userMessageId: user.id, reason,
          state: reason.startsWith('stream') ? 'missing_reply' : reason };
        current = { ...current, messages: [user, turnNotice(turnStatus)!.message] };
        if (reason === 'stream_incomplete') return { stopReason: 'end_turn' } as never;
        throw { message: 'Bad credentials token=hidden', data: { turnStatus } };
      });
      const done = vi.fn();
      const { result } = renderHook(() => useChatSession({ sessionId: SESSION_ID, onStreamFinish: done }),
        { wrapper: IntlTestWrapper });
      await act(async () => { await result.current.handleSubmit({ msg: 'Check', images: [] }); });
      expect(done).toHaveBeenCalledOnce();
      if (reason === 'cancelled') return expect(toastError).not.toHaveBeenCalled();
      const rows = vi.mocked(acpChatSessionActions.setMessages).mock.calls.at(-1)![1];
      const card = reason === 'stream_incomplete' ? current.messages.at(-1) : rows.at(-1);
      const content = card?.content[0];
      if (content?.type !== 'systemNotification' || content.notificationType !== 'turnError') throw Error('Missing alert');
      expect(toastError).toHaveBeenCalledExactlyOnceWith({ title: content.title, msg: content.msg });
      expect(content.title).toMatch(reason === 'failed' ? /请求失败|Request failed/ : /连接已中断|Connection lost/);
      if (reason === 'failed') expect(content.msg).toBe('Bad credentials token=[redacted]');
    }
  );

  it('uses a structured missing reply without replaying a validated job', async () => {
    const current = { ...snapshotWithActivePrompt(null), messages: [userMessage(), probe()] };
    vi.mocked(acpPromptSession).mockImplementation(async () => {
      vi.mocked(acpChatSessionStore.getSnapshot).mockReturnValue(current);
      throw { data: { turnStatus: { userMessageId: 'message-1', runId: 'test-run',
        state: 'missing_reply', reason: 'empty_output', submissionState: 'not_submitted',
        validationId: 'valid' } } };
    });
    await acpChatSessionController.submitMessage(SESSION_ID, userMessage(), {
      getCurrentSnapshot: () => current, onFinish: vi.fn(),
    });
    expect(acpChatSessionActions.setMessages).toHaveBeenCalledWith(SESSION_ID, [
      ...current.messages, expect.objectContaining({ id: 'turn-notice-test-run',
        content: [expect.objectContaining({ msg: expect.stringMatching(/No job was submitted|计算任务尚未提交/) })] }),
    ]);
    expect(acpPromptSession).toHaveBeenCalledOnce();
  });

  it('reports a missing answer after successful recovery from earlier tool errors', async () => {
    const receipts = [true, false, true, false, true, false].map((isError, i): Message => ({
      ...userMessage(), id: 'receipt-' + i,
      content: [{ type: 'toolResponse', id: 'tool-' + i,
        toolResult: { status: 'success', value: { isError, content: [] } } }],
    }));
    await finishWith([commentary(), probe(), ...receipts]);
    expect(acpChatSessionActions.setMessages).toHaveBeenCalledWith(SESSION_ID,
      expect.arrayContaining([expect.objectContaining({
        content: [expect.objectContaining({ msg: '未收到完整回复。' })],
      })]));
    expect(acpPromptSession).toHaveBeenCalledTimes(1);
  });

  it('does not turn an open public form question into a missing-final warning', async () => {
    const question = assistant('form-question', [
      {
        type: 'actionRequired',
        data: {
          actionType: 'elicitation',
          id: 'question-id',
          message: '请先选择要检查的部件。',
          requested_schema: { type: 'object' },
        },
      },
    ]);
    await finishWith([commentary(), probe(), question]);
    expect(acpChatSessionActions.setMessages).not.toHaveBeenCalled();
  });

  it('does not count invisible text or an empty phase-only chunk as model output', async () => {
    const hidden = assistant('private-hidden', [{ type: 'text', text: 'private body' }]);
    hidden.metadata.userVisible = false;
    const empty = assistant('phase-only', [{ type: 'text', text: '' }]);
    empty.metadata.messageChannel = 'final';
    await finishWith([hidden, empty]);
    expect(acpChatSessionActions.setMessages).toHaveBeenCalledWith(
      SESSION_ID,
      expect.arrayContaining([
        expect.objectContaining({
          content: [
            expect.objectContaining({ notificationType: 'turnError' }),
          ],
        }),
      ])
    );
  });

  it('diagnoses a reasoning-only end after earlier tool calls without retrying', async () => {
    await finishWith([probe(), reasoning()]);
    expect(acpChatSessionActions.setMessages).toHaveBeenCalledWith(
      SESSION_ID,
      expect.arrayContaining([
        expect.objectContaining({
          metadata: { userVisible: true, agentVisible: false },
          content: [expect.objectContaining({ msg: '未收到完整回复。' })],
        }),
      ])
    );
    expect(acpPromptSession).toHaveBeenCalledTimes(1);
  });

  it('recognizes redacted reasoning and whitespace without treating a completed tool as failed', async () => {
    await finishWith([
      probe(),
      assistant('redacted', [
        { type: 'redactedThinking', data: 'signature' },
        { type: 'text', text: '  ' },
      ]),
    ]);
    expect(acpChatSessionActions.setMessages).toHaveBeenCalled();
  });

  it.each(['max_tokens', 'refusal', 'cancelled'])(
    'does not add an incomplete diagnostic for %s',
    async (reason) => {
      await finishWith([probe(), reasoning()], reason);
      expect(acpChatSessionActions.setMessages).not.toHaveBeenCalled();
    }
  );

  it('preserves the final reply already in the store while the React snapshot lags', async () => {
    const last = assistant('answer', [{ type: 'text', text: '模型已保存。' }]);
    await finishWith([last], 'end_turn', {
      ...snapshotWithActivePrompt(null),
      messages: [reasoning()],
    });
    expect(acpChatSessionActions.setMessages).not.toHaveBeenCalled();
  });

  it('preserves the latest tool receipt when credits expire before React rerenders', async () => {
    const receipt: Message = {
      ...userMessage(),
      id: 'receipt',
      content: [
        {
          type: 'toolResponse',
          id: 'probe-call',
          toolResult: { status: 'success', value: { content: [], isError: false } },
        },
      ],
    };
    const latest = { ...snapshotWithActivePrompt('current'), messages: [probe(), receipt] };
    vi.mocked(acpChatSessionActions.isCurrentPromptAttempt).mockReturnValue(true);
    vi.mocked(acpPromptSession).mockImplementation(async () => {
      vi.mocked(acpChatSessionStore.getSnapshot).mockReturnValue(latest);
      throw { message: 'Credits exhausted', data: { reason: 'credits_exhausted' } };
    });
    const onFinish = vi.fn();

    await acpChatSessionController.submitMessage(SESSION_ID, userMessage(), {
      getCurrentSnapshot: () => snapshotWithActivePrompt(null),
      onFinish,
    });

    expect(acpChatSessionActions.setMessages).toHaveBeenCalledWith(SESSION_ID, [
      probe(),
      receipt,
      expect.objectContaining({
        content: [expect.objectContaining({ notificationType: 'creditsExhausted' })],
      }),
    ]);
    expect(acpChatSessionActions.finishPromptAttemptIfCurrent).toHaveBeenCalled();
    expect(onFinish).toHaveBeenCalledExactlyOnceWith('Credits exhausted', expect.stringMatching(/额度不足|Insufficient credits/));
  });

  it.each(['text', 'image'] as const)('accepts a real final %s with reasoning', async (type) => {
    const content: Message['content'] =
      type === 'text'
        ? [{ type: 'text', text: '已完成' }]
        : [{ type: 'image', data: 'pixels', mimeType: 'image/png' }];
    await finishWith([assistant('answer', [...reasoning().content, ...content])]);
    expect(acpChatSessionActions.setMessages).not.toHaveBeenCalled();
  });

  it('does not duplicate token-limit diagnostics or pending permission requests', async () => {
    const limited = reasoning();
    limited.metadata.outputTokenLimitReached = true;
    await finishWith([probe(), limited]);
    expect(acpChatSessionActions.setMessages).not.toHaveBeenCalled();
    vi.clearAllMocks();
    vi.mocked(acpChatSessionStore.getSnapshot).mockReturnValue(snapshotWithActivePrompt(null));
    vi.mocked(acpChatSessionActions.finishPromptAttemptIfCurrent).mockReturnValue(true);
    await finishWith([pendingToolPermissionMessage(), reasoning()]);
    expect(acpChatSessionActions.setMessages).not.toHaveBeenCalled();
  });

  it('does not append a diagnostic from a superseded prompt attempt', async () => {
    vi.mocked(acpChatSessionActions.finishPromptAttemptIfCurrent).mockReturnValue(false);
    await finishWith([probe(), reasoning()]);
    expect(acpChatSessionActions.setMessages).not.toHaveBeenCalled();
  });
});

describe('acpChatSessionController.updateMessage', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(acpTruncateSessionConversation).mockResolvedValue(undefined as never);
    vi.mocked(acpPromptSession).mockResolvedValue({ stopReason: 'end_turn' } as never);
    vi.mocked(acpChatSessionStore.getSnapshot).mockReturnValue(snapshotWithActivePrompt(null));
    vi.mocked(acpChatSessionActions.waitForPromptCancellation).mockResolvedValue(undefined);
  });

  it('stops waiting for a stuck cancel RPC as soon as a later send changes the transcript', async () => {
    const original = userMessage();
    const active = { ...snapshotWithActivePrompt('old'), messages: [original], messagesRevision: 1 };
    const cancelled = {
      ...active, activePromptAttemptId: null, pendingCancelPromptAttemptId: 'old', messagesRevision: 2,
    };
    vi.mocked(acpChatSessionStore.getSnapshot).mockReturnValue(active);
    const unsubscribe = vi.fn();
    vi.mocked(acpChatSessionStore.subscribe).mockReturnValueOnce(unsubscribe);
    vi.mocked(acpChatSessionActions.startPromptCancellation).mockReturnValueOnce(cancelled);
    vi.mocked(acpCancelPrompt).mockReturnValueOnce(new Promise(() => {}));
    const editing = acpChatSessionController.updateMessage(
      SESSION_ID, original.id, 'saved', 'edit', [], { getCurrentSnapshot: () => active, onFinish: vi.fn() }
    );
    vi.mocked(acpChatSessionStore.subscribe).mock.calls[0][1]({
      ...active, activePromptAttemptId: 'new', messagesRevision: 3,
    });
    await expect(editing).rejects.toThrow('对话已更新');
    expect(unsubscribe).toHaveBeenCalledOnce();
    expect(acpChatSessionActions.restorePromptCancellation).not.toHaveBeenCalled();
    expect(acpTruncateSessionConversation).not.toHaveBeenCalled();
  });

  it('aborts a stale edit if a newer message arrives before truncation', async () => {
    const original = userMessage();
    const active = {
      ...snapshotWithActivePrompt('old'), session: loadedSession(), messages: [original], messagesRevision: 1,
    };
    const key = chatDraftKey({ sessionId: SESSION_ID, directory: '/tmp' }, 'text');
    writeChatDraft(key, 'typing', encodeDraftText);
    vi.mocked(acpChatSessionStore.getSnapshot).mockReturnValue(active);
    vi.mocked(acpChatSessionActions.startPromptCancellation).mockReturnValue({
      ...active, activePromptAttemptId: null, pendingCancelPromptAttemptId: 'old', messagesRevision: 2,
    });
    vi.mocked(acpCancelPrompt).mockImplementationOnce(async () => {
      vi.mocked(acpChatSessionStore.getSnapshot).mockReturnValue({
        ...snapshotWithActivePrompt(null), messages: [original, { ...original, id: 'new' }], messagesRevision: 3,
      });
    });
    await expect(acpChatSessionController.updateMessage(
      SESSION_ID, original.id, 'edit', 'edit', [], { getCurrentSnapshot: () => active, onFinish: vi.fn() }
    )).rejects.toThrow('对话已更新');
    expect(readCurrentChatDraft(key, '', decodeDraftText)).toBe('typing\nedit');
    expect(acpTruncateSessionConversation).not.toHaveBeenCalled();
    expect(acpChatSessionActions.setMessages).not.toHaveBeenCalled();
  });

  it('waits for host decision invalidation before beginning an in-place truncate', async () => {
    const electron = window.electron;
    let finishInvalidation!: () => void;
    let finishTruncate!: () => void;
    let invalidated = false;
    const invalidating = new Promise<void>((resolve) => {
      finishInvalidation = resolve;
    });
    const truncating = new Promise<void>((resolve) => {
      finishTruncate = resolve;
    });
    const invalidateIntent = vi.fn(async () => {
      await invalidating;
      invalidated = true;
    });
    Object.assign(window, {
      electron: {
        ...electron,
        projects: { resolve: async () => ({ sessionId: SESSION_ID, path: '/bound-conversation' }) },
        workflow: { invalidateIntent },
      },
    });
    vi.mocked(acpGetSessionListItem).mockResolvedValueOnce({
      workingDir: '/bound-conversation',
    } as never);
    vi.mocked(acpTruncateSessionConversation).mockImplementationOnce(async () => {
      expect(invalidated).toBe(true);
      await truncating;
    });
    const existingMessage = userMessage();
    const snapshot = { ...snapshotWithActivePrompt(null), messages: [existingMessage] };
    try {
      const update = acpChatSessionController.updateMessage(
        SESSION_ID,
        existingMessage.id,
        'edited',
        'edit',
        [],
        { getCurrentSnapshot: () => snapshot, onFinish: vi.fn() }
      );
      await vi.waitFor(() => expect(invalidateIntent).toHaveBeenCalledWith('/bound-conversation'));
      expect(acpTruncateSessionConversation).not.toHaveBeenCalled();
      finishInvalidation();
      await vi.waitFor(() => expect(acpTruncateSessionConversation).toHaveBeenCalledOnce());
      expect(acpPromptSession).not.toHaveBeenCalled();
      finishTruncate();
      await update;
      expect(acpPromptSession).toHaveBeenCalledOnce();
    } finally {
      finishInvalidation();
      finishTruncate();
      Object.assign(window, { electron });
    }
  });

  it.each(['host invalidation', 'truncate'])(
    'does not rerun or reuse an edit after %s fails',
    async (failure) => {
      const electron = window.electron;
      const invalidateIntent = vi.fn().mockResolvedValue(undefined);
      if (failure === 'host invalidation')
        invalidateIntent.mockRejectedValueOnce(new Error('Invalidation failed'));
      else
        vi.mocked(acpTruncateSessionConversation).mockRejectedValueOnce(
          new Error('Truncate failed')
        );
      Object.assign(window, {
        electron: {
          ...electron,
          projects: {
            resolve: async () => ({ sessionId: SESSION_ID, path: '/bound-conversation' }),
          },
          workflow: { invalidateIntent },
        },
      });
      vi.mocked(acpGetSessionListItem).mockResolvedValueOnce({
        workingDir: '/bound-conversation',
      } as never);
      const existingMessage = userMessage();
      const snapshot = { ...snapshotWithActivePrompt(null), messages: [existingMessage] };
      try {
        await expect(
          acpChatSessionController.updateMessage(
            SESSION_ID,
            existingMessage.id,
            'edited',
            'edit',
            [],
            { getCurrentSnapshot: () => snapshot, onFinish: vi.fn() }
          )
        ).rejects.toThrow('failed');
        expect(invalidateIntent).toHaveBeenCalledOnce();
        if (failure === 'host invalidation')
          expect(acpTruncateSessionConversation).not.toHaveBeenCalled();
        else expect(acpTruncateSessionConversation).toHaveBeenCalledOnce();
        expect(acpPromptSession).not.toHaveBeenCalled();
        expect(acpChatSessionActions.setMessages).not.toHaveBeenCalled();
      } finally {
        Object.assign(window, { electron });
      }
    }
  );

  it('does not truncate a conversation whose project binding changed', async () => {
    const electron = window.electron;
    const invalidateIntent = vi.fn();
    Object.assign(window, {
      electron: {
        ...electron,
        projects: {
          resolve: async () => ({ sessionId: 'another-session', path: '/another-conversation' }),
        },
        workflow: { invalidateIntent },
      },
    });
    vi.mocked(acpGetSessionListItem).mockResolvedValueOnce({
      workingDir: '/bound-conversation',
    } as never);
    const existingMessage = userMessage();
    const snapshot = { ...snapshotWithActivePrompt(null), messages: [existingMessage] };
    try {
      await expect(
        acpChatSessionController.updateMessage(
          SESSION_ID,
          existingMessage.id,
          'edited',
          'edit',
          [],
          { getCurrentSnapshot: () => snapshot, onFinish: vi.fn() }
        )
      ).rejects.toThrow('对话绑定已变化');
      expect(invalidateIntent).not.toHaveBeenCalled();
      expect(acpTruncateSessionConversation).not.toHaveBeenCalled();
      expect(acpPromptSession).not.toHaveBeenCalled();
    } finally {
      Object.assign(window, { electron });
    }
  });

  it('rejects edits before truncating while cancellation is pending', async () => {
    vi.mocked(acpChatSessionStore.getSnapshot).mockReturnValue({
      ...snapshotWithActivePrompt(null),
      pendingCancelPromptAttemptId: 'attempt-1',
    });
    const existingMessage = userMessage();
    const currentSnapshot: AcpChatSessionSnapshot = {
      ...snapshotWithActivePrompt(null),
      messages: [existingMessage],
    };

    await expect(
      acpChatSessionController.updateMessage(
        SESSION_ID,
        existingMessage.id,
        'Updated',
        'edit',
        [],
        {
          getCurrentSnapshot: () => currentSnapshot,
          onFinish: vi.fn(),
        }
      )
    ).rejects.toThrow('Cannot submit while prompt cancellation is pending');

    expect(acpChatSessionActions.setChatState).not.toHaveBeenCalledWith(
      SESSION_ID,
      ChatState.Thinking
    );
    expect(acpTruncateSessionConversation).not.toHaveBeenCalled();
    expect(acpChatSessionActions.setMessages).not.toHaveBeenCalled();
    expect(acpPromptSession).not.toHaveBeenCalled();
  });

  it('stops an active reply before restarting from the edited message', async () => {
    const existingMessage = userMessage();
    const activeSnapshot: AcpChatSessionSnapshot = {
      ...snapshotWithActivePrompt('attempt-1'),
      messages: [existingMessage],
    };
    let storedSnapshot = activeSnapshot;
    vi.mocked(acpChatSessionStore.getSnapshot).mockImplementation(() => storedSnapshot);
    vi.mocked(acpChatSessionActions.startPromptCancellation).mockReturnValue({
      ...activeSnapshot,
      activePromptAttemptId: null,
      pendingCancelPromptAttemptId: 'attempt-1',
    });
    vi.mocked(acpCancelPrompt).mockResolvedValue(undefined);
    vi.mocked(acpChatSessionActions.waitForPromptCancellation).mockImplementation(async () => {
      storedSnapshot = { ...snapshotWithActivePrompt(null), messages: [existingMessage] };
    });

    await acpChatSessionController.updateMessage(
      SESSION_ID,
      existingMessage.id,
      existingMessage.content[0].type === 'text' ? existingMessage.content[0].text : 'same',
      'edit',
      [],
      {
        getCurrentSnapshot: () => activeSnapshot,
        onFinish: vi.fn(),
      }
    );

    expect(acpCancelPrompt).toHaveBeenCalledWith(SESSION_ID);
    expect(acpTruncateSessionConversation).toHaveBeenCalledWith(
      SESSION_ID,
      existingMessage.created,
      existingMessage.id
    );
    expect(acpPromptSession).toHaveBeenCalled();
  });

  it('waits for pending tool permission cancellation before truncating and rerunning', async () => {
    const existingMessage = userMessage();
    const permissionMessage = pendingToolPermissionMessage();
    const activeSnapshot: AcpChatSessionSnapshot = {
      ...snapshotWithActivePrompt('attempt-1'),
      chatState: ChatState.WaitingForUserInput,
      messages: [existingMessage, permissionMessage],
    };
    let storedSnapshot = activeSnapshot;
    vi.mocked(acpChatSessionStore.getSnapshot).mockImplementation(() => storedSnapshot);
    vi.mocked(acpChatSessionActions.startPromptCancellation).mockReturnValue({
      ...activeSnapshot,
      activePromptAttemptId: null,
      pendingCancelPromptAttemptId: 'attempt-1',
    });
    vi.mocked(acpCancelPrompt).mockResolvedValue(undefined);

    let resolvePromptCancellation: () => void;
    const promptCancellationSettled = new Promise<void>((resolve) => {
      resolvePromptCancellation = resolve;
    });
    vi.mocked(acpChatSessionActions.waitForPromptCancellation).mockReturnValue(
      promptCancellationSettled
    );

    const updatePromise = acpChatSessionController.updateMessage(
      SESSION_ID,
      existingMessage.id,
      'Updated',
      'edit',
      [],
      {
        getCurrentSnapshot: () => activeSnapshot,
        onFinish: vi.fn(),
      }
    );

    await Promise.resolve();
    await Promise.resolve();

    expect(acpCancelPrompt).toHaveBeenCalledWith(SESSION_ID);
    expect(acpChatSessionActions.waitForPromptCancellation).toHaveBeenCalledWith(
      SESSION_ID,
      'attempt-1'
    );
    expect(acpTruncateSessionConversation).not.toHaveBeenCalled();
    expect(acpPromptSession).not.toHaveBeenCalled();

    storedSnapshot = {
      ...snapshotWithActivePrompt(null),
      messages: [existingMessage, permissionMessage],
    };
    resolvePromptCancellation!();
    await updatePromise;

    expect(acpTruncateSessionConversation).toHaveBeenCalledWith(
      SESSION_ID,
      existingMessage.created,
      existingMessage.id
    );
    expect(acpPromptSession).toHaveBeenCalled();
    expect(acpChatSessionActions.clearPromptCancellation).not.toHaveBeenCalledWith(
      SESSION_ID,
      'attempt-1'
    );
  });

  it('still resumes evidence lease when switching back to a cached session with an active prompt or run', async () => {
    vi.mocked(acpChatSessionStore.getSnapshot).mockReturnValue({
      ...snapshotWithActivePrompt('attempt-running'),
      session: loadedSession(),
    });
    const onSessionLoaded = vi.fn();

    await acpChatSessionController.loadSession(SESSION_ID, { onSessionLoaded });

    expect(resumeEvidence).toHaveBeenCalledWith(SESSION_ID, '/tmp');
    expect(onSessionLoaded).toHaveBeenCalledOnce();
  });

  it('clears dangling pendingCancelPromptAttemptId when acpCancelPrompt rejects during stop()', async () => {
    const activeSnapshot = snapshotWithActivePrompt('attempt-stop-err');
    let storedSnapshot = activeSnapshot;
    vi.mocked(acpChatSessionStore.getSnapshot).mockImplementation(() => storedSnapshot);
    vi.mocked(acpChatSessionActions.startPromptCancellation).mockImplementation(() => {
      storedSnapshot = {
        ...activeSnapshot,
        activePromptAttemptId: null,
        pendingCancelPromptAttemptId: 'attempt-stop-err',
        chatState: ChatState.Idle,
      };
      return storedSnapshot;
    });
    vi.mocked(acpChatSessionActions.clearPromptCancellation).mockImplementation(() => {
      storedSnapshot = {
        ...storedSnapshot,
        pendingCancelPromptAttemptId: null,
      };
      return storedSnapshot;
    });
    vi.mocked(acpCancelPrompt).mockRejectedValueOnce(new Error('Gateway cancel RPC failed'));
    const warnSpy = vi.spyOn(console, 'warn').mockImplementation(() => {});

    try {
      acpChatSessionController.stop(SESSION_ID);
      await Promise.resolve();
      await Promise.resolve();

      expect(acpChatSessionActions.clearPromptCancellation).toHaveBeenCalledWith(
        SESSION_ID,
        'attempt-stop-err'
      );
      expect(storedSnapshot.pendingCancelPromptAttemptId).toBeNull();

      vi.mocked(acpPromptSession).mockResolvedValueOnce({ stopReason: 'end_turn' } as never);
      await acpChatSessionController.submitMessage(SESSION_ID, userMessage(), {
        getCurrentSnapshot: () => storedSnapshot,
        onFinish: vi.fn(),
      });
      expect(acpPromptSession).toHaveBeenCalledOnce();
    } finally {
      warnSpy.mockRestore();
    }
  });

  it.each(['notify', 'settlement'])('aborts the edit when cancellation %s hangs', async (stage) => {
    vi.useFakeTimers();
    try {
      const existingMessage = userMessage();
      const activeSnapshot: AcpChatSessionSnapshot = {
        ...snapshotWithActivePrompt('attempt-slow'),
        chatState: ChatState.Streaming,
        messages: [existingMessage],
      };
      let storedSnapshot = activeSnapshot;
      vi.mocked(acpChatSessionStore.getSnapshot).mockImplementation(() => storedSnapshot);
      vi.mocked(acpChatSessionActions.startPromptCancellation).mockReturnValue({
        ...activeSnapshot,
        activePromptAttemptId: null,
        pendingCancelPromptAttemptId: 'attempt-slow',
      });
      vi.mocked(acpChatSessionActions.clearPromptCancellation).mockImplementation(() => {
        storedSnapshot = {
          ...snapshotWithActivePrompt(null),
          messages: [existingMessage],
        };
        return storedSnapshot;
      });
      const hanging = new Promise<void>(() => {});
      vi.mocked(acpCancelPrompt).mockReturnValue(stage === 'notify' ? hanging : Promise.resolve());
      vi.mocked(acpChatSessionActions.waitForPromptCancellation).mockReturnValue(
        stage === 'settlement' ? hanging : Promise.resolve()
      );
      vi.mocked(acpPromptSession).mockResolvedValueOnce({ stopReason: 'end_turn' } as never);

      const updatePromise = acpChatSessionController.updateMessage(
        SESSION_ID,
        existingMessage.id,
        'Edited after timeout',
        'edit',
        [],
        {
          getCurrentSnapshot: () => activeSnapshot,
          onFinish: vi.fn(),
        }
      );

      const rejected = expect(updatePromise).rejects.toThrow('超时');
      await vi.advanceTimersByTimeAsync(PROMPT_CANCELLATION_TIMEOUT_MS + 50);
      await rejected;

      expect(acpChatSessionActions.clearPromptCancellation).toHaveBeenCalledWith(
        SESSION_ID,
        'attempt-slow'
      );
      expect(acpTruncateSessionConversation).not.toHaveBeenCalled();
      expect(acpPromptSession).not.toHaveBeenCalled();
    } finally {
      vi.useRealTimers();
    }
  });
});
