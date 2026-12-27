import { resumeEvidence } from './evidence';
import { v7 as uuidv7 } from 'uuid';
import type { PartiCraftExtension } from '@tianix/agent-client';
import { AppEvents } from '../constants/events';
import { ChatState } from '../types/chatState';
import type { Session } from '../types/session';
import {
  chatDraftKey,
  decodeDraftText,
  encodeDraftText,
  mergePendingDraftText,
  pendingChatDraftKey,
  readCurrentChatDraft,
  writeChatDraft,
} from '../utils/chatDraftStorage';
import { showExtensionLoadResults } from '../utils/extensionErrorUtils';
import {
  createUserMessage,
  getElicitationContent,
  getPendingToolConfirmationIds,
  getTurnError,
  type ImageData,
  type Message,
} from '../types/message';
import {
  acpChatSessionActions,
  acpChatSessionStore,
  type AcpChatSessionSnapshot,
} from './chatSessionStore';
import { cancelAcpElicitationRequestsForSession } from './elicitationRequests';
import {
  acpTurnStatus,
  formatAcpError,
  parseAcpCreditsExhaustedError,
} from './errors';
import { cancelAcpPermissionRequestsForSession } from './permissionRequests';
import { acpCancelPrompt, acpPromptSession } from './prompt';
import { invalidateStudioIntent, markConversationRewound } from './studioContext';
import { captureSessionLifecycle, isCurrentSessionLifecycle } from './sessionLifecycle';
import { turnNotice } from './turnNotice';
import { toast } from 'react-toastify';
import { cancelJobContinuations } from './jobContinuation';
import {
  acpForkSession,
  acpLoadSession,
  acpNewSession,
  acpTruncateSessionConversation,
  isAcpSessionLoadInFlight,
  ensureAcpSessionActivated,
  sessionInfoToSession,
  type AcpRecipeOptions,
} from './sessions';

export interface AcpLoadSessionOptions {
  onSessionLoaded?: () => void;
}

export interface AcpSnapshotOptions {
  getCurrentSnapshot(): AcpChatSessionSnapshot | undefined;
}

export interface AcpSubmitMessageOptions extends AcpSnapshotOptions {
  continuation?: boolean;
  isFirstTurn?: boolean;
  authorizeDispatch?: () => Promise<boolean>;
  continuationGuard?: () => Promise<boolean>;
  onFinish(error?: string, title?: string): void | Promise<void>;
  onComplete?: (runId: string) => void;
  noResponseMessage?: string;
  incompleteResponseMessage?: string;
}

export interface AcpChatSessionController {
  createSession(
    cwd: string,
    particraftExtensions: PartiCraftExtension[] | undefined,
    recipe?: AcpRecipeOptions
  ): Promise<Session>;
  loadSession(sessionId: string, options?: AcpLoadSessionOptions): Promise<void>;
  restoreSession(sessionId: string): Promise<void>;
  submitMessage(
    sessionId: string,
    userMessage: Message,
    options: AcpSubmitMessageOptions
  ): Promise<void>;
  stop(sessionId: string): void;
  updateMessage(
    sessionId: string,
    messageId: string,
    newContent: string,
    editType: 'fork' | 'edit',
    retainedImages: ImageData[],
    options: AcpSubmitMessageOptions
  ): Promise<void>;
}

function hasNewVisibleAgentOutput(
  before: AcpChatSessionSnapshot | undefined,
  after: AcpChatSessionSnapshot | undefined
): boolean {
  if (!before || !after) {
    return true;
  }
  const previousAssistantIds = new Set(
    before.messages.filter((message) => message.role === 'assistant').map((message) => message.id)
  );
  return after.messages.some((message) => {
    if (
      message.role !== 'assistant' ||
      message.metadata.userVisible === false ||
      (message.id && previousAssistantIds.has(message.id))
    ) {
      return false;
    }
    return message.content.some((content) => {
      if (content.type === 'text') return content.text.trim().length > 0;
      return [
        'image',
        'toolRequest',
        'toolResponse',
        'toolConfirmationRequest',
        'actionRequired',
        'systemNotification',
      ].includes(content.type);
    });
  });
}

