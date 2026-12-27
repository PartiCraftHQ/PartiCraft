import { act, renderHook } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { ChatState } from '../types/chatState';
import type { AcpChatSessionSnapshot } from '../acp/chatSessionStore';
import { useChatSession } from './useChatSession';

const mock = vi.hoisted(() => ({
  rendered: undefined as AcpChatSessionSnapshot | undefined,
  live: undefined as AcpChatSessionSnapshot | undefined,
  submit: vi.fn(),
  load: vi.fn(),
  restore: vi.fn(),
  steer: vi.fn(),
  addSteer: vi.fn(),
  error: vi.fn(),
  recovering: false,
}));
vi.mock('../i18n', () => ({
  defineMessages: (value: unknown) => value,
  useIntl: () => ({ formatMessage: (value: { defaultMessage: string }) => value.defaultMessage }),
}));
vi.mock('../toasts', () => ({ toastError: mock.error }));
vi.mock('../acp/acpConnection', () => ({ isAcpRecovering: () => mock.recovering }));
vi.mock('../acp/elicitationRequests', () => ({ resolveAcpElicitationRequest: vi.fn() }));
vi.mock('../acp/prompt', () => ({ acpSteerSession: mock.steer }));
vi.mock('../acp/chatSessionController', () => ({
  acpChatSessionController: {
    submitMessage: mock.submit,
    loadSession: mock.load,
    restoreSession: mock.restore,
  },
}));
vi.mock('../acp/chatSessionStore', () => ({
  useAcpChatSessionSnapshot: () => mock.rendered,
  acpChatSessionStore: { getSnapshot: () => mock.live },
  acpChatSessionActions: {
    setMessages: (_id: string, messages: AcpChatSessionSnapshot['messages']) => {
      mock.live = { ...mock.live!, messages };
    },
    addPendingLocalSteerMessage: mock.addSteer,
  },
}));

function idle(): AcpChatSessionSnapshot {
  return {
    session: { id: 'A', working_dir: '/project/A' } as AcpChatSessionSnapshot['session'],
    messages: [],
    tokenState: {} as AcpChatSessionSnapshot['tokenState'],
    notifications: [],
    progressMessage: undefined,
    sessionLoadError: undefined,
    chatState: ChatState.Idle,
    activePromptAttemptId: null,
    activeRunId: null,
    pendingCancelPromptAttemptId: null,
  };
}

beforeEach(() => {
  vi.clearAllMocks();
  mock.rendered = idle();
  mock.live = mock.rendered;
  mock.recovering = false;
  mock.load.mockResolvedValue(undefined);
  mock.restore.mockResolvedValue(undefined);
});

