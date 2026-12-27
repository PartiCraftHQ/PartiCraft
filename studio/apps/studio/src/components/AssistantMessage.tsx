import { assistantDisplayText } from '../utils/assistantPresentation';
import { memo, useMemo, useRef } from 'react';
import { AlertTriangle } from 'lucide-react';
import ImageGallery from './ImageGallery';
import { splitMarkdownImages, uniqueGalleryImages, type GalleryImage } from './imagePresentation';
import { formatMessageTimestamp } from '../utils/timeUtils';
import MarkdownContent from './MarkdownContent';
import ToolCallWithResponse from './ToolCallWithResponse';
import {
  getTextAndImageContent,
  getToolRequests,
  getToolConfirmationContent,
  getElicitationContent,
  type Message,
  type NotificationEvent,
} from '../types/message';
import ToolCallConfirmation from './ToolCallConfirmation';
import ElicitationRequest from './ElicitationRequest';
import { AssistantMessageActions } from './AssistantMessageActions';
import { PublicMessageError } from './PublicMessageError';
import MessageUsageStats from './MessageUsageStats';
import { getTextDirection } from '../utils/textDirection';
import { cn } from '../utils';
import { defineMessages, useIntl } from '../i18n';
import type { ToolRenderState } from './messageRowContext';
import {
  STREAMING_RENDER_COOLDOWN_MS,
  useThrottledStreamingText,
} from '../hooks/useThrottledStreamingText';
import { useUiPreferences } from '../utils/uiPreferences';

const MAX_STREAMING_MARKDOWN_LENGTH = 16_000;
const LARGE_STREAMING_RENDER_COOLDOWN_MS = 250;

const i18n = defineMessages({
  outputTokenLimitFallback: {
    id: 'assistantMessage.outputTokenLimitFallback',
    defaultMessage: "Response reached the model's output-token limit before returning content.",
  },
  outputTokenLimitNotice: {
    id: 'assistantMessage.outputTokenLimitNotice',
    defaultMessage: "Response reached the model's output-token limit and may be incomplete.",
  },
});

interface PartiCraftMessageProps {
  toolPresentation?: 'all' | 'details' | 'none';
  /** Deliverable tool images that belong to this reply. */
  galleryImages?: readonly GalleryImage[];
  sessionId: string;
  message: Message;
  hideTimestamp: boolean;
  toolStates: readonly ToolRenderState[];
  toolNotifications: readonly (NotificationEvent[] | undefined)[];
  toolConfirmationShownInline: boolean;
  append: (value: string) => void;
  isStreaming: boolean;
  isTurnRunning?: boolean;
  isWaitingForInput?: boolean;
  withinTurn?: boolean;
  submitElicitationResponse?: (
    elicitationId: string,
    userData: Record<string, unknown>
  ) => Promise<boolean>;
}