function endsWithUnansweredReasoning(
  before: AcpChatSessionSnapshot | undefined,
  after: AcpChatSessionSnapshot | undefined
): boolean {
  if (!before || !after || after.chatState === ChatState.WaitingForUserInput) return false;
  if (getPendingToolConfirmationIds(after.messages).size) return false;
  const previousIds = new Set(before.messages.map((message) => message.id).filter(Boolean));
  const newMessages = after.messages.filter(
    (message) =>
      message.metadata.userVisible !== false && (!message.id || !previousIds.has(message.id))
  );
  const current = newMessages.filter((message) => message.role === 'assistant');
  if (
    current.some(
      (message) =>
        message.metadata.outputTokenLimitReached ||
        message.metadata.messageError ||
        getElicitationContent(message) ||
        message.content.some(
          (content) =>
            content.type === 'systemNotification' &&
            (content.notificationType === 'turnError' ||
              content.notificationType === 'creditsExhausted' ||
              content.notificationType === 'inlineMessage')
        )
    )
  )
    return false;
  // A failed tool may be followed by a successful correction. Only the
  // terminal receipt can stand in for a visible failure on legacy servers.
  const receipt = newMessages.flatMap(message => message.content)
    .filter(content => content.type === 'toolResponse').at(-1);
  if (receipt && (receipt.toolResult.status === 'error' ||
      (receipt.toolResult.status === 'success' && typeof receipt.toolResult.value === 'object' &&
       receipt.toolResult.value !== null && 'isError' in receipt.toolResult.value &&
       receipt.toolResult.value.isError === true))) return false;
  const publicReplies = current.filter((message) =>
    message.content.some(
      (content) =>
        content.type === 'image' || (content.type === 'text' && content.text.trim().length > 0)
    )
  );
  // An explicit commentary channel is progress, never a completed answer.
  // Untagged legacy text stays compatible without guessing from its wording.
  if (publicReplies.length > 0) {
    return publicReplies.every((message) => message.metadata.messageChannel === 'commentary');
  }
  if (receipt) return true;
  const last = current.at(-1);
  return Boolean(
    last &&
    last.content.some(
      (content) =>
        content.type === 'redactedThinking' ||
        (content.type === 'thinking' && content.thinking.trim())
    ) &&
    last.content.every(
      (content) =>
        content.type === 'thinking' ||
        content.type === 'redactedThinking' ||
        (content.type === 'text' && !content.text.trim())
    )
  );
}

function hasNewCompletedReply(
  before: AcpChatSessionSnapshot | undefined,
  after: AcpChatSessionSnapshot | undefined
): boolean {
  if (!after || after.chatState === ChatState.WaitingForUserInput) return false;
  const previousIds = new Set(before?.messages.map((message) => message.id).filter(Boolean));
  const reply = [...after.messages]
    .reverse()
    .find(
      (message) =>
        message.role === 'assistant' &&
        message.metadata.userVisible !== false &&
        (!message.id || !previousIds.has(message.id)) &&
        message.metadata.messageChannel !== 'commentary' &&
        message.content.some(
          (content) =>
            content.type === 'image' || (content.type === 'text' && Boolean(content.text.trim()))
        )
    );
  return Boolean(reply && !reply.metadata.messageError && !reply.metadata.outputTokenLimitReached);
}

function assertNoPendingPromptCancellation(sessionId: string): void {
  const snapshot = acpChatSessionStore.getSnapshot(sessionId);
  if (snapshot?.pendingCancelPromptAttemptId) {
    throw new Error('Cannot submit while prompt cancellation is pending');
  }
}

async function forkSessionWithEditedMessage(
  sessionId: string,
  message: Message,
  editedMessage: string,
  editedImages: ImageData[]
): Promise<void> {
  const generation = captureSessionLifecycle(sessionId);
  const targetSessionId = await acpForkSession(
    sessionId,
    message.created,
    undefined,
    message.id ?? undefined
  );
  if (!isCurrentSessionLifecycle(sessionId, generation)) return;

  const event = new CustomEvent(AppEvents.SESSION_FORKED, {
    detail: {
      sourceSessionId: sessionId,
      newSessionId: targetSessionId,
      shouldStartAgent: true,
      editedMessage,
      editedImages,
    },
  });
  window.dispatchEvent(event);
}

async function createSession(
  cwd: string,
  particraftExtensions: PartiCraftExtension[] | undefined,
  recipe?: AcpRecipeOptions
): Promise<Session> {
  const { sessionId, sessionInfo, meta } = await acpNewSession(cwd, particraftExtensions, recipe);
  const session = sessionInfoToSession(sessionInfo, meta);

  showExtensionLoadResults(meta.extensionResults);
  window.dispatchEvent(
    new CustomEvent(AppEvents.SESSION_EXTENSIONS_LOADED, { detail: { sessionId } })
  );
  acpChatSessionActions.finishSessionLoad(sessionId, session);

  return session;
}

