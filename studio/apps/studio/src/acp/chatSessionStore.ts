import { publishActivity } from './sessionActivity';
import { useEffect, useState } from 'react';
import type { PartiCraftSessionNotification_unstable } from '@tianix/agent-client';
import type { SessionNotification } from '@agentclientprotocol/sdk';
import type { Permission } from '../types/permissions';
import type { TokenState } from '../types/chat';
import { ChatState } from '../types/chatState';
import type { Message, NotificationEvent } from '../types/message';
import type { Session } from '../types/session';
import {
  createAcpSessionNotificationAdapter,
  type AcpChatStateChange,
  type AcpSessionNotificationAdapter,
} from './sessionNotificationAdapter';
import type { ElicitationStatus } from './adapter/elicitations';
import { chunkMessageIndex } from './adapter/messages';
import { cloneMessage } from './adapter/shared';
import type { AcpElicitationRequest } from './elicitationRequests';
import type { AcpPermissionRequest } from './permissionRequestTypes';
import type { HistoryCursor, HistoryPage } from '../sessionHistory';
import { finishWorkTiming } from '../utils/workTiming';
import type { PromptActivity } from '../types/chatActivity';
import { isHistoryActivation } from './historyReplay';
import { getPartiCraftActiveRunId, getPartiCraftMessageMeta, getPartiCraftThinkingSummary } from './adapter/shared';
import { finalizeCompletedTurns } from './adapter/tools';
import type { SmartRoutingState } from '../types/smartRouting';

// Imported ACP tool rows often lack a message ID. A call and its reply share
// a call ID, and replay timestamps may change, so keep the phase in the key.
function historyRowKey(message: Message): string | undefined {
  if (message.id?.trim()) return 'message:' + message.id;
  const calls = message.content.flatMap((part) =>
    (part.type === 'toolRequest' || part.type === 'toolResponse') && part.id?.trim()
      ? [[part.type, part.id]]
      : []
  );
  return calls.length ? JSON.stringify(calls) : undefined;
}

function prependHistory(older: Message[], current: Message[]): Message[] {
  const seen = new Set(current.map(historyRowKey));
  const prefix = older.filter((message) => {
    const key = historyRowKey(message);
    if (!key) return true;
    if (seen.has(key)) return false;
    seen.add(key);
    return true;
  });
  return [...prefix, ...current];
}

export interface AcpChatSessionSnapshot {
  history?: { nextCursor: HistoryCursor | null };
  session: Session | undefined;
  messages: Message[];
  messagesRevision?: number;
  tokenState: TokenState;
  notifications: NotificationEvent[];
  progressMessage: string | undefined;
  promptActivity?: PromptActivity;
  chatState: ChatState;
  sessionLoadError: string | undefined;
  activePromptAttemptId: string | null;
  promptStartedAt?: number;
  activeRunId: string | null;
  pendingCancelPromptAttemptId: string | null;
}

type SnapshotListener = (snapshot: AcpChatSessionSnapshot) => void;

interface StoreEntry extends AcpChatSessionSnapshot {
  adapter: AcpSessionNotificationAdapter;
  promptCancellationRestoreState: {
    activeRunId: string | null;
    chatState: ChatState;
    pendingUserInputRequestIds: Set<string>;
    promptActivity?: PromptActivity;
  } | null;
  pendingUserInputRequestIds: Set<string>;
  pendingLocalSteerMessageIds: Set<string>;
  earlySteerStatus: Map<string, 'accepted' | 'applied'>;
  // Cached result of the last notify(); reused while a session-load replay is
  // in flight so per-notification reads don't deep-clone the growing message
  // array (see applyAcpSessionNotification / getSnapshot).
  lastSnapshot?: AcpChatSessionSnapshot;
  snapshotMessageCache: WeakMap<Message, Message>;
  cancelTimeoutTimer?: ReturnType<typeof setTimeout>;
  cancelDeadline?: number;
  cancelledRunIds: Set<string>;
  previousAttempt?: boolean;
  currentMessageIds: Set<string>;
  previousMessageIds?: Set<string>;
  projectedMessages?: { source: Message[]; messages: Message[] };
  suppressStaleStream: boolean;
  activityNotifyTimer?: ReturnType<typeof setTimeout>;
  lastNotifiedAt?: number;
}

const initialTokenState: TokenState = {
  inputTokens: 0,
  outputTokens: 0,
  totalTokens: 0,
  accumulatedInputTokens: 0,
  accumulatedOutputTokens: 0,
  accumulatedTotalTokens: 0,
};

export interface AcpChatSessionStore {
  getSnapshot(sessionId: string): AcpChatSessionSnapshot | undefined;
  subscribe(sessionId: string, listener: SnapshotListener): () => void;
}

export interface AcpChatSessionActions {
  applyHistoryPage(sessionId: string, page: HistoryPage, prepend?: boolean): AcpChatSessionSnapshot;
  deleteSnapshot(sessionId: string): void;

  applyAcpSessionNotification(notification: SessionNotification): AcpChatSessionSnapshot;
  applyAcpPartiCraftSessionNotification(
    notification: PartiCraftSessionNotification_unstable
  ): AcpChatSessionSnapshot;
  applyPermissionRequest(request: AcpPermissionRequest): AcpChatSessionSnapshot;
  resolvePermissionRequest(
    sessionId: string,
    toolCallId: string,
    generation: string,
    decision: Permission
  ): AcpChatSessionSnapshot | undefined;
  cancelPermissionRequest(
    sessionId: string,
    toolCallId: string,
    generation: string
  ): AcpChatSessionSnapshot | undefined;
  applyElicitationRequest(request: AcpElicitationRequest): AcpChatSessionSnapshot;
  setElicitationStatus(
    sessionId: string,
    elicitationId: string,
    status: ElicitationStatus
  ): AcpChatSessionSnapshot | undefined;

  setSessionMetadata(sessionId: string, session: Session | undefined): AcpChatSessionSnapshot;
  startSessionLoad(sessionId: string): AcpChatSessionSnapshot;
  finishSessionLoad(
    sessionId: string,
    session: Session,
    historyWindow?: { firstMessageId: string; nextCursor: HistoryCursor | null }
  ): AcpChatSessionSnapshot;
  failSessionLoad(sessionId: string, sessionLoadError: string): AcpChatSessionSnapshot;
  setSessionLoadError(
    sessionId: string,
    sessionLoadError: string | undefined
  ): AcpChatSessionSnapshot;

  setMessages(sessionId: string, messages: Message[]): AcpChatSessionSnapshot;
  addPendingLocalSteerMessage(sessionId: string, message: Message): AcpChatSessionSnapshot;
  setChatState(sessionId: string, chatState: ChatState): AcpChatSessionSnapshot;
  resolveUserInputRequest(
    sessionId: string,
    userInputRequestId: string
  ): AcpChatSessionSnapshot | undefined;

