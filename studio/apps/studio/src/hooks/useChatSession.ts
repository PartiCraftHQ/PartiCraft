import { selectEvidence } from '../acp/evidence';
import { useCallback, useEffect, useLayoutEffect, useMemo, useRef } from 'react';
import { defineMessages, useIntl } from '../i18n';
import { AppEvents } from '../constants/events';
import { toastError } from '../toasts';
import { playTactileCompletionChime } from '../utils/completionSound';
import { getCompletionSoundMode } from '../utils/uiPreferences';
import { ChatState } from '../types/chatState';

import type { TokenState } from '../types/chat';
import type { Session } from '../types/session';

import {
  createUserMessage,
  type ImageData,
  type Message,
  type NotificationEvent,
  type UserInput,
} from '../types/message';
import { errorMessage } from '../utils/conversionUtils';
import type { UseChatSessionParams, UseChatSessionResult } from './useChatSessionTypes';
import { resolveAcpElicitationRequest } from '../acp/elicitationRequests';
import { acpChatSessionController } from '../acp/chatSessionController';
import {
  acpChatSessionActions,
  acpChatSessionStore,
  useAcpChatSessionSnapshot,
} from '../acp/chatSessionStore';
import { acpSteerSession } from '../acp/prompt';
import { isAcpRecovering } from '../acp/acpConnection';

const initialTokenState: TokenState = {
  inputTokens: 0,
  outputTokens: 0,
  totalTokens: 0,
  accumulatedInputTokens: 0,
  accumulatedOutputTokens: 0,
  accumulatedTotalTokens: 0,
};

function isClearCommand(message: string): boolean {
  return message.trim() === '/clear';
}

function isSlashCommand(message: string): boolean {
  return message.trim().startsWith('/');
}

const i18n = defineMessages({
  notificationTitle: {
    id: 'chat.notification.taskComplete.title',
    defaultMessage: 'PartiCraft finished the task.',
  },
  notificationBody: {
    id: 'chat.notification.taskComplete.body',
    defaultMessage: 'Click here to bring PartiCraft back into focus.',
  },
  noResponse: {
    id: 'chat.agent.noResponse',
    defaultMessage: 'No reply received.',
  },
  incompleteResponse: {
    id: 'chat.agent.incompleteResponse',
    defaultMessage: 'The reply was incomplete.',
  },
  stopTasksFailed: {
    id: 'chat.backgroundStopFailed',
    defaultMessage:
      'Some background stop requests were not confirmed. Review the task status before retrying.',
  },
  restartFailedTitle: {
    id: 'chat.restartFromMessageFailed',
    defaultMessage: 'Could not restart from this message',
  },
});