async function loadSession(sessionId: string, options: AcpLoadSessionOptions = {}): Promise<void> {
  const cached = acpChatSessionStore.getSnapshot(sessionId);
  if (cached?.session && !cached.sessionLoadError) {
    await resumeEvidence(sessionId, cached.session.working_dir);
    window.dispatchEvent(
      new CustomEvent(AppEvents.SESSION_EXTENSIONS_LOADED, { detail: { sessionId } })
    );
    options.onSessionLoaded?.();
    return;
  }

  await loadSessionFromServer(sessionId, options);
}

async function restoreSession(sessionId: string): Promise<void> {
  const cached = acpChatSessionStore.getSnapshot(sessionId);
  await loadSessionFromServer(
    sessionId,
    {},
    !!(cached?.activePromptAttemptId || cached?.activeRunId)
  );
}

async function loadSessionFromServer(
  sessionId: string,
  options: AcpLoadSessionOptions = {},
  replay = false
): Promise<void> {
  const previous = acpChatSessionStore.getSnapshot(sessionId);
  const historyWindow =
    replay && previous?.history && previous.messages[0]?.id
      ? { firstMessageId: previous.messages[0].id, nextCursor: previous.history.nextCursor }
      : undefined;
  const generation = captureSessionLifecycle(sessionId);
  if (!isCurrentSessionLifecycle(sessionId, generation)) return;
  if (!isAcpSessionLoadInFlight(sessionId)) {
    acpChatSessionActions.startSessionLoad(sessionId);
  }

  try {
    const { sessionInfo, meta, historyPage } = await (replay
      ? acpLoadSession(sessionId, true)
      : acpLoadSession(sessionId));
    if (!isCurrentSessionLifecycle(sessionId, generation)) return;

    if (historyPage) {
      acpChatSessionActions.applyHistoryPage(sessionId, historyPage);
      if (
        historyPage.requiresActivation ||
        getPendingToolConfirmationIds(historyPage.messages).size
      ) {
        await ensureAcpSessionActivated(sessionId);
        if (!isCurrentSessionLifecycle(sessionId, generation)) return;
      }
    }

    showExtensionLoadResults(meta.extensionResults);
    window.dispatchEvent(
      new CustomEvent(AppEvents.SESSION_EXTENSIONS_LOADED, { detail: { sessionId } })
    );
    if (historyWindow)
      acpChatSessionActions.finishSessionLoad(
        sessionId,
        sessionInfoToSession(sessionInfo, meta),
        historyWindow
      );
    else
      acpChatSessionActions.finishSessionLoad(sessionId, sessionInfoToSession(sessionInfo, meta));
    options.onSessionLoaded?.();
  } catch (error) {
    if (!isCurrentSessionLifecycle(sessionId, generation)) return;
    console.error('Failed to load ACP session:', error);
    acpChatSessionActions.failSessionLoad(sessionId, formatAcpError(error));
  }
}

// A stopped attempt stays revoked for as long as its async guards can run.
// Removing a settled attempt from this map cannot reopen the captured signal.
const promptAttempts = new Map<string, AbortController>();