  startPromptAttempt(sessionId: string, promptAttemptId: string): AcpChatSessionSnapshot;
  startPromptCancellation(
    sessionId: string,
    promptAttemptId: string
  ): AcpChatSessionSnapshot | undefined;
  clearPromptCancellation(
    sessionId: string,
    promptAttemptId: string
  ): AcpChatSessionSnapshot | undefined;
  restorePromptCancellation(
    sessionId: string,
    promptAttemptId: string
  ): AcpChatSessionSnapshot | undefined;
  waitForPromptCancellation(sessionId: string, promptAttemptId: string): Promise<void>;
  finishPromptAttemptIfCurrent(sessionId: string, promptAttemptId: string): boolean;
  clearActivePromptAttempt(sessionId: string): AcpChatSessionSnapshot | undefined;
  isCurrentPromptAttempt(sessionId: string, promptAttemptId: string): boolean;
}

type AcpChatSessionStoreInternal = AcpChatSessionStore & AcpChatSessionActions;

const MAX_INACTIVE_SESSION_SNAPSHOTS = 6;
const MAX_CANCELLED_RUN_IDS = 16;
export const PROMPT_CANCELLATION_TIMEOUT_MS = 5_000;

function clearEntryCancelTimeout(entry: StoreEntry | undefined): void {
  if (entry) entry.cancelDeadline = undefined;
  if (entry?.cancelTimeoutTimer !== undefined) {
    clearTimeout(entry.cancelTimeoutTimer);
    entry.cancelTimeoutTimer = undefined;
  }
}