describe('accepted message dispatch and queue ownership', () => {
  it.each([
    [false, true, true, true, true],
    [true, false, true, true, true],
    [true, true, true, true, false],
    [true, true, false, true, false],
    [true, false, true, false, false],
  ])('completion uses its own native window focus (active=%s native=%s DOM=%s notifications=%s)', async (active, focused, domFocused, enabled, expected) => {
    const focus = vi.spyOn(document, 'hasFocus').mockReturnValue(domFocused);
    const setting = vi.spyOn(window.electron, 'getSetting').mockResolvedValue(enabled);
    const originalNotify = window.electron.showNotification;
    const originalAnyWindow = window.electron.isAnyWindowFocused;
    const originalWindowFocus = window.electron.isWindowFocused;
    const notify = vi.fn();
    const anyWindow = vi.fn();
    const windowFocus = vi.fn().mockResolvedValue(focused);
    window.electron.showNotification = notify;
    window.electron.isAnyWindowFocused = anyWindow;
    window.electron.isWindowFocused = windowFocus;
    mock.submit.mockResolvedValue(undefined);
    try {
      const { result, rerender } = renderHook(({ isActiveSession }) =>
        useChatSession({ sessionId: 'A', onStreamFinish: vi.fn(), isActiveSession }),
        { initialProps: { isActiveSession: true } }
      );
      await act(async () => { await result.current.handleSubmit({ msg: '检查模型', images: [] }); });
      rerender({ isActiveSession: active });
      const options = mock.submit.mock.calls[0][2];
      await act(async () => { await options.onFinish(); });
      expect(notify).toHaveBeenCalledTimes(expected ? 1 : 0);
      expect(anyWindow).not.toHaveBeenCalled();
      expect(focus).not.toHaveBeenCalled();
      expect(windowFocus).toHaveBeenCalledTimes(enabled ? 1 : 0);
    } finally {
      focus.mockRestore(); setting.mockRestore();
      window.electron.showNotification = originalNotify;
      window.electron.isAnyWindowFocused = originalAnyWindow;
      window.electron.isWindowFocused = originalWindowFocus;
    }
  });
  it('releases the composer after dispatch and rejects a second send before React catches up', async () => {
    let finish!: () => void;
    const running = new Promise<void>((resolve) => {
      finish = resolve;
    });
    mock.submit.mockImplementation(() => {
      mock.live = {
        ...mock.live!,
        chatState: ChatState.Streaming,
        activePromptAttemptId: 'attempt-A',
      };
      return running;
    });
    const { result } = renderHook(() =>
      useChatSession({ sessionId: 'A', onStreamFinish: vi.fn() })
    );
    let accepted: unknown;
    act(() => {
      void result.current.handleSubmit({ msg: '建立模型', images: [] }).then((value) => {
        accepted = value;
      });
    });
    // The provider response is deliberately unfinished. Input ownership must
    // already have moved to the run, rather than holding the draft until then.
    await act(async () => {
      await Promise.resolve();
    });
    expect(accepted).toBe(true);
    expect(mock.live?.messages).toHaveLength(1);
    expect(await result.current.handleSubmit({ msg: '重复点击', images: [] })).toBe(false);
    expect(mock.submit).toHaveBeenCalledTimes(1);
    expect(mock.live?.messages).toHaveLength(1);
    finish();
  });

  it.each(['recovering', 'loading', 'active-run', 'cancel', 'user-input'])(
    'does not acknowledge a message rejected during %s',
    async (kind) => {
      if (kind === 'recovering') mock.recovering = true;
      if (kind === 'loading')
        mock.live = { ...mock.live!, chatState: ChatState.LoadingConversation };
      if (kind === 'active-run') mock.live = { ...mock.live!, activeRunId: 'run-A' };
      if (kind === 'cancel')
        mock.live = { ...mock.live!, pendingCancelPromptAttemptId: 'attempt-A' };
      if (kind === 'user-input')
        mock.live = { ...mock.live!, chatState: ChatState.WaitingForUserInput };
      const { result } = renderHook(() =>
        useChatSession({ sessionId: 'A', onStreamFinish: vi.fn() })
      );
      expect(await result.current.handleSubmit({ msg: '保留排队要求', images: [] })).toBe(false);
      expect(mock.submit).not.toHaveBeenCalled();
      expect(mock.live?.messages).toEqual([]);
    }
  );

  it('does not resubmit a steer already accepted when the run ends before its response arrives', async () => {
    mock.live = {
      ...mock.live!,
      activeRunId: 'run-A',
      activePromptAttemptId: 'attempt-A',
      chatState: ChatState.Streaming,
    };
    mock.rendered = mock.live;
    mock.steer.mockImplementation(async () => {
      mock.live = {
        ...mock.live!,
        activeRunId: null,
        activePromptAttemptId: null,
        chatState: ChatState.Idle,
      };
      return { runId: 'run-A', messageId: 'accepted-steer' };
    });
    const { result } = renderHook(() =>
      useChatSession({ sessionId: 'A', onStreamFinish: vi.fn() })
    );
    expect(await result.current.onSteerQueuedMessage!({ msg: '再核对一次尺寸', images: [] })).toBe(
      true
    );
    expect(mock.steer).toHaveBeenCalledTimes(1);
    expect(mock.submit).not.toHaveBeenCalled();
    expect(mock.restore).toHaveBeenCalledWith('A');
  });

  it('does not fall back to a stale run identity after the live store has ended it', async () => {
    mock.rendered = { ...mock.rendered!, activeRunId: 'stale-run' };
    const { result } = renderHook(() =>
      useChatSession({ sessionId: 'A', onStreamFinish: vi.fn() })
    );
    expect(await result.current.onSteerQueuedMessage!({ msg: '稍后继续', images: [] })).toBe(false);
    expect(mock.steer).not.toHaveBeenCalled();
  });

  it('sends image-only steering to the active run and reflects acceptance', async () => {
    mock.live = { ...mock.live!, activeRunId: 'run-A' };
    mock.steer.mockResolvedValue({ runId: 'run-A', messageId: 'accepted-image' });
    const { result } = renderHook(() =>
      useChatSession({ sessionId: 'A', onStreamFinish: vi.fn() })
    );
    const image = { data: 'base64-image', mimeType: 'image/png' };
    expect(await result.current.onSteerQueuedMessage!({ msg: '', images: [image] })).toBe(true);
    expect(mock.steer).toHaveBeenCalledWith('A', expect.objectContaining({
      content: [{ ...image, type: 'image' }],
    }), 'run-A');
    expect(mock.addSteer).toHaveBeenCalledWith('A', expect.objectContaining({
      id: 'accepted-image',
      metadata: expect.objectContaining({ steerStatus: 'accepted' }),
    }));
  });

  it('keeps an uncertain transport failure from becoming an automatic resend', async () => {
    mock.live = { ...mock.live!, activeRunId: 'run-A' };
    mock.steer.mockRejectedValue(new Error('Connection lost after sending'));
    const { result } = renderHook(() =>
      useChatSession({ sessionId: 'A', onStreamFinish: vi.fn() })
    );
    await expect(
      result.current.onSteerQueuedMessage!({ msg: '继续检查', images: [] })
    ).rejects.toThrow('Connection lost');
    expect(mock.submit).not.toHaveBeenCalled();
  });

  it('allows queue fallback after an authoritative invalid-run rejection', async () => {
    mock.live = { ...mock.live!, activeRunId: 'run-A' };
    mock.steer.mockRejectedValue({ code: -32602, message: 'No active run' });
    const { result } = renderHook(() =>
      useChatSession({ sessionId: 'A', onStreamFinish: vi.fn() })
    );
    expect(await result.current.onSteerQueuedMessage!({ msg: '接着检查', images: [] })).toBe(false);
  });
});
