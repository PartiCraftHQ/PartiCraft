import { Fragment, memo, useEffect, useMemo, useRef, useState } from 'react';
import { isEqual } from 'lodash';
import { AlertTriangle } from 'lucide-react';
import { defineMessages, useIntl } from '../i18n';
import AssistantMessage from './AssistantMessage';
import {
  FinalImageSourcesContext,
  finalImageSources,
  splitMarkdownImages,
  uniqueGalleryImages,
  type GalleryImage,
} from './imagePresentation';
import ImageGallery from './ImageGallery';
import { extractTurnDeliverables, TurnDeliverables } from './TurnDeliverables';
import ToolCallWithResponse, {
  deliverableToolImages,
  toolActivityDescription,
} from './ToolCallWithResponse';
import { ToolActivityGroup } from './ToolActivityGroup';
import { PublicMessageError } from './PublicMessageError';
import { ChatState } from '../types/chatState';
import { deriveJobReceipts, JobReceiptContext } from '../jobs/jobReceipts';
import MarkdownContent from './MarkdownContent';
import { consolidateDiscreteLinks, discreteViewLinks } from './discreteViewLinks';
import {
  getToolRequests,
  getTurnError,
  getToolResponses,
  getElicitationContent,
  getToolConfirmationContent,
  getTextAndImageContent,
} from '../types/message';
import UserMessage from './UserMessage';
import {
  SystemNotificationInline,
  getInlineSystemNotification,
  contextCompactionPhase,
  isSmartRoutingNotification,
} from './context_management/SystemNotificationInline';
import {
  CreditsExhaustedNotification,
  getCreditsExhaustedNotification,
} from './context_management/CreditsExhaustedNotification';
import type {
  ImageData,
  Message,
  NotificationEvent,
  SystemNotificationContent,
} from '../types/message';
import LoadingIndicator from './LoadingIndicator';
import { deriveMessageRowContexts, type MessageRowContext } from './messageRowContext';
import { HistoricalToolResult } from './HistoricalToolResult';
import { createWorkTimingLookup, isTurnInput, readWorkTimings } from '../utils/workTiming';
import { AssistantTurn, hasPendingTurnDecision } from './AssistantTurn';
import { toolSymbol } from './ToolActivityMarker';
import { buildWorkTimeline, toolCallName } from './workTimeline';
import { ToolRecordSequence } from './ToolRecordSequence';
import { workToolOutcomes } from './toolActivityStatus';
import type { PromptActivity } from '../types/chatActivity';
import { routingNotice } from '../types/smartRouting';
import {
  ModelSwitchDivider,
  isSameModelIdentity,
  normalizeModelIdentity,
  type ModelSwitchIdentity,
} from './ModelSwitchDivider';

const i18n = defineMessages({
  loadingMessages: {
    id: 'progressiveMessageList.loadingMessages',
    defaultMessage: 'Loading messages... ({renderedCount}/{totalCount})',
  },
  searchHint: {
    id: 'progressiveMessageList.searchHint',
    defaultMessage: 'Press Cmd/Ctrl+F to load all messages immediately for search',
  },
  modelChanged: {
    id: 'progressiveMessageList.modelChanged',
    defaultMessage: 'Model changed: {previousModel} → {currentModel}',
  },
  parallel: { id: 'workActivity.parallel', defaultMessage: '{count} actions running' },
  working: { id: 'mpm.activity.working', defaultMessage: 'Working…' },
  waiting: { id: 'loadingAssistant.waiting', defaultMessage: 'Waiting for your input…' },
  compacting: { id: 'loadingAssistant.compacting', defaultMessage: 'Compacting the conversation…' },
  contextUpdated: { id: 'workActivity.contextUpdated', defaultMessage: 'Conversation context updated' },
  preparing: { id: 'workActivity.preparing', defaultMessage: 'Preparing a response…' },
  analyzing: { id: 'workActivity.analyzing', defaultMessage: 'Reviewing your request…' },
  reconnecting: { id: 'workActivity.reconnecting', defaultMessage: 'Reconnecting to the Agent…' },
  waitingModel: {
    id: 'workActivity.waitingModel',
    defaultMessage: 'Thinking…',
  },
  modelThinking: { id: 'workActivity.modelThinking', defaultMessage: 'Thinking…' },
  responding: { id: 'workActivity.responding', defaultMessage: 'Writing the response…' },
});

const emptyToolCallNotifications = new Map<string, NotificationEvent[]>();
const emptyAppend = () => {};

function getMessageModelIdentity(message: Message): ModelSwitchIdentity | null {
  if (message.role !== 'assistant' || !message.metadata.userVisible) return null;
  const inf = message.metadata.inference;
  if (!inf) return null;
  return normalizeModelIdentity(
    inf.provider,
    inf.resolvedModel || inf.requestedModel,
    inf.thinkingEffort
  );
}

function getSystemNotification(message: Message): SystemNotificationContent | undefined {
  return getTurnError(message) ?? getCreditsExhaustedNotification(message) ?? getInlineSystemNotification(message);
}