function AssistantMessage({
  toolPresentation = 'all',
  galleryImages,
  sessionId,
  message,
  hideTimestamp,
  toolStates,
  toolNotifications,
  toolConfirmationShownInline,
  append,
  isStreaming,
  isTurnRunning = false,
  withinTurn = false,
  submitElicitationResponse,
}: PartiCraftMessageProps) {
  const intl = useIntl();
  const { showTurnMetadata } = useUiPreferences();
  const contentRef = useRef<HTMLDivElement | null>(null);

  const outputTokenLimitReached = message.metadata.outputTokenLimitReached === true;
  const isOutputTokenLimitFallback =
    outputTokenLimitReached && message.metadata.fallbackContent === true;
  const { textContent, imagePaths: allImagePaths } = getTextAndImageContent(message);
  const toolRequests = getToolRequests(message);
  const displayText = isOutputTokenLimitFallback
    ? ''
    : assistantDisplayText(textContent, toolRequests.length > 0, isStreaming, intl.locale);
  const imagePaths = isOutputTokenLimitFallback ? [] : allImagePaths;

  const timestamp = useMemo(() => formatMessageTimestamp(message.created), [message.created]);
  const shouldThrottleStreamingText =
    isStreaming && displayText.length > 0 && toolRequests.length === 0 && imagePaths.length === 0;
  const streamingRenderCooldownMs =
    displayText.length > MAX_STREAMING_MARKDOWN_LENGTH
      ? LARGE_STREAMING_RENDER_COOLDOWN_MS
      : STREAMING_RENDER_COOLDOWN_MS;
  const markdownText = useThrottledStreamingText(
    displayText,
    shouldThrottleStreamingText,
    streamingRenderCooldownMs
  );
  // Images the reply text names come first, then attached and tool images.
  const { text: replyText, images: markdownImages } = useMemo(
    () => splitMarkdownImages(markdownText),
    [markdownText]
  );
  const replyImages = useMemo(
    () =>
      uniqueGalleryImages([
        ...markdownImages,
        ...(isOutputTokenLimitFallback ? [] : allImagePaths).map((src, index) => ({
          key: `attached:${index}:${src}`,
          src,
        })),
        ...(galleryImages ?? []),
      ]),
    [markdownImages, isOutputTokenLimitFallback, allImagePaths, galleryImages]
  );
  const toolConfirmationContent = getToolConfirmationContent(message);
  const messageDir = useMemo(() => getTextDirection(displayText) ?? undefined, [displayText]);
  const elicitationContent = getElicitationContent(message);
  const showReplyFooter =
    !withinTurn &&
    !isStreaming &&
    message.metadata.messageChannel !== 'commentary' &&
    (!isTurnRunning || message.metadata.messageChannel === 'final');
  const hasToolConfirmation = toolConfirmationContent !== undefined;
  const hasElicitation = elicitationContent !== undefined;
  const outputTokenLimitNotice = isOutputTokenLimitFallback
    ? intl.formatMessage(i18n.outputTokenLimitFallback)
    : intl.formatMessage(i18n.outputTokenLimitNotice);
  const elicitationData =
    elicitationContent?.data.actionType === 'elicitation'
      ? (elicitationContent.data as typeof elicitationContent.data & {
          isSubmitted?: boolean;
          isCancelled?: boolean;
        })
      : undefined;

  return (
    <div
      className={cn('assistant-message flex justify-start min-w-0', withinTurn ? 'w-full' : 'w-[90%]')}
      data-message-channel={message.metadata.messageChannel}
    >
      <div className="flex flex-col w-full min-w-0">
        {/* Private model reasoning is not a progress report. Public tool stages
            are rendered by ToolActivityGroup while the turn is running. */}

        {(displayText.trim() || replyImages.length > 0) && (
          <div className="flex flex-col group">
            <div
              ref={contentRef}
              data-assistant-body
              className={cn(
                'w-full min-w-0',
                !withinTurn && 'agent-message-bubble',
                message.metadata.messageError && 'text-red-700 dark:text-red-400',
                message.metadata.messageChannel === 'commentary' && 'text-sm text-text-secondary'
              )}
              dir={messageDir}
            >
              {message.metadata.messageError ? (
                <PublicMessageError diagnostic={displayText} />
              ) : (
                replyText.trim() && (
                  <>
                    <div
                      data-testid="public-assistant-text"
                    >
                      <MarkdownContent
                        content={replyText}
                        assistantTerminology
                        progressTerminology={
                          message.metadata.messageChannel === 'commentary' ||
                          (message.metadata.messageChannel !== 'final' && toolRequests.length > 0)
                        }
                      />
                    </div>
                  </>
                )
              )}
              <ImageGallery images={replyImages} sessionId={sessionId} />
            </div>

            {toolRequests.length === 0 && (
              <div className="relative flex items-center justify-between">
                {showReplyFooter && (
                  <div className="text-xs font-mono text-text-secondary pt-1 transition-all duration-200 group-hover:-translate-y-4 group-hover:opacity-0">
                    {timestamp}
                  </div>
                )}
              </div>
            )}
            {showReplyFooter && (
              <AssistantMessageActions
                sessionId={sessionId}
                messageId={message.id}
                text={displayText}
                contentRef={contentRef}
              />
            )}
          </div>
        )}

        {toolRequests.length > 0 && toolPresentation !== 'none' && (
          <div className={cn(displayText && 'mt-2')}>
            <div className="relative flex flex-col w-full group">
              <div className="flex flex-col gap-3">
                {toolRequests.map((toolRequest, toolIndex) => {
                  const toolState = toolStates[toolIndex];
                  const hasResponse = toolState.response !== undefined;
                  const isApprovalClicked = Boolean(
                    toolState.confirmation && !toolState.isPending && hasResponse
                  );
                  return (
                    <div className="assistant-message-tool" key={toolRequest.id}>
                      <ToolCallWithResponse
                        presentation={toolPresentation}
                        sessionId={sessionId}
                        isCancelledMessage={false}
                        toolRequest={toolRequest}
                        toolResponse={toolState.response}
                        notifications={toolNotifications[toolIndex]}
                        isStreamingMessage={isStreaming}
                        isPendingApproval={toolState.isPending}
                        append={append}
                        confirmationContent={toolState.confirmation}
                        isApprovalClicked={isApprovalClicked}
                      />
                    </div>
                  );
                })}
              </div>
              <div className="flex items-center justify-between">
                <div
                  className={cn(
                    'text-xs text-text-secondary pt-1',
                    message.metadata.usage &&
                      'transition-all duration-200 group-hover:-translate-y-4 group-hover:opacity-0'
                  )}
                >
                  {!withinTurn && !isStreaming && !hideTimestamp && timestamp}
                </div>
              </div>
            </div>
          </div>
        )}

        {outputTokenLimitReached && (
          <div className="mt-2 flex items-start gap-2 rounded-lg border border-amber-500/30 bg-amber-500/[0.07] px-3 py-2 text-xs text-text-secondary">
            <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0 text-amber-600 dark:text-amber-400" />
            <span>{outputTokenLimitNotice}</span>
          </div>
        )}

        {!withinTurn &&
          showTurnMetadata &&
          message.metadata.usage &&
          message.metadata.messageChannel !== 'commentary' && (
            <div className="mt-1 flex justify-end">
              <MessageUsageStats usage={message.metadata.usage} />
            </div>
          )}

        {hasToolConfirmation && !toolConfirmationShownInline && (
          <ToolCallConfirmation
            sessionId={sessionId}
            isClicked={false}
            actionRequiredContent={toolConfirmationContent}
          />
        )}

        {hasElicitation && submitElicitationResponse && (
          <ElicitationRequest
            isCancelledMessage={elicitationData?.isCancelled === true}
            isClicked={elicitationData?.isSubmitted === true}
            actionRequiredContent={elicitationContent}
            onSubmit={submitElicitationResponse}
          />
        )}
      </div>
    </div>
  );
}

export default memo(AssistantMessage);
