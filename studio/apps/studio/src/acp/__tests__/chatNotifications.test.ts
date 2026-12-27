import type { SessionNotification } from '@agentclientprotocol/sdk';
import { toast } from 'react-toastify';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { AppEvents } from '../../constants/events';
import { ChatState } from '../../types/chatState';
import type { Session } from '../../types/session';
import type { SmartRoutingState } from '../../types/smartRouting';
import { maybeHandlePlatformEvent } from '../../utils/platform_events';
import {
  handleAcpSessionNotification,
} from '../chatNotifications';
import type { AcpChatSessionSnapshot } from '../chatSessionStore';
import { acpChatSessionActions, acpChatSessionStore } from '../chatSessionStore';
import { beginHistoryActivation } from '../historyReplay';

vi.mock('../chatSessionStore', () => ({
  acpChatSessionStore: {
    getSnapshot: vi.fn(),
  },
  acpChatSessionActions: {
    applyAcpSessionNotification: vi.fn(),
    applyAcpPartiCraftSessionNotification: vi.fn(),
  },
}));

vi.mock('../../utils/platform_events', () => ({
  maybeHandlePlatformEvent: vi.fn(),
}));

vi.mock('react-toastify', () => ({ toast: { info: vi.fn() } }));

const SESSION_ID = 'session-1';
const initialRouting: SmartRoutingState = {
  policy: 'smart',
  available: true,
  profile: 'analyze',
  modelId: 'deepseek-flash',
  thinkingEffort: 'low',
  reason: 'task_started',
  logicalTaskId: 'task-1',
  routeRevision: 10,
  promotionCount: 0,
};

const refinedRouting: SmartRoutingState = {
  ...initialRouting,
  profile: 'refine',
  thinkingEffort: 'high',
  reason: 'complex_constraints',
  routeRevision: 11,
  promotionCount: 1,
};

function routingUpdate(routing: SmartRoutingState, runId = 'run-1'): SessionNotification {
  return {
    sessionId: SESSION_ID,
    update: {
      sessionUpdate: 'session_info_update',
      _meta: { particraft: { activeRunId: runId, smartRouting: routing } },
    },
  };
}

function sessionInfoUpdate(title: string): SessionNotification {
  return {
    sessionId: SESSION_ID,
    update: {
      sessionUpdate: 'session_info_update',
      title,
    },
  };
}

function platformEventToolUpdate(status: 'in_progress' | 'completed'): SessionNotification {
  return {
    sessionId: SESSION_ID,
    update: {
      sessionUpdate: 'tool_call_update',
      toolCallId: 'tool-1',
      status,
      _meta: {
        toolNotification: {
          type: 'platform_event',
          params: {
            extension: 'apps',
            event_type: 'app_created',
            app_name: 'platform-event-repro',
          },
        },
      },
    },
  };
}

function sessionWithName(name: string): Session {
  return {
    id: SESSION_ID,
    name,
    created_at: '2026-01-01T00:00:00Z',
    updated_at: '2026-01-01T00:00:00Z',
    working_dir: '/tmp',
    message_count: 0,
    extension_data: {},
    source: 'test',
  } as Session;
}

function snapshotWithName(name: string): AcpChatSessionSnapshot {
  return {
    session: sessionWithName(name),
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
    chatState: ChatState.Idle,
    sessionLoadError: undefined,
    activePromptAttemptId: null,
    activeRunId: null,
    pendingCancelPromptAttemptId: null,
  };
}

function snapshotWithoutSession(): AcpChatSessionSnapshot {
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
    chatState: ChatState.Idle,
    sessionLoadError: undefined,
    activePromptAttemptId: null,
    activeRunId: null,
    pendingCancelPromptAttemptId: null,
  };
}

function snapshotWithRouting(routing: SmartRoutingState): AcpChatSessionSnapshot {
  return {
    ...snapshotWithName('Routing session'),
    session: { ...sessionWithName('Routing session'), smart_routing: routing },
    chatState: ChatState.Streaming,
    activePromptAttemptId: 'attempt-1',
    activeRunId: 'run-1',
  };
}