function renderSystemNotification(notification: SystemNotificationContent) {
  switch (notification.notificationType) {
    case 'turnError':
      return (
        <div role="alert" className="flex gap-2.5 rounded-xl border border-amber-600/40 bg-amber-500/5 px-3.5 py-2.5 text-sm dark:border-amber-400/35">
          <AlertTriangle aria-hidden="true" className="mt-0.5 size-4 shrink-0 text-amber-700 dark:text-amber-400" />
          <div className="min-w-0 space-y-1">
            <strong className="font-semibold text-amber-800 dark:text-amber-300">{notification.title}</strong>
            <p className="break-words text-text-primary">{notification.msg}</p>
          </div>
        </div>
      );
    case 'creditsExhausted':
      return <CreditsExhaustedNotification notification={notification} />;
    case 'inlineMessage':
      return <SystemNotificationInline notification={notification} />;
    default:
      return null;
  }
}

interface MessageRowProps {
  toolPresentation?: 'all' | 'details' | 'none';
  galleryImages?: readonly GalleryImage[];
  append: (value: string) => void;
  index: number;
  isStreaming: boolean;
  isTurnRunning: boolean;
  isWaitingForInput: boolean;
  isUser: boolean;
  message: Message;
  modelSwitch: { from: ModelSwitchIdentity; to: ModelSwitchIdentity } | null;
  onMessageUpdate?: (
    messageId: string,
    newContent: string,
    editType: 'fork' | 'edit',
    retainedImages: ImageData[]
  ) => void;
  rowContext: MessageRowContext;
  sessionId: string;
  submitElicitationResponse?: (
    elicitationId: string,
    userData: Record<string, unknown>
  ) => Promise<boolean>;
  toolNotifications: readonly (NotificationEvent[] | undefined)[];
}

function MessageRowComponent({
  toolPresentation,
  galleryImages,
  append,
  index,
  isStreaming,
  isTurnRunning,
  isWaitingForInput,
  isUser,
  message,
  modelSwitch,
  onMessageUpdate,
  rowContext,
  sessionId,
  submitElicitationResponse,
  toolNotifications,
}: MessageRowProps) {
  const notification = getSystemNotification(message);

  if (notification && message.content.every((content) => content.type === 'systemNotification')) {
    return (
      <div
        className={`relative ${index === 0 ? 'mt-0' : 'mt-4'} assistant`}
        data-testid="message-container"
        data-message-id={message.id}
      >
        {renderSystemNotification(notification)}
      </div>
    );
  }

  const hasOnlyToolResponses = message.content.every((content) => content.type === 'toolResponse');

  return (
    <Fragment>
      {modelSwitch && <ModelSwitchDivider from={modelSwitch.from} to={modelSwitch.to} />}
      <div
        className={`relative ${isUser && index > 0 ? 'mt-4' : 'mt-0'} ${isUser ? 'user' : 'assistant'} ${rowContext.isInToolCallChain ? 'in-chain' : ''}`}
        data-testid="message-container"
        data-message-id={message.id}
      >
        {isUser ? (
          !hasOnlyToolResponses && (
            <UserMessage message={message} onMessageUpdate={onMessageUpdate} />
          )
        ) : (
          <AssistantMessage
            toolPresentation={toolPresentation}
            galleryImages={galleryImages}
            sessionId={sessionId}
            message={message}
            hideTimestamp={rowContext.hideTimestamp}
            toolStates={rowContext.toolStates}
            toolNotifications={toolNotifications}
            toolConfirmationShownInline={rowContext.toolConfirmationShownInline}
            append={append}
            isStreaming={isStreaming}
            isTurnRunning={isTurnRunning}
            isWaitingForInput={isWaitingForInput}
            withinTurn
            submitElicitationResponse={submitElicitationResponse}
          />
        )}
      </div>
    </Fragment>
  );
}

const MessageRow = memo(MessageRowComponent, isEqual);

interface ProgressiveMessageListProps {
  messages: Message[];
  sessionId: string;
  pendingModel?: ModelSwitchIdentity | null;
  toolCallNotifications?: Map<string, NotificationEvent[]>;
  append?: (value: string) => void;
  isUserMessage: (message: Message) => boolean;
  batchSize?: number;
  batchDelay?: number;
  showLoadingThreshold?: number;
  renderMessage?: (message: Message, index: number) => React.ReactNode | null;
  isStreamingMessage?: boolean;
  chatState?: ChatState;
  progressMessage?: string;
  promptActivity?: PromptActivity;
  activePromptAttemptId?: string | null;
  onMessageUpdate?: (
    messageId: string,
    newContent: string,
    editType: 'fork' | 'edit',
    retainedImages: ImageData[]
  ) => void;
  onRegenerateTurn?: (userMessage: Message) => void | Promise<void>;
  onRenderingComplete?: () => void;
  submitElicitationResponse?: (
    elicitationId: string,
    userData: Record<string, unknown>
  ) => Promise<boolean>;
}