function createAcpChatSessionStoreInternal(): AcpChatSessionStoreInternal {
  const sessionsById = new Map<string, StoreEntry>();
  const listenersBySessionId = new Map<string, Set<SnapshotListener>>();

  const touchSessionOrder = (sessionId: string) => {
    const entry = sessionsById.get(sessionId);
    if (!entry) return;
    sessionsById.delete(sessionId);
    sessionsById.set(sessionId, entry);
  };

  const pruneInactiveSessions = () => {
    const inactive: string[] = [];
    for (const [id, entry] of sessionsById.entries()) {
      if (
        !listenersBySessionId.has(id) &&
        entry.chatState === ChatState.Idle &&
        !entry.activePromptAttemptId &&
        (!entry.pendingCancelPromptAttemptId || (entry.cancelDeadline ?? Infinity) <= Date.now()) &&
        entry.pendingUserInputRequestIds.size === 0
      ) {
        inactive.push(id);
      }
    }
    while (inactive.length > MAX_INACTIVE_SESSION_SNAPSHOTS) {
      const oldest = inactive.shift();
      if (!oldest) break;
      const entry = sessionsById.get(oldest);
      if (entry?.activityNotifyTimer !== undefined) clearTimeout(entry.activityNotifyTimer);
      clearEntryCancelTimeout(entry);
      sessionsById.delete(oldest);
      publishActivity(oldest, ChatState.Idle);
    }
  };

  // Inactive cached sessions need no wakeup. Observe the same deadline on
  // the next read, or arm the remaining delay when a listener reattaches.
  const armCancellation = (sessionId: string, entry: StoreEntry) => {
    const id = entry.pendingCancelPromptAttemptId;
    if (!id || !entry.cancelDeadline || entry.cancelTimeoutTimer !== undefined ||
        !listenersBySessionId.has(sessionId)) return;
    entry.cancelTimeoutTimer = setTimeout(() => {
      if (sessionsById.get(sessionId) === entry) clearPromptCancellation(sessionId, id);
    }, Math.max(0, entry.cancelDeadline - Date.now()));
  };

  const getSnapshot: AcpChatSessionStore['getSnapshot'] = (sessionId) => {
    const entry = sessionsById.get(sessionId);
    if (!entry) {
      return undefined;
    }
    touchSessionOrder(sessionId);
    if (entry.pendingCancelPromptAttemptId && entry.cancelDeadline !== undefined &&
        Date.now() >= entry.cancelDeadline) {
      return clearPromptCancellation(sessionId, entry.pendingCancelPromptAttemptId);
    }
    // While a session-load replay is streaming in, serve the snapshot cached
    // by the last notify() instead of deep-cloning the growing message array
    // on every read (getSnapshot is called per replay notification).
    if (entry.chatState === ChatState.LoadingConversation && entry.lastSnapshot) {
      return entry.lastSnapshot;
    }
    return snapshotFromEntry(entry);
  };

  const subscribe: AcpChatSessionStoreInternal['subscribe'] = (sessionId, listener) => {
    const listeners = listenersBySessionId.get(sessionId) ?? new Set<SnapshotListener>();
    listeners.add(listener);
    listenersBySessionId.set(sessionId, listeners);
    const entry = sessionsById.get(sessionId);
    if (entry) armCancellation(sessionId, entry);
    touchSessionOrder(sessionId);

    let subscribed = true;
    return () => {
      if (!subscribed) {
        return;
      }

      subscribed = false;
      const currentListeners = listenersBySessionId.get(sessionId);
      if (!currentListeners) {
        return;
      }

      currentListeners.delete(listener);
      if (currentListeners.size === 0) {
        listenersBySessionId.delete(sessionId);
        touchSessionOrder(sessionId);
        pruneInactiveSessions();
      }
    };
  };

  const deleteSnapshot: AcpChatSessionActions['deleteSnapshot'] = (sessionId) => {
    const entry = sessionsById.get(sessionId);
    if (entry?.activityNotifyTimer !== undefined) clearTimeout(entry.activityNotifyTimer);
    clearEntryCancelTimeout(entry);
    sessionsById.delete(sessionId);
    publishActivity(sessionId, ChatState.Idle);
  };

  const getOrCreateEntry = (sessionId: string): StoreEntry => {
    const existing = sessionsById.get(sessionId);
    if (existing) {
      touchSessionOrder(sessionId);
      return existing;
    }

    const entry: StoreEntry = {
      session: undefined,
      messages: [],
      tokenState: { ...initialTokenState },
      notifications: [],
      progressMessage: undefined,
      chatState: ChatState.Idle,
      sessionLoadError: undefined,
      activePromptAttemptId: null,
      activeRunId: null,
      pendingCancelPromptAttemptId: null,
      promptCancellationRestoreState: null,
      pendingUserInputRequestIds: new Set(),
      pendingLocalSteerMessageIds: new Set(),
      earlySteerStatus: new Map(),
      snapshotMessageCache: new WeakMap(),
      cancelledRunIds: new Set(),
      currentMessageIds: new Set(),
      suppressStaleStream: false,
      adapter: createAcpSessionNotificationAdapter(),
    };
    sessionsById.set(sessionId, entry);
    pruneInactiveSessions();
    return entry;
  };

  const notify = (sessionId: string, entry: StoreEntry): AcpChatSessionSnapshot => {
    touchSessionOrder(sessionId);
    if (entry.activityNotifyTimer !== undefined) {
      clearTimeout(entry.activityNotifyTimer);
      entry.activityNotifyTimer = undefined;
    }
    const snapshot = snapshotFromEntry(entry);
    entry.lastSnapshot = snapshot;
    entry.lastNotifiedAt = Date.now();
    publishActivity(sessionId, entry.chatState, entry.sessionLoadError);
    const listeners = listenersBySessionId.get(sessionId);
    if (listeners) {
      for (const listener of listeners) {
        listener(snapshot);
      }
    }
    pruneInactiveSessions();
    return snapshot;
  };

  const setSessionMetadata: AcpChatSessionActions['setSessionMetadata'] = (sessionId, session) => {
    const entry = getOrCreateEntry(sessionId);
    entry.session = session;
    return notify(sessionId, entry);
  };

  const startSessionLoad: AcpChatSessionActions['startSessionLoad'] = (sessionId) => {
    const entry = getOrCreateEntry(sessionId);
    resetReplayState(entry);
    entry.sessionLoadError = undefined;
    entry.progressMessage = undefined;
    entry.chatState = ChatState.LoadingConversation;
    return notify(sessionId, entry);
  };

  const finishSessionLoad: AcpChatSessionActions['finishSessionLoad'] = (
    sessionId,
    session,
    historyWindow
  ) => {
    const entry = getOrCreateEntry(sessionId);
    entry.session = session;
    entry.sessionLoadError = undefined;
    entry.progressMessage = undefined;
    // Materialize the replayed conversation in one pass (the per-notification
    // fast path above skips message copies while loading).
    entry.messages = entry.adapter.getMessages();
    if (historyWindow) {
      const first = entry.messages.findIndex(
        (message) => message.id === historyWindow.firstMessageId
      );
      if (first >= 0) {
        entry.messages = entry.messages.slice(first);
        entry.history = { nextCursor: historyWindow.nextCursor };
        entry.adapter = createAdapterForEntry(entry);
      }
    }
    retainPendingLocalSteerMessageIds(entry);
    finalizeCompletedTurns(entry.messages, Boolean(entry.activePromptAttemptId));
    entry.messages = cloneMessages(entry.messages);
    entry.suppressStaleStream = false;
    entry.chatState = entry.pendingUserInputRequestIds.size
      ? ChatState.WaitingForUserInput
      : entry.activePromptAttemptId
        ? ChatState.Streaming
        : ChatState.Idle;
    return notify(sessionId, entry);
  };

  const failSessionLoad: AcpChatSessionActions['failSessionLoad'] = (
    sessionId,
    sessionLoadError
  ) => {
    const entry = getOrCreateEntry(sessionId);
    entry.sessionLoadError = sessionLoadError;
    entry.progressMessage = undefined;
    entry.promptActivity = undefined;
    entry.chatState = ChatState.Idle;
    return notify(sessionId, entry);
  };

  const setMessages: AcpChatSessionActions['setMessages'] = (sessionId, messages) => {
    const entry = getOrCreateEntry(sessionId);
    entry.messages = cloneMessages(messages);
    if (!messages.length) entry.history = undefined;
    retainPendingLocalSteerMessageIds(entry);
    entry.adapter = createAdapterForEntry(entry);
    return notify(sessionId, entry);
  };

  const applyHistoryPage: AcpChatSessionActions['applyHistoryPage'] = (
    sessionId,
    page,
    prepend
  ) => {
    const entry = getOrCreateEntry(sessionId);
    entry.messages = cloneMessages(
      prepend ? prependHistory(page.messages, entry.messages) : page.messages
    );
    finalizeCompletedTurns(entry.messages, Boolean(entry.activePromptAttemptId));
    entry.messages = cloneMessages(entry.messages);
    entry.history = { nextCursor: page.nextCursor };
    if (page.tokenState) entry.tokenState = { ...entry.tokenState, ...page.tokenState };
    entry.adapter = createAdapterForEntry(entry);
    return notify(sessionId, entry);
  };

  const addPendingLocalSteerMessage: AcpChatSessionActions['addPendingLocalSteerMessage'] = (
    sessionId,
    message
  ) => {
    const entry = getOrCreateEntry(sessionId);
    if (!message.id || entry.messages.some((existing) => existing.id === message.id)) {
      return notify(sessionId, entry);
    }

    const stored = cloneMessage(message);
    const earlyStatus = entry.earlySteerStatus.get(message.id);
    entry.earlySteerStatus.delete(message.id);
    if (earlyStatus) stored.metadata.steerStatus = earlyStatus;
    entry.messages = [...entry.messages, stored];
    if (!stored.metadata.steerStatus) {
      entry.pendingLocalSteerMessageIds.add(message.id);
    }
    entry.adapter = createAdapterForEntry(entry);
    return notify(sessionId, entry);
  };

  const setChatState: AcpChatSessionActions['setChatState'] = (sessionId, chatState) => {
    const entry = getOrCreateEntry(sessionId);
    if (chatState === ChatState.Idle) {
      entry.progressMessage = undefined;
      entry.promptActivity = undefined;
    }
    entry.chatState = chatState;
    return notify(sessionId, entry);
  };

  const resolveUserInputRequest: AcpChatSessionActions['resolveUserInputRequest'] = (
    sessionId,
    userInputRequestId
  ) => {
    const entry = sessionsById.get(sessionId);
    if (!entry) {
      return undefined;
    }

    const resolved = entry.pendingUserInputRequestIds.delete(userInputRequestId);

    if (
      resolved &&
      entry.activePromptAttemptId &&
      entry.chatState === ChatState.WaitingForUserInput &&
      entry.pendingUserInputRequestIds.size === 0
    ) {
      entry.chatState = ChatState.Streaming;
      if (
        entry.promptActivity?.sessionId === sessionId &&
        entry.promptActivity.promptAttemptId === entry.activePromptAttemptId
      ) {
        // Time spent awaiting a human is not a quiet model connection. Start
        // the resumed waiting period now, without inventing model output.
        entry.promptActivity = {
          sessionId: entry.promptActivity.sessionId,
          promptAttemptId: entry.promptActivity.promptAttemptId,
          phase: 'waiting',
          lastEventAt: Date.now(),
        };
      }
      return notify(sessionId, entry);
    }

    return snapshotFromEntry(entry);
  };

  const setSessionLoadError: AcpChatSessionActions['setSessionLoadError'] = (
    sessionId,
    sessionLoadError
  ) => {
    const entry = getOrCreateEntry(sessionId);
    entry.sessionLoadError = sessionLoadError;
    return notify(sessionId, entry);
  };

  const startPromptAttempt: AcpChatSessionActions['startPromptAttempt'] = (
    sessionId,
    promptAttemptId
  ) => {
    const entry = getOrCreateEntry(sessionId);
    clearEntryCancelTimeout(entry);
    discardPendingLocalSteerMessages(entry);
    finishSteerStatuses(entry);
    entry.previousAttempt = entry.promptStartedAt !== undefined || !!entry.activeRunId;
    entry.currentMessageIds.clear();
    entry.previousMessageIds = new Set(entry.messages.flatMap(m => m.id ? [m.id] : []));
    entry.activePromptAttemptId = promptAttemptId;
    entry.promptStartedAt = Date.now() / 1000;
    entry.promptActivity = {
      sessionId,
      promptAttemptId,
      phase: 'waiting',
      lastEventAt: Date.now(),
    };
    entry.activeRunId = null;
    entry.pendingCancelPromptAttemptId = null;
    entry.promptCancellationRestoreState = null;
    entry.suppressStaleStream = false;
    entry.pendingUserInputRequestIds.clear();
    entry.chatState = ChatState.Streaming;
    entry.sessionLoadError = undefined;
    entry.notifications = [];
    entry.progressMessage = undefined;
    return notify(sessionId, entry);
  };

  const startPromptCancellation: AcpChatSessionActions['startPromptCancellation'] = (
    sessionId,
    promptAttemptId
  ) => {
    const entry = sessionsById.get(sessionId);
    if (!entry || entry.activePromptAttemptId !== promptAttemptId) {
      return undefined;
    }

    clearEntryCancelTimeout(entry);
    if (entry.activeRunId) {
      entry.cancelledRunIds.add(entry.activeRunId);
      while (entry.cancelledRunIds.size > MAX_CANCELLED_RUN_IDS) {
        const oldestRunId = entry.cancelledRunIds.values().next().value;
        if (oldestRunId === undefined) break;
        entry.cancelledRunIds.delete(oldestRunId);
      }
    }
    entry.suppressStaleStream = true;
    entry.promptCancellationRestoreState = {
      activeRunId: entry.activeRunId,
      chatState: entry.chatState,
      pendingUserInputRequestIds: new Set(entry.pendingUserInputRequestIds),
      promptActivity: entry.promptActivity,
    };
    entry.messages = cloneMessages(entry.messages);
    finishWorkTiming(sessionId, entry.messages);
    entry.activePromptAttemptId = null;
    entry.promptActivity = undefined;
    entry.activeRunId = null;
    entry.pendingCancelPromptAttemptId = promptAttemptId;
    entry.pendingUserInputRequestIds.clear();
    discardPendingLocalSteerMessages(entry);
    entry.progressMessage = undefined;
    entry.chatState = ChatState.Idle;
    entry.cancelDeadline = Date.now() + PROMPT_CANCELLATION_TIMEOUT_MS;
    armCancellation(sessionId, entry);
    return notify(sessionId, entry);
  };

  const clearPromptCancellation: AcpChatSessionActions['clearPromptCancellation'] = (
    sessionId,
    promptAttemptId
  ) => {
    const entry = sessionsById.get(sessionId);
    if (!entry || entry.pendingCancelPromptAttemptId !== promptAttemptId) {
      return undefined;
    }

    clearEntryCancelTimeout(entry);
    entry.pendingCancelPromptAttemptId = null;
    entry.promptCancellationRestoreState = null;
    finishSteerStatuses(entry);
    return notify(sessionId, entry);
  };

  const restorePromptCancellation: AcpChatSessionActions['restorePromptCancellation'] = (
    sessionId,
    promptAttemptId
  ) => {
    const entry = sessionsById.get(sessionId);
    if (
      !entry ||
      entry.pendingCancelPromptAttemptId !== promptAttemptId ||
      !entry.promptCancellationRestoreState
    ) {
      return undefined;
    }

    clearEntryCancelTimeout(entry);
    const restoreState = entry.promptCancellationRestoreState;
    if (restoreState.activeRunId) {
      entry.cancelledRunIds.delete(restoreState.activeRunId);
    }
    entry.suppressStaleStream = false;
    entry.activePromptAttemptId = promptAttemptId;
    entry.activeRunId = restoreState.activeRunId;
    entry.pendingCancelPromptAttemptId = null;
    entry.promptCancellationRestoreState = null;
    entry.pendingUserInputRequestIds = new Set(restoreState.pendingUserInputRequestIds);
    entry.chatState = restoreState.chatState;
    entry.promptActivity = restoreState.promptActivity;
    return notify(sessionId, entry);
  };

  const waitForPromptCancellation: AcpChatSessionActions['waitForPromptCancellation'] = (
    sessionId,
    promptAttemptId
  ) => {
    const entry = sessionsById.get(sessionId);
    if (!entry || entry.pendingCancelPromptAttemptId !== promptAttemptId) {
      return Promise.resolve();
    }

    return new Promise((resolve) => {
      let settled = false;
      const finish = () => {
        if (settled) return;
        settled = true;
        clearTimeout(timeoutId);
        unsubscribe();
        resolve();
      };
      const unsubscribe = subscribe(sessionId, (snapshot) => {
        if (snapshot.pendingCancelPromptAttemptId !== promptAttemptId) {
          finish();
        }
      });
      const timeoutId = setTimeout(() => {
        clearPromptCancellation(sessionId, promptAttemptId);
        finish();
      }, PROMPT_CANCELLATION_TIMEOUT_MS);
    });
  };

  const finishPromptAttemptIfCurrent: AcpChatSessionActions['finishPromptAttemptIfCurrent'] = (
    sessionId,
    promptAttemptId
  ) => {
    const entry = sessionsById.get(sessionId);
    if (!entry || entry.activePromptAttemptId !== promptAttemptId) {
      return false;
    }

    clearEntryCancelTimeout(entry);
    entry.messages = cloneMessages(entry.messages);
    finishWorkTiming(sessionId, entry.messages);
    finalizeCompletedTurns(entry.messages, false);
    entry.activePromptAttemptId = null;
    entry.promptActivity = undefined;
    entry.activeRunId = null;
    entry.pendingCancelPromptAttemptId = null;
    entry.promptCancellationRestoreState = null;
    entry.suppressStaleStream = false;
    entry.pendingUserInputRequestIds.clear();
    discardPendingLocalSteerMessages(entry);
    finishSteerStatuses(entry);
    entry.progressMessage = undefined;
    entry.chatState = ChatState.Idle;
    notify(sessionId, entry);
    return true;
  };

  const clearActivePromptAttempt: AcpChatSessionActions['clearActivePromptAttempt'] = (
    sessionId
  ) => {
    const entry = sessionsById.get(sessionId);
    if (!entry) {
      return undefined;
    }

    clearEntryCancelTimeout(entry);

    entry.activePromptAttemptId = null;
    entry.promptActivity = undefined;
    entry.activeRunId = null;
    entry.pendingUserInputRequestIds.clear();
    discardPendingLocalSteerMessages(entry);
    finishSteerStatuses(entry);
    entry.chatState = ChatState.Idle;
    return notify(sessionId, entry);
  };

  const isCurrentPromptAttempt: AcpChatSessionActions['isCurrentPromptAttempt'] = (
    sessionId,
    promptAttemptId
  ) => sessionsById.get(sessionId)?.activePromptAttemptId === promptAttemptId;

  const applyAcpSessionNotification: AcpChatSessionActions['applyAcpSessionNotification'] = (
    notification
  ) => {
    const entry = getOrCreateEntry(notification.sessionId);
    const isReplaying =
      entry.chatState === ChatState.LoadingConversation ||
      isHistoryActivation(notification.sessionId);
    if (!isReplaying) {
      const update = notification.update;
      const run = getPartiCraftActiveRunId(update);
      const meta = update._meta?.particraft as
        { runId?: string; turnStatus?: { runId?: string } } | undefined;
      const source = meta?.turnStatus?.runId ?? meta?.runId;
      const chunk = getPartiCraftMessageMeta(update);
      const updateRunId = run ?? source ?? chunk.steerRunId;
      if (entry.activeRunId && entry.activePromptAttemptId) {
        // Filter before the adapter can mutate its transcript or apply a terminal receipt.
        if ((updateRunId && updateRunId !== entry.activeRunId) ||
            (run === null && source !== entry.activeRunId)) {
          return entry.lastSnapshot ?? snapshotFromEntry(entry);
        }
        if (update.sessionUpdate === 'agent_message_chunk') {
          const id = update.messageId ?? chunk.messageId;
          // Legacy Studio streams stamp each block with created instead of runId.
          // A known current ID may continue without repeating its first stamp.
          const current = id && (entry.currentMessageIds.has(id) ||
            (chunk.created !== undefined && chunk.created >= Math.floor(entry.promptStartedAt ?? 0)
              && !entry.previousMessageIds?.has(id)));
          if (entry.previousAttempt && !updateRunId && !current && !chunk.messageError) {
            return entry.lastSnapshot ?? snapshotFromEntry(entry);
          }
          if (id) entry.currentMessageIds.add(id);
        }
      }
      if (typeof updateRunId === 'string' && entry.cancelledRunIds.has(updateRunId)) {
        return entry.lastSnapshot ?? snapshotFromEntry(entry);
      }
      const isCancelledTail =
        entry.pendingCancelPromptAttemptId !== null ||
        (entry.suppressStaleStream && entry.activePromptAttemptId === null);
      if (
        isCancelledTail &&
        notification.update.sessionUpdate !== 'session_info_update'
      ) {
        return entry.lastSnapshot ?? snapshotFromEntry(entry);
      }
    }
    if (notification.update.sessionUpdate === 'user_message_chunk') {
      const { steerRunId } = getPartiCraftMessageMeta(notification.update);
      if (steerRunId && !matchesSteerRun(entry, steerRunId)) {
        return entry.lastSnapshot ?? snapshotFromEntry(entry);
      }
    }
    const previousActivity = entry.promptActivity;
    recordPromptActivity(entry, notification);
    const clearedProgress =
      shouldClearProgressMessage(notification) && entry.progressMessage !== undefined;
    if (shouldClearProgressMessage(notification)) {
      entry.progressMessage = undefined;
    }
    const changes = entry.adapter.apply(notification);
    // Session-load replay fast path: messages accumulate inside the adapter
    // and are materialized once in finishSessionLoad. Copying them into the
    // entry and re-notifying per replayed message is O(n^2) over the whole
    // conversation and freezes the renderer on large sessions.
    if (entry.chatState === ChatState.LoadingConversation && entry.lastSnapshot) {
      applyChatStateChanges(
        entry,
        changes.filter((change) => change.type !== 'messages')
      );
      return entry.lastSnapshot;
    }
    const streamChunkHint =
      notification.update.sessionUpdate === 'agent_message_chunk'
        ? {
            role: 'assistant' as const,
            messageId:
              notification.update.messageId ??
              getPartiCraftMessageMeta(notification.update).messageId,
          }
        : undefined;
    applyChatStateChanges(entry, changes, streamChunkHint);
    if (
      notification.update.sessionUpdate === 'agent_thought_chunk' &&
      changes.length === 0 &&
      !clearedProgress &&
      entry.lastSnapshot
    ) {
      // Reasoning bodies remain discarded. Do not deep-clone a long transcript
      // or re-render it for every private token just to update one timestamp.
      if (previousActivity === entry.promptActivity) return entry.lastSnapshot;
      const previous = entry.lastSnapshot.promptActivity;
      const summaryChanged = thinkingSummaryChanged(
        previous?.thinkingSummary,
        entry.promptActivity?.thinkingSummary
      );
      if (
        !summaryChanged &&
        previous?.phase === 'thinking' &&
        entry.promptActivity?.phase === 'thinking' &&
        previous.promptAttemptId === entry.activePromptAttemptId &&
        Date.now() - (entry.lastNotifiedAt ?? 0) < 1000
      ) {
        if (entry.activityNotifyTimer === undefined) {
          const attempt = entry.activePromptAttemptId;
          const activitySessionId = notification.sessionId;
          entry.activityNotifyTimer = setTimeout(
            () => {
              entry.activityNotifyTimer = undefined;
              if (
                sessionsById.get(activitySessionId) === entry &&
                entry.activePromptAttemptId === attempt &&
                entry.promptActivity?.phase === 'thinking'
              )
                notify(activitySessionId, entry);
            },
            Math.max(0, 1000 - (Date.now() - (entry.lastNotifiedAt ?? 0)))
          );
        }
        return entry.lastSnapshot;
      }
    }
    return notify(notification.sessionId, entry);
  };

  const applyAcpPartiCraftSessionNotification: AcpChatSessionActions['applyAcpPartiCraftSessionNotification'] =
    (notification) => {
      const entry = getOrCreateEntry(notification.sessionId);
      const isReplaying =
        entry.chatState === ChatState.LoadingConversation ||
        isHistoryActivation(notification.sessionId);
      if (
        !isReplaying &&
        (entry.pendingCancelPromptAttemptId !== null ||
          (entry.suppressStaleStream && entry.activePromptAttemptId === null))
      ) {
        return entry.lastSnapshot ?? snapshotFromEntry(entry);
      }
      const changes = entry.adapter.applyPartiCraft(notification);
      // Same session-load replay fast path as applyAcpSessionNotification.
      if (entry.chatState === ChatState.LoadingConversation && entry.lastSnapshot) {
        applyChatStateChanges(
          entry,
          changes.filter((change) => change.type !== 'messages')
        );
        return entry.lastSnapshot;
      }
      applyChatStateChanges(entry, changes);
      const activity = currentPromptActivity(entry, notification.sessionId);
      const update = notification.update;
      if (
        activity &&
        entry.activeRunId &&
        update.sessionUpdate === 'status_message' &&
        'kind' in update.status &&
        update.status.kind === 'context_compaction' &&
        changes.some((change) => change.type === 'messages')
      ) {
        entry.promptActivity = {
          sessionId: activity.sessionId,
          promptAttemptId: activity.promptAttemptId,
          phase: 'phase' in update.status && update.status.phase === 'completed'
            ? 'context-updated'
            : 'compacting',
          lastEventAt: Date.now(),
        };
      }
      return notify(notification.sessionId, entry);
    };

  const applyPermissionRequest: AcpChatSessionActions['applyPermissionRequest'] = (request) => {
    const entry = getOrCreateEntry(request.request.sessionId);
    const changes = entry.adapter.applyPermissionRequest(request);
    applyChatStateChanges(entry, changes);
    entry.pendingUserInputRequestIds.add(
      acpPermissionUserInputRequestId(request.request.toolCall.toolCallId)
    );
    entry.chatState = ChatState.WaitingForUserInput;
    return notify(request.request.sessionId, entry);
  };

  const resolvePermissionRequest: AcpChatSessionActions['resolvePermissionRequest'] = (
    sessionId, toolCallId, generation, decision
  ) => {
    const entry = sessionsById.get(sessionId);
    if (!entry) return undefined;
    // Use the same adapter so a decision preserves in-flight tool and streaming state.
    const resolution = {
      generation, decision,
      request: { sessionId, toolCall: { toolCallId }, options: [] },
    };
    const changes = entry.adapter.applyPermissionRequest(resolution);
    if (!changes.length) return snapshotFromEntry(entry);
    applyChatStateChanges(entry, changes);
    return notify(sessionId, entry);
  };

  const cancelPermissionRequest: AcpChatSessionActions['cancelPermissionRequest'] = (
    sessionId,
    toolCallId,
    generation
  ) => {
    const entry = sessionsById.get(sessionId);
    if (!entry) {
      return undefined;
    }

    const changes = entry.adapter.cancelPermissionRequest(toolCallId, generation);
    applyChatStateChanges(entry, changes);
    entry.pendingUserInputRequestIds.delete(acpPermissionUserInputRequestId(toolCallId));
    return notify(sessionId, entry);
  };

  const applyElicitationRequest: AcpChatSessionActions['applyElicitationRequest'] = (request) => {
    const entry = getOrCreateEntry(request.sessionId);
    const changes = entry.adapter.applyElicitationRequest(request);
    applyChatStateChanges(entry, changes);
    entry.pendingUserInputRequestIds.add(acpElicitationUserInputRequestId(request.id));
    entry.chatState = ChatState.WaitingForUserInput;
    return notify(request.sessionId, entry);
  };

  const setElicitationStatus: AcpChatSessionActions['setElicitationStatus'] = (
    sessionId,
    elicitationId,
    status
  ) => {
    const entry = sessionsById.get(sessionId);
    if (!entry) {
      return undefined;
    }

    const changes = entry.adapter.applyElicitationStatus(elicitationId, status);
    if (changes.length === 0) {
      return snapshotFromEntry(entry);
    }

    applyChatStateChanges(entry, changes);
    return notify(sessionId, entry);
  };

  return {
    getSnapshot,
    applyHistoryPage,
    subscribe,
    deleteSnapshot,
    setSessionMetadata,
    startSessionLoad,
    finishSessionLoad,
    failSessionLoad,
    setSessionLoadError,
    setMessages,
    addPendingLocalSteerMessage,
    setChatState,
    resolveUserInputRequest,
    startPromptAttempt,
    startPromptCancellation,
    clearPromptCancellation,
    restorePromptCancellation,
    waitForPromptCancellation,
    finishPromptAttemptIfCurrent,
    clearActivePromptAttempt,
    isCurrentPromptAttempt,
    applyAcpSessionNotification,
    applyAcpPartiCraftSessionNotification,
    applyPermissionRequest,
    resolvePermissionRequest,
    cancelPermissionRequest,
    applyElicitationRequest,
    setElicitationStatus,
  };
}