async function submitMessage(
  sessionId: string,
  userMessage: Message,
  options: AcpSubmitMessageOptions
): Promise<void> {
  const generation = captureSessionLifecycle(sessionId);
  if (!isCurrentSessionLifecycle(sessionId, generation)) return;
  assertNoPendingPromptCancellation(sessionId);

  const snapshot = acpChatSessionStore.getSnapshot(sessionId);
  if (snapshot?.activePromptAttemptId) {
    return;
  }

  const promptAttemptId = uuidv7();
  const userMessageId = userMessage.id || promptAttemptId;
  const currentError = (messages: Message[]) => messages.find((m) =>
    getTurnError(m)?.userMessageId === userMessageId && !snapshot?.messages.some(old => old.id === m.id)
  );
  // Only a live prompt can finish here. Replaying the same card never emits a toast.
  const finishNotice = (messages: Message[], card: Message) => {
    const existing = messages.find(m => m.id === card.id);
    if (existing !== card) {
      acpChatSessionActions.setMessages(sessionId, existing
        ? messages.map(m => m === existing ? { ...m, content: card.content } : m)
        : [...messages, card]);
    }
    const error = getTurnError(card);
    if (error) void options.onFinish(error.msg, error.title);
    else void options.onFinish(options.continuation ? 'Incomplete response' : undefined);
  };
  const attempt = new AbortController();
  promptAttempts.set(promptAttemptId, attempt);
  const mayDispatch = () =>
    !attempt.signal.aborted &&
    isCurrentSessionLifecycle(sessionId, generation) &&
    acpChatSessionActions.isCurrentPromptAttempt(sessionId, promptAttemptId) &&
    acpChatSessionStore.getSnapshot(sessionId)?.pendingCancelPromptAttemptId == null;
  acpChatSessionActions.startPromptAttempt(sessionId, promptAttemptId);
  if (!options.continuation) {
    const promptText = userMessage.content
      .filter((item): item is Extract<typeof item, { type: 'text' }> => item.type === 'text')
      .map((item) => item.text)
      .join('\n');
    window.dispatchEvent(
      new CustomEvent(AppEvents.SESSION_PROMPT_STARTED, {
        detail: { sessionId, text: promptText },
      })
    );
  }

  try {
    const promptResponse = await acpPromptSession(
      sessionId,
      userMessage,
      options.continuation,
      async () => mayDispatch() &&
        (!options.continuationGuard || await options.continuationGuard()) && mayDispatch(),
      {
        isFirstTurn: options.isFirstTurn,
        // The prompt helper reads first-turn settings after provider validation.
        // Always install its final guard, even for ordinary user prompts.
        authorizeDispatch: async () => mayDispatch() &&
          (!options.authorizeDispatch || await options.authorizeDispatch()) && mayDispatch(),
      }
    );
    if (!isCurrentSessionLifecycle(sessionId, generation)) return;
    if (acpChatSessionActions.clearPromptCancellation(sessionId, promptAttemptId)) {
      return;
    }
    if (acpChatSessionActions.finishPromptAttemptIfCurrent(sessionId, promptAttemptId)) {
      if (promptResponse.stopReason !== 'cancelled') {
        // The final notification can reach the store before React rerenders.
        // Never replace that newer output with the hook's previous snapshot.
        const currentSnapshot =
          acpChatSessionStore.getSnapshot(sessionId) ?? options.getCurrentSnapshot();
        const initialSnapshot = snapshot;
        const messages = currentSnapshot?.messages ?? initialSnapshot?.messages ?? [];
        const terminal = currentError(messages);
        if (terminal) return finishNotice(messages, terminal);
        const noOutput = !hasNewVisibleAgentOutput(initialSnapshot, currentSnapshot);
        const incomplete =
          promptResponse.stopReason === 'end_turn' &&
          endsWithUnansweredReasoning(initialSnapshot, currentSnapshot);
        if (noOutput || incomplete) {
          const notice = turnNotice(
            { runId: promptAttemptId, userMessageId, state: 'missing_reply' },
            noOutput ? options.noResponseMessage : options.incompleteResponseMessage
          );
          if (notice) return finishNotice(messages, notice.message);
        }
        if (
          promptResponse.stopReason === 'end_turn' &&
          hasNewCompletedReply(initialSnapshot, currentSnapshot)
        ) {
          try {
            options.onComplete?.(promptAttemptId);
          } catch (error) {
            console.error('Failed to update task completion indicator:', error);
          }
        }
      }
      if (options.continuation && promptResponse.stopReason === 'cancelled')
        void options.onFinish('Continuation was cancelled');
      else void options.onFinish();
    }
  } catch (error) {
    if (!isCurrentSessionLifecycle(sessionId, generation)) return;
    if (acpChatSessionActions.clearPromptCancellation(sessionId, promptAttemptId)) {
      return;
    }

    if (acpChatSessionActions.finishPromptAttemptIfCurrent(sessionId, promptAttemptId)) {
      const messages = acpChatSessionStore.getSnapshot(sessionId)?.messages ??
        options.getCurrentSnapshot()?.messages ?? [];
      const status = acpTurnStatus(error);
      const terminal = currentError(messages);
      if (!status && terminal) return finishNotice(messages, terminal);
      const submitError = formatAcpError(error);
      const notice = turnNotice(
        status ?? { runId: promptAttemptId, userMessageId, state: 'failed' },
        submitError,
        parseAcpCreditsExhaustedError(error)
      );
      if (notice && (!userMessage.id || notice.userMessageId === userMessage.id))
        return finishNotice(messages, notice.message);
      if (terminal) return finishNotice(messages, terminal);
      void options.onFinish(submitError);
    }
  } finally {
    promptAttempts.delete(promptAttemptId);
    const cwd = acpChatSessionStore.getSnapshot(sessionId)?.session?.working_dir;
    if (cwd) {
      void resumeEvidence(sessionId, cwd);
    }
    const activeAfter = acpChatSessionStore.getSnapshot(sessionId)?.activePromptAttemptId;
    if (!activeAfter || activeAfter === promptAttemptId) {
      if (cwd) {
        void window.electron?.projects?.autoSyncArchive?.(cwd).catch((error) =>
          toast.error(formatAcpError(error))
        );
      }
      window.dispatchEvent(
        new CustomEvent(AppEvents.SESSION_PROMPT_FINISHED, { detail: { sessionId } })
      );
    }
  }
}