describe('handleAcpSessionNotification', () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it('dispatches SESSION_RENAMED when a session info notification changes the name', async () => {
    const dispatchEvent = vi.spyOn(window, 'dispatchEvent');
    vi.mocked(acpChatSessionStore.getSnapshot).mockReturnValueOnce(snapshotWithName('Old name'));
    vi.mocked(acpChatSessionActions.applyAcpSessionNotification).mockReturnValueOnce(
      snapshotWithName('New name')
    );

    await handleAcpSessionNotification(sessionInfoUpdate('New name'));

    expect(dispatchEvent).toHaveBeenCalledWith(
      expect.objectContaining({
        type: AppEvents.SESSION_RENAMED,
        detail: { sessionId: SESSION_ID, newName: 'New name' },
      })
    );
  });

  it('does not dispatch SESSION_RENAMED when the name is unchanged', async () => {
    const dispatchEvent = vi.spyOn(window, 'dispatchEvent');
    vi.mocked(acpChatSessionStore.getSnapshot).mockReturnValueOnce(snapshotWithName('Same name'));
    vi.mocked(acpChatSessionActions.applyAcpSessionNotification).mockReturnValueOnce(
      snapshotWithName('Same name')
    );

    await handleAcpSessionNotification(sessionInfoUpdate('Same name'));

    expect(dispatchEvent).not.toHaveBeenCalled();
  });

  it('dispatches SESSION_RENAMED from the notification title when the session is not loaded', async () => {
    const dispatchEvent = vi.spyOn(window, 'dispatchEvent');
    vi.mocked(acpChatSessionStore.getSnapshot).mockReturnValueOnce(snapshotWithoutSession());
    vi.mocked(acpChatSessionActions.applyAcpSessionNotification).mockReturnValueOnce(
      snapshotWithoutSession()
    );

    await handleAcpSessionNotification(sessionInfoUpdate('Generated name'));

    expect(dispatchEvent).toHaveBeenCalledWith(
      expect.objectContaining({
        type: AppEvents.SESSION_RENAMED,
        detail: { sessionId: SESSION_ID, newName: 'Generated name' },
      })
    );
  });

  it('forwards live ACP platform events to the desktop platform event handler', async () => {
    await handleAcpSessionNotification(platformEventToolUpdate('in_progress'));

    expect(maybeHandlePlatformEvent).toHaveBeenCalledWith(
      {
        method: 'platform_event',
        params: {
          extension: 'apps',
          event_type: 'app_created',
          app_name: 'platform-event-repro',
        },
      },
      SESSION_ID
    );
  });

  it('does not forward completed platform event metadata as a live desktop event', async () => {
    await handleAcpSessionNotification(platformEventToolUpdate('completed'));

    expect(maybeHandlePlatformEvent).not.toHaveBeenCalled();
  });

  it('briefly announces an accepted active-run depth change once', async () => {
    vi.mocked(acpChatSessionStore.getSnapshot)
      .mockReturnValueOnce(snapshotWithRouting(initialRouting))
      .mockReturnValueOnce(snapshotWithRouting(refinedRouting));
    vi.mocked(acpChatSessionActions.applyAcpSessionNotification)
      .mockReturnValueOnce(snapshotWithRouting(refinedRouting))
      .mockReturnValueOnce(snapshotWithRouting(refinedRouting));

    await handleAcpSessionNotification(routingUpdate(refinedRouting));
    await handleAcpSessionNotification(routingUpdate(refinedRouting));

    expect(toast.info).toHaveBeenCalledOnce();
    expect(toast.info).toHaveBeenCalledWith(
      expect.objectContaining({
        props: expect.objectContaining({ defaultMessage: 'Thinking depth updated' }),
      }),
      expect.objectContaining({ autoClose: 1800, pauseOnHover: false })
    );
  });

  it('does not announce rejected routes or restored history', async () => {
    vi.mocked(acpChatSessionStore.getSnapshot).mockReturnValueOnce(
      snapshotWithRouting(initialRouting)
    );
    vi.mocked(acpChatSessionActions.applyAcpSessionNotification)
      .mockReturnValueOnce(snapshotWithRouting(initialRouting))
      .mockReturnValueOnce(snapshotWithRouting(refinedRouting));

    await handleAcpSessionNotification(routingUpdate(refinedRouting, 'old-run'));
    const finishActivation = beginHistoryActivation(SESSION_ID);
    try {
      await handleAcpSessionNotification(routingUpdate(refinedRouting));
    } finally {
      finishActivation();
    }

    expect(toast.info).not.toHaveBeenCalled();
  });

  it('does not read a transcript merely to handle a private, public, or tool chunk', async () => {
    await handleAcpSessionNotification({
      sessionId: SESSION_ID,
      update: { sessionUpdate: 'agent_thought_chunk', content: { type: 'text', text: '' } },
    });
    await handleAcpSessionNotification({
      sessionId: SESSION_ID,
      update: { sessionUpdate: 'agent_message_chunk', content: { type: 'text', text: 'Public' } },
    });
    await handleAcpSessionNotification(platformEventToolUpdate('in_progress'));
    expect(acpChatSessionStore.getSnapshot).not.toHaveBeenCalled();
    expect(acpChatSessionActions.applyAcpSessionNotification).toHaveBeenCalledTimes(3);
  });

});