const acpChatSessionStoreInternal = createAcpChatSessionStoreInternal();

export const acpChatSessionStore: AcpChatSessionStore = storeFromInternal(
  acpChatSessionStoreInternal
);

export const acpChatSessionActions: AcpChatSessionActions = actionsFromStore(
  acpChatSessionStoreInternal
);

interface AcpChatSessionSnapshotState {
  sessionId: string;
  snapshot: AcpChatSessionSnapshot | undefined;
}

export function useAcpChatSessionSnapshot(sessionId: string): AcpChatSessionSnapshot | undefined {
  const [snapshotState, setSnapshotState] = useState<AcpChatSessionSnapshotState>(() => ({
    sessionId,
    snapshot: acpChatSessionStoreInternal.getSnapshot(sessionId),
  }));

  useEffect(() => {
    setSnapshotState({
      sessionId,
      snapshot: acpChatSessionStoreInternal.getSnapshot(sessionId),
    });

    return acpChatSessionStoreInternal.subscribe(sessionId, (snapshot) => {
      setSnapshotState({ sessionId, snapshot });
    });
  }, [sessionId]);

  if (snapshotState.sessionId !== sessionId) {
    return acpChatSessionStoreInternal.getSnapshot(sessionId);
  }

  return snapshotState.snapshot;
}