export const PROMPT_CANCELLATION_TIMEOUT_MS = 5_000;

function stop(sessionId: string): void {
  void cancelJobContinuations(sessionId).catch(() =>
    toast.error('未能确认全部续办已撤销。任务可能已派发，请核对任务和会话记录。')
  );
  window.dispatchEvent(
    new CustomEvent(AppEvents.SESSION_PROMPT_FINISHED, { detail: { sessionId } })
  );
  const storedPromptAttemptId = acpChatSessionStore.getSnapshot(sessionId)?.activePromptAttemptId;
  const hasStoredAcpPrompt = storedPromptAttemptId !== null && storedPromptAttemptId !== undefined;

  if (hasStoredAcpPrompt) {
    promptAttempts.get(storedPromptAttemptId)?.abort();
    promptAttempts.delete(storedPromptAttemptId);
    acpChatSessionActions.startPromptCancellation(sessionId, storedPromptAttemptId);
    cancelAcpPermissionRequestsForSession(sessionId);
    cancelAcpElicitationRequestsForSession(sessionId);
    Promise.resolve(acpCancelPrompt(sessionId)).catch((error) => {
      console.warn('Failed to cancel ACP prompt:', error);
      acpChatSessionActions.clearPromptCancellation(sessionId, storedPromptAttemptId);
    });
    return;
  }

  acpChatSessionActions.setChatState(sessionId, ChatState.Idle);
}