export function useChatSession({
  sessionId,
  onStreamFinish,
  onSessionLoaded,
  isActiveSession = true,
}: UseChatSessionParams): UseChatSessionResult {
  const intl = useIntl();
  const activeSessionRef = useRef(isActiveSession);
  activeSessionRef.current = isActiveSession;
  const acpSnapshot = useAcpChatSessionSnapshot(sessionId);
  const messages = acpSnapshot?.messages ?? [];
  const session = acpSnapshot?.session;
  const chatState = acpSnapshot?.chatState ?? ChatState.LoadingConversation;
  const progressMessage = acpSnapshot?.progressMessage;
  const promptActivity = acpSnapshot?.promptActivity;
  const activePromptAttemptId = acpSnapshot?.activePromptAttemptId;
  const sessionLoadError = acpSnapshot?.sessionLoadError;
  const tokenState = acpSnapshot?.tokenState ?? initialTokenState;
  const queueProcessingBlocked = acpSnapshot?.pendingCancelPromptAttemptId != null;
  const hasActiveRun = acpSnapshot?.activeRunId != null;

  const snapshotRef = useRef(acpSnapshot);
  snapshotRef.current = acpSnapshot;

  const getCurrentSnapshot = useCallback(
    () => acpChatSessionStore.getSnapshot(sessionId) ?? snapshotRef.current,
    [sessionId]
  );

  useEffect(() => {
    const handleSessionRenamed = (event: Event) => {
      const {
        sessionId: renamedSessionId,
        newName,
        userInitiated,
      } = (event as CustomEvent<{ sessionId: string; newName: string; userInitiated?: boolean }>)
        .detail;

      if (renamedSessionId !== sessionId) {
        return;
      }

      const currentSession = getCurrentSnapshot()?.session;
      if (!currentSession || (currentSession.name === newName && !userInitiated)) {
        return;
      }

      const updatedSession = {
        ...currentSession,
        name: newName,
        ...(userInitiated && { user_set_name: true }),
      };
      acpChatSessionActions.setSessionMetadata(sessionId, updatedSession);
    };

    window.addEventListener(AppEvents.SESSION_RENAMED, handleSessionRenamed);
    return () => window.removeEventListener(AppEvents.SESSION_RENAMED, handleSessionRenamed);
  }, [getCurrentSnapshot, sessionId]);

  const onFinish = useCallback(
    async (error?: string, title?: string): Promise<void> => {
      if (error) {
        const isCredits = /余额不足|额度不足|HTTP\s*402|Insufficient\s+Balance/i.test(error);
        toastError({
          title: title ?? (isCredits ? 'API 额度不足' : '消息发送失败'),
          msg: error,
        });
      } else {
        try {
          const notificationsEnabled = await window.electron.getSetting('enableNotifications');
          if (notificationsEnabled === true) {
            // Chromium can report hasFocus() in multiple renderer windows at
            // once. Only Electron knows whether this sender window is active.
            const windowFocused = await window.electron.isWindowFocused();
            void playTactileCompletionChime({ isBackground: !windowFocused });
            if (!activeSessionRef.current || !windowFocused) {
              window.electron.showNotification({
                title: intl.formatMessage(i18n.notificationTitle),
                body: intl.formatMessage(i18n.notificationBody),
              });
            }
          } else if (getCompletionSoundMode() === 'always') {
            void playTactileCompletionChime({ isBackground: true });
          }
        } catch (notifyError) {
          console.warn('Failed to show task completion notification:', notifyError);
        }
      }

      onStreamFinish();
    },
    [intl, onStreamFinish]
  );

  const submitToAcpSession = useCallback(
    async (
      targetSessionId: string,
      userMessage: Message,
      continuation?: boolean,
      isFirstTurn?: boolean
    ) => {
      await acpChatSessionController.submitMessage(targetSessionId, userMessage, {
        getCurrentSnapshot: () =>
          targetSessionId === sessionId
            ? getCurrentSnapshot()
            : acpChatSessionStore.getSnapshot(targetSessionId),
        onFinish,
        onComplete: (runId) => window.electron.taskbar?.complete(targetSessionId, runId),
        noResponseMessage: intl.formatMessage(i18n.noResponse),
        incompleteResponseMessage: intl.formatMessage(i18n.incompleteResponse),
        ...(continuation ? { continuation: true } : {}),
        ...(isFirstTurn ? { isFirstTurn: true } : {}),
      });
    },
    [getCurrentSnapshot, intl, onFinish, sessionId]
  );

  const retrySessionLoad = useCallback(
    () => acpChatSessionController.loadSession(sessionId, { onSessionLoaded }),
    [sessionId, onSessionLoaded]
  );

  useLayoutEffect(() => {
    return isActiveSession && sessionId
      ? selectEvidence(sessionId, () => {
          const snapshot = acpChatSessionStore.getSnapshot(sessionId);
          return snapshot?.chatState === ChatState.Idle && !snapshot.activePromptAttemptId && !snapshot.activeRunId;
        })
      : undefined;
  }, [isActiveSession, sessionId]);

  // Load session on mount or sessionId change
  useEffect(() => {
    void retrySessionLoad();
  }, [retrySessionLoad, isActiveSession]);

  const handleSubmit = useCallback(
    async (input: UserInput) => {
      if (isAcpRecovering()) {
        return false;
      }

      const { msg: userMessage, images } = input;
      const currentSnapshot = getCurrentSnapshot();

      if (
        !currentSnapshot?.session ||
        currentSnapshot.chatState !== ChatState.Idle ||
        currentSnapshot.activePromptAttemptId != null ||
        currentSnapshot.activeRunId != null ||
        currentSnapshot.pendingCancelPromptAttemptId != null
      ) {
        return false;
      }

      const currentMessages = currentSnapshot.messages;
      const hasExistingMessages = currentMessages.length > 0;
      const hasNewMessage = userMessage.trim().length > 0 || images.length > 0;
      const clearsConversation = hasNewMessage && isClearCommand(userMessage);

      if (!hasNewMessage && !hasExistingMessages) {
        return false;
      }

      // Emit session-created event for first message in a new session
      if (!hasExistingMessages && hasNewMessage) {
        window.dispatchEvent(new CustomEvent(AppEvents.SESSION_CREATED));
      }

      const newMessage = hasNewMessage
        ? createUserMessage(userMessage, images)
        : currentMessages[currentMessages.length - 1];
      const messagesForStore = clearsConversation
        ? []
        : hasNewMessage
          ? [...currentMessages, newMessage]
          : [...currentMessages];

      if (clearsConversation || hasNewMessage) {
        acpChatSessionActions.setMessages(sessionId, messagesForStore);
      }

      // The controller claims the prompt synchronously. Its promise represents
      // the whole run, not accepting the draft: release the composer now so
      // later requirements can be queued while the Agent is still working.
      const isFirstTurn = !hasExistingMessages && hasNewMessage && !clearsConversation;
      void submitToAcpSession(sessionId, newMessage, input.continuation, isFirstTurn).catch(
        (error) => {
          void onFinish(errorMessage(error));
        }
      );
      return true;
    },
    [getCurrentSnapshot, onFinish, sessionId, submitToAcpSession]
  );

  const onSteerQueuedMessage = useCallback(
    async (input: UserInput): Promise<boolean> => {
      const { msg: userMessage, images } = input;
      const hasNewMessage = userMessage.trim().length > 0 || images.length > 0;
      if (!hasNewMessage) {
        return false;
      }

      if (isSlashCommand(userMessage)) {
        return false;
      }

      const activeRunId = getCurrentSnapshot()?.activeRunId;
      if (!activeRunId) {
        return false;
      }

      try {
        const steeredMessage = createUserMessage(userMessage, images);
        const response = await acpSteerSession(sessionId, steeredMessage, activeRunId);
        const localSteerMessage: Message = {
          ...steeredMessage,
          id: response.messageId,
          metadata: { ...steeredMessage.metadata, steer: true, steerStatus: 'accepted' },
        };
        const latestSnapshot = acpChatSessionStore.getSnapshot(sessionId) ?? getCurrentSnapshot();
        if (latestSnapshot?.activeRunId !== activeRunId) {
          // The server already accepted this message identity. A late response
          // must not turn it back into an ordinary queued prompt and send twice.
          if (
            latestSnapshot &&
            !latestSnapshot.activePromptAttemptId &&
            !latestSnapshot.activeRunId &&
            !latestSnapshot.pendingCancelPromptAttemptId
          ) {
            void acpChatSessionController.restoreSession(sessionId);
          }
          return true;
        }

        const currentMessages = latestSnapshot.messages;

        if (!currentMessages.some((message) => message.id === response.messageId)) {
          acpChatSessionActions.addPendingLocalSteerMessage(sessionId, localSteerMessage);
        }

        return true;
      } catch (error) {
        console.warn('Failed to steer ACP session:', error);
        // Invalid params is a definite server rejection (for example a run
        // ending before dispatch). A transport failure may follow acceptance;
        // let the queue pause with its error instead of silently resending.
        if (
          error &&
          typeof error === 'object' &&
          'code' in error &&
          (error.code === -32602 || error.code === -32601)
        ) {
          return false;
        }
        throw error;
      }
    },
    [getCurrentSnapshot, sessionId]
  );

  const submitElicitationResponse = useCallback(
    async (elicitationId: string, userData: Record<string, unknown>) => {
      const currentSnapshot = getCurrentSnapshot();

      if (
        !currentSnapshot?.session ||
        currentSnapshot.chatState === ChatState.LoadingConversation
      ) {
        return false;
      }

      if (!resolveAcpElicitationRequest(sessionId, elicitationId, userData)) {
        console.error('No pending ACP elicitation request found', { sessionId, elicitationId });
        return false;
      }

      return true;
    },
    [getCurrentSnapshot, sessionId]
  );

  const stopStreaming = useCallback(() => {
    const snapshot = getCurrentSnapshot();
    const directory = snapshot?.session?.working_dir;
    const since = snapshot?.promptStartedAt;
    const through = Date.now() / 1000;
    acpChatSessionController.stop(sessionId);
    if (snapshot?.activePromptAttemptId && directory && since !== undefined) {
      void Promise.resolve()
        .then(() =>
          window.electron.geometry.cancelTasks(directory, { mode: 'turn', since, through })
        )
        .then((result) => {
          if (!result.ok) throw new Error(result.summary);
        })
        .catch((error) =>
          toastError({ title: intl.formatMessage(i18n.stopTasksFailed), msg: errorMessage(error) })
        );
    }
  }, [getCurrentSnapshot, intl, sessionId]);

  const onMessageUpdate = useCallback(
    async (
      messageId: string,
      newContent: string,
      editType: 'fork' | 'edit',
      retainedImages: ImageData[]
    ) => {
      try {
        await acpChatSessionController.updateMessage(
          sessionId,
          messageId,
          newContent,
          editType,
          retainedImages,
          {
            getCurrentSnapshot,
            onFinish,
            onComplete: (runId) => window.electron.taskbar?.complete(sessionId, runId),
            noResponseMessage: intl.formatMessage(i18n.noResponse),
            incompleteResponseMessage: intl.formatMessage(i18n.incompleteResponse),
          }
        );
      } catch (error) {
        const errorMsg = errorMessage(error);
        console.error('Failed to edit message:', error);
        toastError({
          title: intl.formatMessage(i18n.restartFailedTitle),
          msg: errorMsg,
        });
      }
    },
    [getCurrentSnapshot, intl, onFinish, sessionId]
  );

  const updateSession = useCallback(
    (updater: (session: Session) => Session) => {
      const currentSession = getCurrentSnapshot()?.session;
      if (!currentSession) return;

      const nextSession = updater(currentSession);
      acpChatSessionActions.setSessionMetadata(sessionId, nextSession);
    },
    [getCurrentSnapshot, sessionId]
  );
  const notificationsMap = useMemo(() => {
    return (acpSnapshot?.notifications ?? []).reduce((map, notification) => {
      const key = notification.request_id;
      if (!map.has(key)) {
        map.set(key, []);
      }
      map.get(key)!.push(notification);
      return map;
    }, new Map<string, NotificationEvent[]>());
  }, [acpSnapshot?.notifications]);

  return {
    history: acpSnapshot?.history,
    sessionLoadError,
    messages,
    session,
    chatState,
    progressMessage,
    promptActivity,
    activePromptAttemptId,
    updateSession,
    handleSubmit,
    onSteerQueuedMessage,
    submitElicitationResponse,
    stopStreaming,
    retrySessionLoad,
    tokenState,
    notifications: notificationsMap,
    pauseQueueOnStop: false,
    queueProcessingBlocked,
    hasActiveRun,
    onMessageUpdate,
  };
}