export default function ProgressiveMessageList({
  messages,
  sessionId,
  pendingModel = null,
  toolCallNotifications = emptyToolCallNotifications,
  append = emptyAppend,
  isUserMessage,
  batchSize = 5,
  batchDelay = 20,
  showLoadingThreshold = 50,
  renderMessage,
  isStreamingMessage = false,
  chatState,
  promptActivity,
  activePromptAttemptId,
  onMessageUpdate,
  onRegenerateTurn,
  onRenderingComplete,
  submitElicitationResponse,
}: ProgressiveMessageListProps) {
  const intl = useIntl();
  const turnAnchors = useRef({ sessionId, byMessage: new Map<string, string>() });
  const processDiagnostics = useRef({ sessionId, open: new Map<string, boolean>() });
  const [, refreshProcessDiagnostics] = useState(0);
  if (processDiagnostics.current.sessionId !== sessionId)
    processDiagnostics.current = { sessionId, open: new Map() };
  if (turnAnchors.current.sessionId !== sessionId)
    turnAnchors.current = { sessionId, byMessage: new Map() };
  const deliveredImageSources = useMemo(() => finalImageSources(messages), [messages]);
  const [renderedCount, setRenderedCount] = useState(() =>
    messages.length <= showLoadingThreshold ? messages.length : Math.min(batchSize, messages.length)
  );
  const completedMessageKeyRef = useRef<string | null>(null);
  const initialHistoryCompleteRef = useRef(false);
  const isLoading = !initialHistoryCompleteRef.current && renderedCount < messages.length;

  useEffect(() => {
    if (messages.length > 0 && !isLoading) initialHistoryCompleteRef.current = true;
  }, [isLoading, messages.length]);

  useEffect(() => {
    if (messages.length <= showLoadingThreshold) {
      setRenderedCount(messages.length);
      return;
    }

    if (!isLoading) return;

    const timeout = window.setTimeout(() => {
      setRenderedCount((current) => Math.min(current + batchSize, messages.length));
    }, batchDelay);

    return () => window.clearTimeout(timeout);
  }, [batchDelay, batchSize, isLoading, messages.length, renderedCount, showLoadingThreshold]);

  useEffect(() => {
    if (isLoading) return;

    const completedMessageKey = `${sessionId}:${messages.length}`;
    if (completedMessageKeyRef.current === completedMessageKey) return;

    const timeout = window.setTimeout(() => {
      completedMessageKeyRef.current = completedMessageKey;
      onRenderingComplete?.();
    }, 50);

    return () => window.clearTimeout(timeout);
  }, [isLoading, messages.length, onRenderingComplete, sessionId]);

  useEffect(() => {
    if (!isLoading) return;

    const handleKeyDown = (event: KeyboardEvent) => {
      const isMac = window.electron.platform === 'darwin';
      const isSearchShortcut = (isMac ? event.metaKey : event.ctrlKey) && event.key === 'f';

      if (isSearchShortcut) {
        setRenderedCount(messages.length);
      }
    };

    window.addEventListener('keydown', handleKeyDown);
    return () => window.removeEventListener('keydown', handleKeyDown);
  }, [isLoading, messages.length]);

  const rowContexts = useMemo(() => deriveMessageRowContexts(messages), [messages]);
  const loadedRequests = useMemo(
    () =>
      new Map(
        messages.flatMap((message) =>
          getToolRequests(message).map((request) => [request.id, request] as const)
        )
      ),
    [messages]
  );
  const boundaryResults = useRef(new Set<string>());
  for (const message of messages)
    for (const response of getToolResponses(message)) {
      if (!loadedRequests.has(response.id)) boundaryResults.current.add(response.id);
    }
  const jobReceipts = useMemo(() => deriveJobReceipts(messages), [messages]);
  // Batching is only for the initial history. Showing its large loading block
  // for every live append in a long chat made the bottom repeatedly grow/shrink.
  const messagesToRender = initialHistoryCompleteRef.current
    ? messages
    : messages.slice(0, renderedCount);
  let routedModel: string | null = null;
  const routedModels = messagesToRender.map((message) => {
    if (isTurnInput(message)) routedModel = null;
    const routing = routingNotice(getInlineSystemNotification(message)?.data);
    if (routing?.policy === 'smart') routedModel = routing.modelId;
    return routedModel;
  });
  const renderRow = (
    message: Message,
    index: number,
    toolPresentation: 'all' | 'details' | 'none' = 'all',
    galleryImages?: readonly GalleryImage[],
    waitingForInput = false
  ) => {
    if (!message.metadata.userVisible) return null;
    if (renderMessage) return renderMessage(message, index);
    const orphanResults = getToolResponses(message).filter((response) =>
      boundaryResults.current.has(response.id)
    );
    if (orphanResults.length && message.content.every((content) => content.type === 'toolResponse'))
      return (
        <div key={message.id} data-message-id={message.id} data-testid="message-container">
          {orphanResults.map((response) => (
            <HistoricalToolResult
              key={response.id}
              response={response}
              request={loadedRequests.get(response.id)}
              sessionId={sessionId}
            />
          ))}
        </div>
      );

    const isUser = isUserMessage(message);
    const messageIdentifier = message.id ?? `msg-${index}-${message.created}`;
    const messageKey = getSystemNotification(message)
      ? `notification-${messageIdentifier}`
      : messageIdentifier;
    const rowContext = rowContexts[index];
    const currentModelIdentity = getMessageModelIdentity(message);
    const previousInTurnModel = (() => {
      if (!currentModelIdentity) return null;
      for (let cursor = index - 1; cursor >= 0; cursor--) {
        const earlier = messagesToRender[cursor];
        if (!earlier.metadata.userVisible) continue;
        if (isTurnInput(earlier)) return null;
        const earlierModel = getMessageModelIdentity(earlier);
        if (earlierModel) return earlierModel;
      }
      return null;
    })();
    const modelSwitch =
      currentModelIdentity &&
      previousInTurnModel &&
      currentModelIdentity.model !== routedModels[index] &&
      !isSameModelIdentity(previousInTurnModel, currentModelIdentity)
        ? { from: previousInTurnModel, to: currentModelIdentity }
        : null;
    const toolNotifications = rowContext.toolStates.map((toolState) =>
      toolCallNotifications.get(toolState.requestId)
    );

    return (
      <JobReceiptContext.Provider key={messageKey} value={jobReceipts[index]}>
        <MessageRow
          toolPresentation={toolPresentation}
          galleryImages={galleryImages}
          key={messageKey}
          append={append}
          index={index}
          isStreaming={
            isStreamingMessage &&
            !isUser &&
            index === messagesToRender.length - 1 &&
            message.role === 'assistant'
          }
          isTurnRunning={isStreamingMessage && index > lastUserIndex}
          isWaitingForInput={
            waitingForInput ||
            (chatState === ChatState.WaitingForUserInput && index > lastUserIndex)
          }
          isUser={isUser}
          message={message}
          modelSwitch={modelSwitch}
          onMessageUpdate={onMessageUpdate}
          rowContext={rowContext}
          sessionId={sessionId}
          submitElicitationResponse={submitElicitationResponse}
          toolNotifications={toolNotifications}
        />
      </JobReceiptContext.Provider>
    );
  };
  // One chronological public timeline per real turn, during streaming too.
  const startsTurn = isTurnInput;
  // Recovery is established by the run lifecycle, typed compaction notices or
  // a later final answer, never by matching provider diagnostic wording.
  const processErrors = new Set<number>();
  let liveTurn = isStreamingMessage;
  let laterRecovery = false;
  let laterFinal = false;
  for (let index = messagesToRender.length - 1; index >= 0; index--) {
    const message = messagesToRender[index];
    if (!message.metadata.userVisible) continue;
    if (startsTurn(message)) {
      liveTurn = laterRecovery = laterFinal = false;
      continue;
    }
    if (contextCompactionPhase(getInlineSystemNotification(message)) !== undefined)
      laterRecovery = true;
    if (message.metadata.messageChannel === 'final' && !message.metadata.messageError)
      laterFinal = true;
    if (
      message.role === 'assistant' &&
      message.metadata.messageError &&
      (liveTurn || laterRecovery || laterFinal)
    )
      processErrors.add(index);
  }
  const renderProcessDiagnostic = (index: number) => {
    const message = messagesToRender[index];
    const key = message.id ?? `diagnostic-${index}-${message.created}`;
    return (
      <div data-message-id={message.id} data-message-channel="commentary">
        <PublicMessageError
          process
          diagnostic={getTextAndImageContent(message).textContent}
          expanded={processDiagnostics.current.open.get(key) ?? false}
          onExpandedChange={(open) => {
            processDiagnostics.current.open.set(key, open);
            refreshProcessDiagnostics((v) => v + 1);
          }}
        />
      </div>
    );
  };
  let lastUserIndex = -1;
  messages.forEach((message, index) => {
    if (startsTurn(message)) lastUserIndex = index;
  });
  type Group = {
    activity: boolean;
    indices: number[];
    key: string;
    turnKey: string;
    toolsOutside?: boolean;
    progressIndices?: number[];
    noticeIndices?: number[];
  };
  const groups: Group[] = [];
  const turnMessages = new Map<string, Message[]>();
  let turnKey = 'initial';
  let currentActivity: Group | undefined;
  const ensureActivity = () => {
    if (!currentActivity) {
      currentActivity = { activity: true, indices: [], key: `activity-${turnKey}`, turnKey };
      groups.push(currentActivity);
    }
    return currentActivity;
  };
  messagesToRender.forEach((message, index) => {
    if (!message.metadata.userVisible) return;
    if (startsTurn(message)) {
      turnKey = message.id ?? `user-${index}`;
      currentActivity = undefined;
    }
    turnMessages.set(turnKey, [...(turnMessages.get(turnKey) ?? []), message]);
    const requests = getToolRequests(message);
    const onlyResponses =
      message.content.length > 0 &&
      message.content.every((content) => content.type === 'toolResponse');
    if (
      !renderMessage &&
      onlyResponses &&
      getToolResponses(message).every((response) => !boundaryResults.current.has(response.id))
    )
      return;
    const pending = rowContexts[index].toolStates.some((state) => state.isPending);
    const visible = getTextAndImageContent(message);
    const inlineNotice = getInlineSystemNotification(message);
    const compactionNotice = contextCompactionPhase(inlineNotice) !== undefined;
    if (!renderMessage && compactionNotice) (ensureActivity().noticeIndices ??= []).push(index);
    const onlyProcessNotice =
      (compactionNotice || isSmartRoutingNotification(inlineNotice)) &&
      message.content.every((content) => content.type === 'systemNotification');
    const hasPublicContent =
      message.role === 'user' ||
      visible.textContent.trim().length > 0 ||
      visible.imagePaths.length > 0 ||
      Boolean(
        getSystemNotification(message) ||
        getElicitationContent(message) ||
        getToolConfirmationContent(message) ||
        message.metadata.outputTokenLimitReached
      );
    if (renderMessage || (!onlyProcessNotice && hasPublicContent) || pending)
      groups.push({
        activity: false,
        indices: [index],
        key: message.id ?? `message-${index}`,
        turnKey,
        toolsOutside: pending,
      });
    if (!renderMessage && requests.length > 0 && !pending) ensureActivity().indices.push(index);
    if (!renderMessage && message.role === 'assistant') {
      if (
        (message.metadata.messageChannel === 'commentary' ||
          processErrors.has(index) ||
          (isStreamingMessage && index > lastUserIndex && !message.metadata.messageChannel)) &&
        (!message.metadata.messageError || processErrors.has(index)) &&
        !pending &&
        (visible.textContent.trim().length > 0 || visible.imagePaths.length > 0) &&
        !getElicitationContent(message) &&
        !getToolConfirmationContent(message)
      ) {
        (ensureActivity().progressIndices ??= []).push(index);
      }
    }
  });
  if (!renderMessage && isStreamingMessage && !isLoading) ensureActivity();
  // A page can start mid-turn. Loading its real user input must not remount
  // the existing form, open diagnostic, MCP app or work record.
  const visualTurnKeys = new Map<string, string>();
  for (const [key, items] of turnMessages) {
    const existing = items
      .map((message) => (message.id ? turnAnchors.current.byMessage.get(message.id) : undefined))
      .find((anchor) => anchor !== undefined);
    // Each partial history page can start in a different turn. A shared
    // "initial" key would make React reuse an unrelated reply after prepending.
    const anchor =
      existing ??
      `turn-${key === 'initial' ? (items.find((message) => message.id)?.id ?? key) : key}`;
    visualTurnKeys.set(key, anchor);
    for (const message of items)
      if (message.id) turnAnchors.current.byMessage.set(message.id, anchor);
  }
  for (const group of groups)
    if (group.activity)
      group.key = `activity-${visualTurnKeys.get(group.turnKey) ?? group.turnKey}`;
  // Deliverable images belong to the completed reply, after its text. Keep
  // diagnostic images in the expandable process and avoid moving live rows.
  const deliveryTargets = new Map<number, number[]>();
  for (let i = 0; i < groups.length; i++) {
    if (!groups[i].activity) continue;
    for (let j = i + 1; j < groups.length; j++) {
      const index = groups[j].indices[0];
      if (index === undefined || startsTurn(messagesToRender[index])) break;
      if (!groups[j].activity && messagesToRender[index].role === 'assistant') {
        const reply = messagesToRender[index];
        if (
          !getElicitationContent(reply) &&
          !getToolConfirmationContent(reply) &&
          reply.metadata.messageChannel !== 'commentary'
        ) {
          // Last public reply in this turn owns its deliverable images.
          for (const [target, sources] of deliveryTargets)
            if (sources === groups[i].indices) deliveryTargets.delete(target);
          deliveryTargets.set(index, groups[i].indices);
        }
      }
    }
  }
  // Newest results first: a later capture of the same view supersedes earlier ones.
  const deliveryImages = (indices: number[]) =>
    uniqueGalleryImages(
      indices
        .flatMap((index) =>
          rowContexts[index].toolStates
            .filter((state) => !boundaryResults.current.has(state.requestId))
            .flatMap((state) => deliverableToolImages(state.response, deliveredImageSources))
        )
        .reverse()
    );
  const movedDeliveries = new Set([...deliveryTargets.values()].flat());
  const normallyCompletedTurns = new Set(
    [...turnMessages]
      .filter(([, items]) => {
        const final = items
          .map((m) => m.metadata.messageChannel === 'final' && !m.metadata.messageError)
          .lastIndexOf(true);
        return (
          final >= 0 &&
          !items
            .slice(final + 1)
            .some((m) => m.metadata.messageError || getToolRequests(m).length > 0) &&
          !hasPendingTurnDecision(items)
        );
      })
      .map(([key]) => key)
  );
  const timingState = useMemo(
    () => ({
      lookup: createWorkTimingLookup(readWorkTimings(sessionId)),
      activeTurn: isStreamingMessage ? turnKey : undefined,
    }),
    [sessionId, turnKey, isStreamingMessage]
  );
  // A resumed turn must not recover an old endpoint through an assistant alias.
  // Refresh the saved endpoints when the real streaming boundary becomes idle.
  const timingForTurn = (key: string): { startedAt: number; completedAt?: number } | undefined => {
    const timing = timingState.lookup(turnMessages.get(key) ?? []);
    return key === timingState.activeTurn && timing ? { startedAt: timing.startedAt } : timing;
  };
  const messageRows = groups.map((group, groupIndex) => {
    if (!group.activity) {
      const index = group.indices[0];
      const message = messagesToRender[index];
      const activeTurn = isStreamingMessage && group.turnKey === turnKey;
      const needsInput =
        group.toolsOutside ||
        hasPendingTurnDecision(turnMessages.get(group.turnKey) ?? []) ||
        getElicitationContent(message) ||
        getToolConfirmationContent(message) ||
        (activeTurn && chatState === ChatState.WaitingForUserInput);
      if (
        !renderMessage &&
        (isStreamingMessage || normallyCompletedTurns.has(group.turnKey) || processErrors.has(index)) &&
        !needsInput &&
        groups.some(
          (candidate) =>
            candidate.turnKey === group.turnKey && candidate.progressIndices?.includes(index)
        )
      )
        return null;
      const deliveries = deliveryTargets.get(index);
      const finalReply = !renderMessage && message.role === 'assistant' && !activeTurn &&
        !needsInput && !message.metadata.messageError && message.metadata.messageChannel !== 'commentary';
      const receipts = finalReply && deliveries ? deliveries.flatMap((source) =>
        rowContexts[source].toolStates.flatMap((state) => discreteViewLinks(state.response))) : [];
      let links: string[] = [];
      const displayMessage = finalReply ? {
        ...message,
        content: message.content.map((part) => {
          if (part.type !== 'text') return part;
          const consolidated = consolidateDiscreteLinks(part.text, [...links, ...receipts]);
          links = consolidated.links;
          return { ...part, text: consolidated.reply };
        }),
      } : message;
      const galleryImages = deliveries ? deliveryImages(deliveries) : undefined;
      const isLastPublicTurnReply =
        finalReply &&
        (deliveries !== undefined ||
          !groups.slice(groupIndex + 1).some((later) => {
            if (later.turnKey !== group.turnKey || later.activity) return false;
            const candidate = messagesToRender[later.indices[0]];
            return (
              candidate?.role === 'assistant' &&
              !getElicitationContent(candidate) &&
              !getToolConfirmationContent(candidate) &&
              candidate.metadata.messageChannel !== 'commentary'
            );
          }));
      const turnResponses =
        isLastPublicTurnReply && deliveries
          ? deliveries.flatMap((source) =>
              rowContexts[source].toolStates
                .filter((state) => !boundaryResults.current.has(state.requestId))
                .map((state) => state.response)
            )
          : [];
      const replyMarkdownImages = isLastPublicTurnReply
        ? displayMessage.content.flatMap((part) =>
            part.type === 'text' ? splitMarkdownImages(part.text).images : []
          )
        : [];
      const turnDeliverables = isLastPublicTurnReply
        ? extractTurnDeliverables(turnResponses, [
            ...(galleryImages ?? []),
            ...replyMarkdownImages,
          ])
        : [];
      return (
        <div key={group.key} data-testid={deliveries ? 'assistant-reply-with-images' : undefined}>
          {!renderMessage && processErrors.has(index)
            ? renderProcessDiagnostic(index)
            : renderRow(
                displayMessage,
                index,
                group.toolsOutside ? 'all' : 'none',
                galleryImages,
                Boolean(needsInput)
              )}
          {links.length > 0 && (
            <div className="pc-discrete-links px-4 pb-2 text-sm">
              <MarkdownContent content={links.join(' ')} />
            </div>
          )}
          {turnDeliverables.length > 0 && (
            <TurnDeliverables items={turnDeliverables} sessionId={sessionId} />
          )}
        </div>
      );
    }
    const states = group.indices.flatMap((index) => rowContexts[index].toolStates);
    const running = isStreamingMessage && group.turnKey === turnKey;
    // A replayed request can carry a newer status under the same call ID.
    const requests = new Map(
      group.indices.flatMap((index) =>
        getToolRequests(messagesToRender[index]).map((request, toolIndex) => [
          request.id, { request, response: rowContexts[index].toolStates[toolIndex].response },
        ] as const)
      )
    );
    const pendingRequests = [...requests.values()]
      .filter(({ request, response }) => !response && request.toolCall.status === 'success')
      .map(({ request }) => request);
    const pendingRequest =
      pendingRequests.find((request) => request.metadata?.status === 'in_progress') ??
      pendingRequests[0];
    const activity =
      running &&
      promptActivity?.sessionId === sessionId &&
      promptActivity.promptAttemptId === activePromptAttemptId
        ? promptActivity
        : undefined;
    const lastNotice = group.noticeIndices?.at(-1);
    const compaction =
      activity?.phase === 'compacting'
        ? 'started'
        : activity?.phase === 'context-updated'
          ? 'completed'
          : !activity && lastNotice !== undefined
            ? contextCompactionPhase(getInlineSystemNotification(messagesToRender[lastNotice]))
            : undefined;
    const isCompacting = compaction === 'started' || (!activity && chatState === ChatState.Compacting);
    const status =
      chatState === ChatState.RestartingAgent
        ? intl.formatMessage(i18n.reconnecting)
        : pendingRequest?.toolCall.status === 'success'
          ? toolActivityDescription(pendingRequest.toolCall.value, intl)
          : isCompacting
            ? intl.formatMessage(i18n.compacting)
            : compaction === 'completed'
              ? intl.formatMessage(i18n.contextUpdated)
            : intl.formatMessage(
                activity
                  ? activity.phase === 'thinking'
                    ? i18n.modelThinking
                    : activity.phase === 'responding'
                      ? i18n.responding
                      : i18n.waitingModel
                  : chatState === ChatState.Thinking
                    ? i18n.analyzing
                    : i18n.preparing
              );
    const turn = turnMessages.get(group.turnKey)?.find(isTurnInput);
    const timing = timingForTurn(group.turnKey);
    const waiting =
      hasPendingTurnDecision(turnMessages.get(group.turnKey) ?? []) ||
      (running &&
        (chatState === ChatState.WaitingForUserInput ||
          messagesToRender.some(
            (_, index) =>
              index > lastUserIndex &&
              rowContexts[index].toolStates.some((state) => state.isPending)
          )));
    const timeline = buildWorkTimeline(
      messagesToRender,
      group.indices,
      waiting ? [] : (group.progressIndices ?? []).filter(
        (index) => isStreamingMessage || normallyCompletedTurns.has(group.turnKey) || processErrors.has(index)
      ),
      running
        ? []
        : (group.noticeIndices ?? []).filter(
            (index) => contextCompactionPhase(getInlineSystemNotification(messagesToRender[index])) === 'completed'
          )
    ).map((entry) => {
      if (entry.kind !== 'tools') return entry;
      const records = entry.calls.map(({ index, toolIndex }) => {
        const request = getToolRequests(messagesToRender[index])[toolIndex];
        return {
          presentation: 'record' as const,
          currentAction: running && !waiting && pendingRequests.length === 1 &&
            chatState !== ChatState.RestartingAgent && request.id === pendingRequest?.id,
          sessionId,
          requestCreatedAt: messagesToRender[index].created * 1000,
          toolRequest: request,
          toolResponse: rowContexts[index].toolStates[toolIndex].response,
          notifications: toolCallNotifications.get(request.id),
          isStreamingMessage: running,
          isCancelledMessage: false,
          isPendingApproval: false,
          append,
        };
      });
      return { ...entry, records, outcomes: workToolOutcomes(records) };
    });
    const outcomes = timeline.flatMap((entry) => entry.kind === 'tools' ? entry.outcomes : []);
    const currentName = pendingRequest?.toolCall.status === 'success'
      ? toolCallName(pendingRequest.toolCall.value) : undefined;
    const currentArgs =
      pendingRequest?.toolCall.status === 'success' &&
      typeof pendingRequest.toolCall.value === 'object' &&
      pendingRequest.toolCall.value !== null &&
      'arguments' in pendingRequest.toolCall.value
        ? (pendingRequest.toolCall.value as { arguments?: unknown }).arguments
        : undefined;
    const parallel = pendingRequests.length > 1 && chatState !== ChatState.RestartingAgent;
    const hasFinalAnswer = turnMessages.get(group.turnKey)?.some(
      (message) => message.metadata.messageChannel === 'final' && message.metadata.userVisible
    );
    if (
      !waiting && !timeline.length && !states.length &&
      (!running || (hasFinalAnswer && !isCompacting && !activity?.thinkingSummary))
    ) return null;
    return (
      <ToolActivityGroup
        key={JSON.stringify([sessionId, group.key])}
        messageIds={[...(group.progressIndices ?? []), ...group.indices]
          .map((index) => messagesToRender[index].id)
          .filter((id): id is string => !!id)}
        symbol={
          chatState === ChatState.RestartingAgent ? 'retry'
            : parallel ? 'compare'
              : currentName ? toolSymbol(currentName, currentArgs)
                : (chatState === ChatState.Thinking ||
                    activity?.phase === 'thinking' ||
                    activity?.phase === 'waiting')
                  ? 'think'
                  : 'work'
        }
        fullWidth
        completedNormally={normallyCompletedTurns.has(group.turnKey)}
        running={running}
        activeToolRunning={Boolean(pendingRequest)}
        status={parallel ? intl.formatMessage(i18n.parallel, { count: pendingRequests.length }) : status}
        modelActivity={
          !pendingRequest &&
          chatState !== ChatState.RestartingAgent &&
          (activity?.phase === 'waiting' || activity?.phase === 'thinking' || activity?.phase === 'responding')
            ? activity
            : undefined
        }
        failureCounts={timeline.map((entry) =>
          entry.kind === 'tools' ? entry.outcomes.filter(({ status }) => status === 'error').length : 0
        )}
        incompleteCount={outcomes.filter(({ status }) => status === 'pending').length}
        waiting={waiting}
        startedAt={timing?.startedAt ?? (turn ? turn.created * 1000 : undefined)}
        completedAt={timing?.completedAt}
        interactive={[...requests.values()].map(({ request, response }) =>
          boundaryResults.current.has(request.id) ? null : (
            <ToolCallWithResponse
              key={request.id}
              presentation="interactive"
              sessionId={sessionId}
              toolRequest={request}
              toolResponse={response}
              isCancelledMessage={false}
              isPendingApproval={false}
              append={append}
            />
          )
        )}
        attachments={
          <ImageGallery
            images={deliveryImages(group.indices.filter((index) => !movedDeliveries.has(index)))}
            sessionId={sessionId}
          />
        }
      >
        {timeline.map((entry) => entry.kind === 'tools' ? (
          <ToolRecordSequence
            key={entry.key}
            calls={entry.records}
            outcomes={entry.outcomes}
            messageIds={entry.calls.map(({ index }) => messagesToRender[index].id)}
          />
        ) : (
          <div key={entry.key} data-work-kind={entry.kind}>
            {entry.kind === 'notice' && (
              <SystemNotificationInline
                notification={getInlineSystemNotification(messagesToRender[entry.index])!}
              />
            )}
            {entry.kind === 'progress' &&
              (processErrors.has(entry.index)
                ? renderProcessDiagnostic(entry.index)
                : renderRow(
                    messagesToRender[entry.index],
                    entry.index,
                    'none',
                    deliveryTargets.has(entry.index)
                      ? deliveryImages(deliveryTargets.get(entry.index)!)
                      : undefined
                  ))}
          </div>
        ))}
      </ToolActivityGroup>
    );
  });

  const normalizedPendingModel = pendingModel
    ? normalizeModelIdentity(
        pendingModel.provider,
        pendingModel.model,
        pendingModel.thinkingEffort
      )
    : null;
  const turnModelBounds = new Map<
    string,
    { start: ModelSwitchIdentity | null; end: ModelSwitchIdentity | null }
  >();
  for (const [key, items] of turnMessages) {
    let start: ModelSwitchIdentity | null = null;
    let end: ModelSwitchIdentity | null = null;
    for (const item of items) {
      const modelId = getMessageModelIdentity(item);
      if (!modelId) continue;
      if (!start) start = modelId;
      end = modelId;
    }
    turnModelBounds.set(key, { start, end });
  }

  const turnRows: React.ReactNode[] = [];
  let bucket: { key: string; nodes: React.ReactNode[] } | undefined;
  let lastTurnModel: ModelSwitchIdentity | null = null;
  const shownSwitchForTurn = new Set<string>();

  const maybeInsertTurnSwitch = (nextTurnKey: string) => {
    if (shownSwitchForTurn.has(nextTurnKey)) return;
    const bounds = turnModelBounds.get(nextTurnKey);
    const nextStart =
      bounds?.start ??
      (isStreamingMessage && nextTurnKey === turnKey ? normalizedPendingModel : null);
    if (lastTurnModel && nextStart && !isSameModelIdentity(lastTurnModel, nextStart)) {
      shownSwitchForTurn.add(nextTurnKey);
      turnRows.push(
        <ModelSwitchDivider
          key={`model-switch-${visualTurnKeys.get(nextTurnKey) ?? nextTurnKey}`}
          from={lastTurnModel}
          to={nextStart}
        />
      );
    }
  };

  const flushTurn = () => {
    if (!bucket) return;
    maybeInsertTurnSwitch(bucket.key);
    const items = turnMessages.get(bucket.key) ?? [];
    const running = isStreamingMessage && bucket.key === turnKey;
    const waiting =
      (running && chatState === ChatState.WaitingForUserInput) || hasPendingTurnDecision(items);
    const timing = timingForTurn(bucket.key);
    const turnUserMessage = items.find(isTurnInput);
    const handleRegenerate =
      onRegenerateTurn && turnUserMessage
        ? () => onRegenerateTurn(turnUserMessage)
        : undefined;
    turnRows.push(
      <AssistantTurn
        key={visualTurnKeys.get(bucket.key) ?? `turn-${bucket.key}`}
        sessionId={sessionId}
        messages={items}
        running={running}
        waiting={waiting}
        startedAt={timing?.startedAt}
        completedAt={timing?.completedAt}
        onRegenerate={handleRegenerate}
      >
        {bucket.nodes}
      </AssistantTurn>
    );
    const endModel = turnModelBounds.get(bucket.key)?.end ?? null;
    if (endModel) lastTurnModel = endModel;
    bucket = undefined;
  };
  groups.forEach((group, index) => {
    if (!group.activity && startsTurn(messagesToRender[group.indices[0]])) {
      flushTurn();
      maybeInsertTurnSwitch(group.turnKey);
      turnRows.push(messageRows[index]);
      return;
    }
    if (bucket && bucket.key !== group.turnKey) flushTurn();
    bucket ??= { key: group.turnKey, nodes: [] };
    bucket.nodes.push(messageRows[index]);
  });
  flushTurn();

  if (
    !isStreamingMessage &&
    !isLoading &&
    lastTurnModel &&
    normalizedPendingModel &&
    !isSameModelIdentity(lastTurnModel, normalizedPendingModel)
  ) {
    turnRows.push(
      <ModelSwitchDivider
        key="model-switch-pending"
        from={lastTurnModel}
        to={normalizedPendingModel}
        pending
      />
    );
  }

  return (
    <FinalImageSourcesContext.Provider value={deliveredImageSources}>
      {turnRows}

      {isLoading && (
        <div className="flex flex-col items-center justify-center py-8">
          <LoadingIndicator
            message={intl.formatMessage(i18n.loadingMessages, {
              renderedCount,
              totalCount: messages.length,
            })}
          />
          <div className="text-xs text-text-secondary mt-2">
            {intl.formatMessage(i18n.searchHint)}
          </div>
        </div>
      )}
    </FinalImageSourcesContext.Provider>
  );
}