function storeFromInternal(store: AcpChatSessionStoreInternal): AcpChatSessionStore {
  return {
    getSnapshot: store.getSnapshot,
    subscribe: store.subscribe,
  };
}

function actionsFromStore(store: AcpChatSessionStoreInternal): AcpChatSessionActions {
  return {
    applyHistoryPage: store.applyHistoryPage,
    deleteSnapshot: store.deleteSnapshot,
    applyAcpSessionNotification: store.applyAcpSessionNotification,
    applyAcpPartiCraftSessionNotification: store.applyAcpPartiCraftSessionNotification,
    applyPermissionRequest: store.applyPermissionRequest,
    resolvePermissionRequest: store.resolvePermissionRequest,
    cancelPermissionRequest: store.cancelPermissionRequest,
    applyElicitationRequest: store.applyElicitationRequest,
    setElicitationStatus: store.setElicitationStatus,
    setSessionMetadata: store.setSessionMetadata,
    startSessionLoad: store.startSessionLoad,
    finishSessionLoad: store.finishSessionLoad,
    failSessionLoad: store.failSessionLoad,
    setSessionLoadError: store.setSessionLoadError,
    setMessages: store.setMessages,
    addPendingLocalSteerMessage: store.addPendingLocalSteerMessage,
    setChatState: store.setChatState,
    resolveUserInputRequest: store.resolveUserInputRequest,
    startPromptAttempt: store.startPromptAttempt,
    startPromptCancellation: store.startPromptCancellation,
    clearPromptCancellation: store.clearPromptCancellation,
    restorePromptCancellation: store.restorePromptCancellation,
    waitForPromptCancellation: store.waitForPromptCancellation,
    finishPromptAttemptIfCurrent: store.finishPromptAttemptIfCurrent,
    clearActivePromptAttempt: store.clearActivePromptAttempt,
    isCurrentPromptAttempt: store.isCurrentPromptAttempt,
  };
}