async function updateMessage(
  sessionId: string,
  messageId: string,
  newContent: string,
  editType: 'fork' | 'edit',
  retainedImages: ImageData[],
  options: AcpSubmitMessageOptions
): Promise<void> {
  const generation = captureSessionLifecycle(sessionId);
  if (!isCurrentSessionLifecycle(sessionId, generation)) return;
  assertNoPendingPromptCancellation(sessionId);

  const currentSnapshot = options.getCurrentSnapshot();
  const storedSnapshot = acpChatSessionStore.getSnapshot(sessionId);
  let revision = storedSnapshot?.messagesRevision;
  const activePromptAttemptId = storedSnapshot?.activePromptAttemptId;
  const editSnapshot = revision == null ? currentSnapshot ?? storedSnapshot : storedSnapshot;
  const currentMessages = editSnapshot?.messages ?? [];
  const messageIndex = currentMessages.findIndex((m) => m.id === messageId);
  const message = messageIndex >= 0 ? currentMessages[messageIndex] : undefined;

  if (!message) {
    throw new Error(`Message with id ${messageId} not found in current messages`);
  }

  if (editType === 'fork') {
    await forkSessionWithEditedMessage(sessionId, message, newContent, retainedImages);
    return;
  }

  const deadline = Date.now() + PROMPT_CANCELLATION_TIMEOUT_MS;
  let timer: ReturnType<typeof setTimeout> | undefined;
  let unsubscribe: (() => void) | undefined;
  let superseded = false;
  let abortEdit!: (error: Error) => void;
  const interrupted = new Promise<never>((_, reject) => {
    abortEdit = reject;
    timer = setTimeout(() => reject(new Error('编辑超时。')), PROMPT_CANCELLATION_TIMEOUT_MS);
  });
  const watchTranscript = () => {
    unsubscribe = acpChatSessionStore.subscribe(sessionId, (latest) => {
      if (latest.messagesRevision !== revision || latest.activePromptAttemptId) {
        superseded = true;
        abortEdit(new Error('对话已更新，请重新编辑。'));
      }
    });
  };
  const unchanged = () => {
    const latest = acpChatSessionStore.getSnapshot(sessionId);
    return !superseded && isCurrentSessionLifecycle(sessionId, generation) &&
      latest?.messagesRevision === revision && !latest?.activePromptAttemptId &&
      !latest?.activeRunId && !latest?.pendingCancelPromptAttemptId;
  };
  let claimed = false;
  let committed = false;
  try {
    if (editSnapshot?.chatState !== ChatState.Idle) {
      if (activePromptAttemptId == null) throw new Error('请先停止当前回复。');
      const cancellation = acpChatSessionActions.startPromptCancellation(
        sessionId, activePromptAttemptId
      );
      if (!cancellation) throw new Error('对话已更新，请重新编辑。');
      revision = cancellation.messagesRevision;
      watchTranscript();
      try {
        await Promise.race([acpCancelPrompt(sessionId), interrupted]);
        if (!isCurrentSessionLifecycle(sessionId, generation)) return;
        const latest = acpChatSessionStore.getSnapshot(sessionId);
        if (latest?.messagesRevision !== revision ||
            (latest?.activePromptAttemptId && latest.activePromptAttemptId !== activePromptAttemptId)) {
          superseded = true;
          throw new Error('对话已更新，请重新编辑。');
        }
        cancelAcpPermissionRequestsForSession(sessionId);
        cancelAcpElicitationRequestsForSession(sessionId);
        await Promise.race([
          acpChatSessionActions.waitForPromptCancellation(sessionId, activePromptAttemptId),
          interrupted,
        ]);
      } catch (error) {
        if (!isCurrentSessionLifecycle(sessionId, generation)) return;
        if (superseded) throw error;
        if (Date.now() >= deadline) {
          acpChatSessionActions.clearPromptCancellation(sessionId, activePromptAttemptId);
        } else {
          acpChatSessionActions.restorePromptCancellation(sessionId, activePromptAttemptId);
          throw new Error('未能取消当前回复。');
        }
        throw error;
      }
    } else {
      watchTranscript();
    }
    if (!isCurrentSessionLifecycle(sessionId, generation)) return;
    if (!unchanged()) throw new Error('对话已更新，请重新编辑。');
    acpChatSessionActions.setChatState(sessionId, ChatState.Thinking);
    claimed = true;

    // Cancellation and host invalidation share one deadline. Never dispatch a
    // destructive RPC from an expired edit, even if the host responds later.
    await Promise.race([
      invalidateStudioIntent(sessionId, () => Date.now() < deadline && unchanged()),
      interrupted,
    ]);
    if (!isCurrentSessionLifecycle(sessionId, generation)) return;
    if (Date.now() >= deadline) throw new Error('编辑超时。');
    if (!unchanged()) throw new Error('对话已更新，请重新编辑。');
    clearTimeout(timer);
    unsubscribe?.();
    unsubscribe = undefined;
    await acpTruncateSessionConversation(sessionId, message.created, message.id ?? undefined);
    if (!isCurrentSessionLifecycle(sessionId, generation)) return;
    if (!unchanged()) throw new Error('对话已更新，请重新编辑。');
    markConversationRewound(sessionId);

    const updatedUserMessage = createUserMessage(newContent, retainedImages);
    acpChatSessionActions.setMessages(sessionId, [
      ...currentMessages.slice(0, messageIndex), updatedUserMessage,
    ]);
    committed = true;
    await submitMessage(sessionId, updatedUserMessage, options);
  } catch (error) {
    if (!isCurrentSessionLifecycle(sessionId, generation)) return;
    if (!committed && newContent) {
      // The inline editor has already unmounted. Preserve any newer typing, too.
      const directory = editSnapshot?.session?.working_dir;
      const key = directory
        ? chatDraftKey({ sessionId, directory }, 'text')
        : pendingChatDraftKey(sessionId, 'text');
      const current = readCurrentChatDraft(key, '', decodeDraftText);
      writeChatDraft(key, mergePendingDraftText(newContent, current), encodeDraftText, generation);
    }
    const latest = acpChatSessionStore.getSnapshot(sessionId);
    if (claimed && !latest?.activePromptAttemptId && !latest?.activeRunId) {
      acpChatSessionActions.setChatState(sessionId, ChatState.Idle);
    }
    throw error;
  } finally {
    unsubscribe?.();
    clearTimeout(timer);
  }
}

export const acpChatSessionController: AcpChatSessionController = {
  createSession,
  loadSession,
  restoreSession,
  submitMessage,
  stop,
  updateMessage,
};