interface StreamChunkCloneHint {
  role: Message['role'];
  messageId?: string;
}

function applyStreamingMessages(
  entry: StoreEntry,
  messages: Message[],
  hint: StreamChunkCloneHint
): void {
  const previous = entry.messages;
  const index = hint.messageId
    ? chunkMessageIndex(messages, hint.role, hint.messageId)
    : messages.length - 1;
  if (index < 0 || messages[index]?.role !== hint.role ||
      (messages.length !== previous.length && messages.length !== previous.length + 1)) {
    entry.messages = cloneMessages(messages);
    return;
  }
  const next = previous.slice();
  next[index] = cloneMessage(messages[index]);
  entry.messages = next;
  const projection = entry.projectedMessages;
  if (projection?.source === previous) {
    const projected = projection.messages.slice();
    projected[index] = cloneMessage(next[index]);
    entry.snapshotMessageCache.set(next[index], projected[index]);
    entry.projectedMessages = { source: next, messages: projected };
  }
}

function applyChatStateChanges(
  entry: StoreEntry,
  changes: AcpChatStateChange[],
  streamChunkHint?: StreamChunkCloneHint
): void {
  for (const change of changes) {
    switch (change.type) {
      case 'messages':
        if (streamChunkHint) applyStreamingMessages(entry, change.messages, streamChunkHint);
        else entry.messages = cloneMessages(change.messages);
        retainPendingLocalSteerMessageIds(entry);
        break;
      case 'tokenState':
        entry.tokenState = { ...entry.tokenState, ...change.tokenState };
        break;
      case 'progressMessage':
        entry.progressMessage = change.message;
        break;
      case 'sessionInfo':
        if (
          change.smartRouting &&
          !acceptRoutingUpdate(entry, change.smartRouting, change.activeRunId)
        )
          break;
        if (change.name && entry.session) {
          entry.session = { ...entry.session, name: change.name };
        }
        if (change.activeRunId !== undefined) {
          if (
            typeof change.activeRunId === 'string' &&
            (entry.cancelledRunIds.has(change.activeRunId) ||
              entry.pendingCancelPromptAttemptId !== null ||
              (entry.suppressStaleStream && entry.activePromptAttemptId === null))
          ) {
            break;
          }
          if (entry.activeRunId && change.activeRunId !== entry.activeRunId) {
            finishSteerStatuses(entry);
          }
          entry.activeRunId = change.activeRunId;
        }
        if (change.smartRouting && entry.session) {
          entry.session = {
            ...entry.session,
            smart_routing: change.smartRouting,
            ...(change.smartRouting.modelId
              ? {
                  model_config: {
                    ...(entry.session.model_config ?? { toolshim: false }),
                    model_name: change.smartRouting.modelId,
                  },
                }
              : {}),
          };
        }
        break;
      case 'localSteerConfirmed':
        updateSteerStatus(entry, change.messageId, 'applied');
        break;
      case 'localSteerStatus':
        if (matchesSteerRun(entry, change.runId))
          updateSteerStatus(entry, change.messageId, change.status);
        break;
      case 'notification':
        entry.notifications = [...entry.notifications, change.notification];
        break;
    }
  }
}

function matchesSteerRun(entry: StoreEntry, runId: string): boolean {
  return runId === (entry.activeRunId ?? entry.promptCancellationRestoreState?.activeRunId);
}

function updateSteerStatus(
  entry: StoreEntry,
  messageId: string,
  status: 'accepted' | 'applied'
): void {
  entry.pendingLocalSteerMessageIds.delete(messageId);
  const existing = entry.messages.find(
    (message) => message.id === messageId && message.metadata.steer
  );
  if (!existing) {
    if (entry.earlySteerStatus.get(messageId) !== 'applied') {
      entry.earlySteerStatus.set(messageId, status);
    }
    return;
  }
  if (existing.metadata.steerStatus === 'applied' || existing.metadata.steerStatus === status) return;
  entry.messages = entry.messages.map((message) =>
    message === existing
      ? { ...message, metadata: { ...message.metadata, steerStatus: status } }
      : message
  );
  entry.adapter = createAdapterForEntry(entry);
}

function finishSteerStatuses(entry: StoreEntry): void {
  entry.earlySteerStatus.clear();
  if (!entry.messages.some((message) => message.metadata.steerStatus === 'accepted')) return;
  entry.messages = entry.messages.map((message) =>
    message.metadata.steerStatus === 'accepted'
      ? { ...message, metadata: { ...message.metadata, steerStatus: 'notApplied' } }
      : message
  );
  entry.adapter = createAdapterForEntry(entry);
}

function acceptRoutingUpdate(
  entry: StoreEntry,
  routing: SmartRoutingState,
  sourceRun: string | null | undefined
): boolean {
  const current = entry.session?.smart_routing;
  if (
    current &&
    (routing.routeRevision < current.routeRevision ||
      (routing.routeRevision === current.routeRevision &&
        JSON.stringify(routing) !== JSON.stringify(current)))
  )
    return false;
  if (typeof sourceRun === 'string') {
    if (
      entry.pendingCancelPromptAttemptId ||
      !entry.activePromptAttemptId ||
      entry.chatState === ChatState.Idle
    )
      return false;
    if (entry.activeRunId && entry.activeRunId !== sourceRun) return false;
  }
  return true;
}

function shouldClearProgressMessage(notification: SessionNotification): boolean {
  switch (notification.update.sessionUpdate) {
    case 'agent_message_chunk':
    case 'agent_thought_chunk':
    case 'tool_call':
      return true;
    default:
      return false;
  }
}

function currentPromptActivity(entry: StoreEntry, sessionId: string): PromptActivity | undefined {
  const attempt = entry.activePromptAttemptId;
  if (
    !attempt ||
    entry.promptActivity?.promptAttemptId !== attempt ||
    entry.promptActivity.sessionId !== sessionId ||
    entry.pendingCancelPromptAttemptId ||
    entry.chatState === ChatState.LoadingConversation ||
    entry.chatState === ChatState.Idle ||
    entry.chatState === ChatState.WaitingForUserInput ||
    isHistoryActivation(sessionId)
  )
    return;
  return entry.promptActivity;
}

function recordPromptActivity(entry: StoreEntry, notification: SessionNotification): void {
  const activity = currentPromptActivity(entry, notification.sessionId);
  if (!activity) return;
  const update = notification.update;
  let phase: PromptActivity['phase'];
  let thinkingSummary: PromptActivity['thinkingSummary'];
  switch (update.sessionUpdate) {
    case 'agent_thought_chunk':
      // Record the signal and any explicitly distilled public summary metadata,
      // without ever reading or retaining raw private reasoning content.
      // A thought heartbeat belongs to a real server run, never merely
      // whichever prompt happens to be active when a delayed frame arrives.
      if (!entry.activeRunId || getPartiCraftActiveRunId(update) !== entry.activeRunId) return;
      phase = 'thinking';
      thinkingSummary = getPartiCraftThinkingSummary(update) ?? activity.thinkingSummary;
      break;
    case 'agent_message_chunk':
      if (getPartiCraftMessageMeta(update).messageError) {
        entry.promptActivity = undefined;
        return;
      }
      if (update.content.type === 'text' && !update.content.text) return;
      phase = 'responding';
      break;
    case 'tool_call':
      phase = 'tool';
      break;
    case 'tool_call_update':
      phase = update.status === 'completed' || update.status === 'failed' ? 'waiting' : 'tool';
      break;
    default:
      return;
  }
  entry.promptActivity = {
    sessionId: activity.sessionId,
    promptAttemptId: activity.promptAttemptId,
    phase,
    lastEventAt: Date.now(),
    ...(thinkingSummary ? { thinkingSummary } : {}),
  };
}

function thinkingSummaryChanged(
  previous: PromptActivity['thinkingSummary'],
  next: PromptActivity['thinkingSummary']
): boolean {
  if (previous === next) return false;
  if (!previous || !next) return true;
  if (previous.current !== next.current) return true;
  if (previous.steps.length !== next.steps.length) return true;
  return previous.steps.some((step, index) => step !== next.steps[index]);
}

function clonePromptActivity(activity: PromptActivity): PromptActivity {
  return {
    ...activity,
    ...(activity.thinkingSummary
      ? {
          thinkingSummary: {
            ...activity.thinkingSummary,
            steps: [...activity.thinkingSummary.steps],
          },
        }
      : {}),
  };
}

function resetReplayState(entry: StoreEntry): void {
  entry.history = undefined;
  entry.messages = [];
  entry.previousAttempt = false;
  entry.currentMessageIds.clear();
  entry.previousMessageIds = undefined;
  entry.tokenState = { ...initialTokenState };
  entry.notifications = [];
  entry.progressMessage = undefined;
  entry.promptActivity = undefined;
  entry.activeRunId = null;
  clearEntryCancelTimeout(entry);
  entry.pendingCancelPromptAttemptId = null;
  entry.promptCancellationRestoreState = null;
  entry.suppressStaleStream = false;
  entry.pendingUserInputRequestIds.clear();
  entry.pendingLocalSteerMessageIds.clear();
  entry.earlySteerStatus.clear();
  entry.snapshotMessageCache = new WeakMap();
  entry.adapter = createAcpSessionNotificationAdapter();
}

export function acpPermissionUserInputRequestId(toolCallId: string): string {
  return `permission:${toolCallId}`;
}

export function acpElicitationUserInputRequestId(elicitationId: string): string {
  return `elicitation:${elicitationId}`;
}

function retainPendingLocalSteerMessageIds(entry: StoreEntry): void {
  if (entry.pendingLocalSteerMessageIds.size === 0) {
    return;
  }

  const messageIds = new Set(entry.messages.map((message) => message.id).filter(Boolean));
  entry.pendingLocalSteerMessageIds = new Set(
    [...entry.pendingLocalSteerMessageIds].filter((messageId) => messageIds.has(messageId))
  );
}

function discardPendingLocalSteerMessages(entry: StoreEntry): void {
  if (entry.pendingLocalSteerMessageIds.size === 0) {
    return;
  }

  entry.messages = entry.messages.filter(
    (message) => !message.id || !entry.pendingLocalSteerMessageIds.has(message.id)
  );
  entry.pendingLocalSteerMessageIds.clear();
  entry.adapter = createAdapterForEntry(entry);
}

function createAdapterForEntry(entry: StoreEntry): AcpSessionNotificationAdapter {
  return createAcpSessionNotificationAdapter(
    entry.messages,
    streamedLocalSteerTextByMessageId(entry),
    entry.messages.length ? entry.adapter.pending : undefined
  );
}

function streamedLocalSteerTextByMessageId(entry: StoreEntry): Map<string, string> {
  const ids = new Set(entry.messages.filter((m) => m.metadata.steer).map((m) => m.id));
  // queuedSteer confirms acceptance, not a streamed text chunk. The accepted
  // optimistic body must never become the echo cursor when rebuilding state.
  return new Map([...entry.adapter.getStreamedSteerText()].filter(([id]) => ids.has(id)));
}

// Array identity changes on every transcript write, independently of activity updates.
const revisions = new WeakMap<Message[], number>();
let nextRevision = 0;

function snapshotFromEntry(entry: StoreEntry): AcpChatSessionSnapshot {
  if (!revisions.has(entry.messages)) revisions.set(entry.messages, ++nextRevision);
  if (entry.projectedMessages?.source !== entry.messages) {
    entry.projectedMessages = {
      source: entry.messages,
      messages: cloneSnapshotMessages(entry.messages, entry.snapshotMessageCache),
    };
  }
  return {
    ...(entry.history ? { history: entry.history } : {}),
    session: entry.session,
    messagesRevision: revisions.get(entry.messages),
    messages: entry.projectedMessages.messages.slice(),
    tokenState: { ...entry.tokenState },
    notifications: [...entry.notifications],
    progressMessage: entry.progressMessage,
    ...(entry.promptActivity ? { promptActivity: clonePromptActivity(entry.promptActivity) } : {}),
    chatState: entry.chatState,
    sessionLoadError: entry.sessionLoadError,
    activePromptAttemptId: entry.activePromptAttemptId,
    ...(entry.promptStartedAt !== undefined ? { promptStartedAt: entry.promptStartedAt } : {}),
    activeRunId: entry.activeRunId,
    pendingCancelPromptAttemptId: entry.pendingCancelPromptAttemptId,
  };
}

function cloneSnapshotMessages(
  messages: Message[],
  cache: WeakMap<Message, Message>
): Message[] {
  return messages.map((message) => {
    let cached = cache.get(message);
    if (!cached) {
      cached = cloneMessage(message);
      cache.set(message, cached);
    }
    return cached;
  });
}

function cloneMessages(messages: Message[]): Message[] {
  return messages.map(cloneMessage);
}
