import { Evidence } from './Evidence';
import React, { useContext, useEffect, useRef } from 'react';
import { Button } from './ui/button';
import { HintTooltip } from './ui/Tooltip';
import { ToolCallArguments, ToolCallArgumentValue } from './ToolCallArguments';
import MarkdownContent, { MarkdownLink } from './MarkdownContent';
import ImageGallery from './ImageGallery';
import ToolAudioResult from './ToolAudioResult';
import {
  FinalImageSourcesContext,
  imageSourceKey,
  imageSourcePath,
  isDeliverableImage,
  type GalleryImage,
} from './imagePresentation';
import {
  ToolRequestMessageContent,
  ToolResponseMessageContent,
  NotificationEvent,
  LiveOutputNotificationParams,
  ToolConfirmationData,
} from '../types/message';
import { cn, snakeToTitleCase } from '../utils';
import { ChevronRight, ExternalLink, Maximize2 } from 'lucide-react';
import { MessageLinkIcon } from './MessageLinkIcon';
import { ProjectFileSessionContext } from '../projects/ProjectFileContext';
import { useImageLightbox } from './ImageLightboxContext';
import type { CallToolResult } from '@modelcontextprotocol/sdk/types.js';
import type { ContentBlock } from '../types/message';

import McpAppRenderer from './McpApps/McpAppRenderer';
import ToolApprovalButtons from './ToolApprovalButtons';
import { defineMessages, useIntl } from '../i18n';
import { ToolActivityMarker } from './ToolActivityMarker';
import { ToolActivityDetails } from './ToolActivityDetails';
import { isInterruptedToolResult, toolActivityStatus } from './toolActivityStatus';
import { routingMessages, upgradeReceipt } from './settings/models/routingPresentation';
import { getToolBaseName, toolActivityDescription } from './toolActivityLabels';
import { useUiPreferences } from '../utils/uiPreferences';

export { toolActivityDescription };

type LoadingStatus = 'loading' | 'success' | 'error' | 'pending';

const i18n = defineMessages({
  structuredOutput: {
    id: 'toolCallWithResponse.structuredOutput',
    defaultMessage: 'Structured result',
  },
  stepRunning: { id: 'workActivity.stepRunning', defaultMessage: 'Running' },
  stepFailed: { id: 'workActivity.stepFailed', defaultMessage: 'Failed' },
  stepWaiting: { id: 'workActivity.stepWaiting', defaultMessage: 'Waiting for approval' },
  stepUnconfirmed: { id: 'workActivity.stepUnconfirmed', defaultMessage: 'No confirmed result' },
  earlierResult: { id: 'chat.history.toolResult', defaultMessage: 'Earlier tool result' },
  viewSubagentSession: {
    id: 'toolCallWithResponse.viewSubagentSession',
    defaultMessage: 'View subagent session',
  },
  toolDetails: {
    id: 'toolCallWithResponse.toolDetails',
    defaultMessage: 'Tool Details',
  },
  code: {
    id: 'toolCallWithResponse.code',
    defaultMessage: 'Code',
  },
  output: {
    id: 'toolCallWithResponse.output',
    defaultMessage: 'Output',
  },
  toolResultAlt: {
    id: 'toolCallWithResponse.toolResultAlt',
    defaultMessage: 'Tool result',
  },
  activityCount: {
    id: 'toolCallWithResponse.activityCount',
    defaultMessage: 'Activity ({count})',
  },
  logs: {
    id: 'toolCallWithResponse.logs',
    defaultMessage: 'Logs',
  },
  loadingSpinner: {
    id: 'toolCallWithResponse.loadingSpinner',
    defaultMessage: 'Loading spinner',
  },
  invalidRequest: {
    id: 'toolCallWithResponse.invalidRequest',
    defaultMessage: 'Tool request is incomplete or invalid.',
  },
  incompleteResult: {
    id: 'toolCallWithResponse.incompleteResult',
    defaultMessage: 'The tool returned an incomplete result.',
  },
  missingResult: {
    id: 'toolCallWithResponse.missingResult',
    defaultMessage: 'No tool result was received.',
  },
  cancelledWithoutResult: {
    id: 'toolCallWithResponse.cancelledWithoutResult',
    defaultMessage: 'The operation was cancelled before a tool result was received.',
  },
});

interface ToolGraphNode {
  tool: string;
  description: string;
  depends_on: number[];
}

type UiMeta = {
  ui?: {
    resourceUri?: string;
  };
  extensionName?: string;
  toolName?: string;
  toolNameIsActual?: boolean;
  subagent_session_id?: string;
};

type ToolResultValue = {
  content: ContentBlock[];
  structuredContent?: unknown;
  isError: boolean;
  _meta?: UiMeta;
};

type ToolResultWithMeta = {
  status?: string;
  value?: ToolResultValue & {
    _meta?: UiMeta;
  };
};

type ToolRequestWithMeta = ToolRequestMessageContent & {
  _meta?: UiMeta;
  toolCall: {
    status: 'success';
    value: {
      name: string;
      arguments?: Record<string, unknown>;
    };
  };
};

interface ToolCallWithResponseProps {
  /** Original message timestamp for sessions predating per-tool timing metadata. */
  requestCreatedAt?: number;
  requestUnavailable?: boolean;
  currentAction?: boolean;
  recoveredFailure?: boolean;
  presentation?: 'all' | 'details' | 'record' | 'attachments' | 'images' | 'interactive';
  sessionId?: string;
  isCancelledMessage: boolean;
  toolRequest: ToolRequestMessageContent;
  toolResponse?: ToolResponseMessageContent;
  notifications?: NotificationEvent[];
  isStreamingMessage?: boolean;
  isPendingApproval: boolean;
  append?: (value: string) => void;
  confirmationContent?: ToolConfirmationData;
  isApprovalClicked?: boolean;
}

function getSubagentSessionId(
  toolResponse?: ToolResponseMessageContent,
  notifications?: NotificationEvent[]
): string | null {
  const result = toolResponse?.toolResult as ToolResultWithMeta | undefined;
  const sessionId =
    result?.status === 'success' ? result?.value?._meta?.subagent_session_id : undefined;
  if (typeof sessionId === 'string') return sessionId;

  // Fallback: extract from subagent notifications (e.g. when delegate was cancelled mid-stream)
  if (notifications) {
    for (const n of notifications) {
      const message = n.message as { method?: string; params?: Record<string, unknown> };
      if (message.method !== 'notifications/message') continue;
      const data = message.params?.data;
      if (data && typeof data === 'object' && 'type' in data && 'subagent_id' in data) {
        const record = data as Record<string, unknown>;
        if (record.type === 'subagent_tool_request' && typeof record.subagent_id === 'string') {
          return record.subagent_id;
        }
      }
    }
  }

  return null;
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

export function hasCompleteToolResult(toolResult: Record<string, unknown> | undefined): boolean {
  return Boolean(
    !isInterruptedToolResult(toolResult) &&
    toolResult?.status === 'success' &&
    isRecord(toolResult.value) &&
    Array.isArray(toolResult.value.content)
  );
}

function getToolResultContent(toolResult: Record<string, unknown>): ContentBlock[] {
  if (!isRecord(toolResult)) return [];
  if (toolResult.status === 'error') {
    return typeof toolResult.error === 'string' ? [{ type: 'text', text: toolResult.error }] : [];
  }
  if (!hasCompleteToolResult(toolResult)) {
    return [];
  }
  const value = toolResult.value as ToolResultValue;
  return value.content.filter((item) => {
    if (!isRecord(item) || typeof item.type !== 'string') return false;
    const annotations = (item as { annotations?: { audience?: string[] } }).annotations;
    return !Array.isArray(annotations?.audience) || annotations.audience.includes('user');
  });
}

/** Deliverable images of one tool result, excluding ones the final reply already shows. */
export function deliverableToolImages(
  toolResponse: ToolResponseMessageContent | undefined,
  finalSources: ReadonlySet<string>
): GalleryImage[] {
  if (!toolResponse) return [];
  const structured = (toolResponse.toolResult as ToolResultWithMeta)?.value?.structuredContent;
  return getToolResultContent(toolResponse.toolResult as unknown as Record<string, unknown>)
    .filter(
      (item): item is ContentBlock & { data: string; mimeType: string } =>
        item.type === 'image' &&
        'data' in item &&
        'mimeType' in item &&
        isDeliverableImage(item, structured) &&
        !finalSources.has(imageSourceKey(imageSourcePath(item, structured) ?? '') ?? '')
    )
    .map((item, index) => ({
      key: `${toolResponse.id}:${index}`,
      src: `data:${item.mimeType};base64,${item.data}`,
      sourcePath: imageSourcePath(item, structured),
    }));
}

/** Diagnostic / inspected images (including assistant-audience blocks) shown in the expanded tool details. */
export function inspectedToolImages(
  toolResponse: ToolResponseMessageContent | undefined
): GalleryImage[] {
  if (!toolResponse) return [];
  const toolResult = toolResponse.toolResult as unknown as Record<string, unknown>;
  if (!hasCompleteToolResult(toolResult)) return [];
  const value = toolResult.value as ToolResultValue;
  const structured = (toolResponse.toolResult as ToolResultWithMeta)?.value?.structuredContent;
  const effectiveStructured =
    isRecord(structured) && isRecord(structured.structuredContent)
      ? structured.structuredContent
      : structured;
  const rawBlocks: unknown[] = [...value.content];
  if (isRecord(structured) && Array.isArray(structured.content)) {
    rawBlocks.push(...structured.content);
  }
  const seen = new Set<string>();
  const images: GalleryImage[] = [];
  rawBlocks.forEach((item, index) => {
    if (
      !isRecord(item) ||
      item.type !== 'image' ||
      typeof (item as { data?: unknown }).data !== 'string' ||
      typeof (item as { mimeType?: unknown }).mimeType !== 'string'
    ) {
      return;
    }
    const imageItem = item as ContentBlock & { data: string; mimeType: string };
    if (isDeliverableImage(imageItem, effectiveStructured)) return;
    const sourcePath = imageSourcePath(imageItem, effectiveStructured);
    const dedupeKey = sourcePath || `${imageItem.mimeType}:${imageItem.data.slice(0, 64)}`;
    if (seen.has(dedupeKey)) return;
    seen.add(dedupeKey);
    const fileName = sourcePath
      ? sourcePath.replace(/\\/g, '/').split('/').pop()
      : undefined;
    images.push({
      key: `inspected:${toolResponse.id}:${index}`,
      src: `data:${imageItem.mimeType};base64,${imageItem.data}`,
      alt: fileName,
      sourcePath,
    });
  });
  return images;
}

function WorkRecordImageStrip({
  images,
  sessionId,
}: {
  images: readonly GalleryImage[];
  sessionId?: string | null;
}) {
  const intl = useIntl();
  const boundSession = useContext(ProjectFileSessionContext);
  const currentSession = sessionId ?? boundSession;
  const lightbox = useImageLightbox(
    images.map((image) => ({ ...image, sessionId: currentSession }))
  );

  if (!images.length) return null;

  return (
    <div
      ref={lightbox.anchor}
      data-testid="work-record-image-strip"
      className="ml-5 mb-2 mt-1 flex flex-wrap items-start gap-2"
    >
      {images.map((image, index) => {
        const caption = image.alt || intl.formatMessage(i18n.toolResultAlt);
        return (
          <HintTooltip key={image.key} content={image.sourcePath || caption} side="top">
            <button
              type="button"
              onClick={() => lightbox.open?.(index)}
              aria-label={caption}
              className="group relative flex flex-col overflow-hidden rounded-lg border border-border-primary/80 bg-background-secondary/40 text-left transition-colors hover:border-border-secondary focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-border-primary"
            >
              <span className="relative block h-20 max-w-[160px] min-w-[72px] overflow-hidden bg-background-secondary/60">
                <img
                  src={image.src}
                  alt={caption}
                  className="h-full w-full object-cover transition-transform duration-200 group-hover:scale-[1.03]"
                />
                <span
                  aria-hidden="true"
                  className="pointer-events-none absolute right-1 top-1 inline-flex h-5 w-5 items-center justify-center rounded-md bg-black/55 text-white opacity-0 transition-opacity group-hover:opacity-100"
                >
                  <Maximize2 className="h-3 w-3" />
                </span>
              </span>
              {image.alt && (
                <span className="max-w-[160px] truncate px-1.5 py-0.5 text-xs leading-[1.45] text-text-secondary">
                  {image.alt}
                </span>
              )}
            </button>
          </HintTooltip>
        );
      })}
    </div>
  );
}

interface McpAppWrapperProps {
  toolRequest: ToolRequestMessageContent;
  toolResponse?: ToolResponseMessageContent;
  sessionId: string;
  append?: (value: string) => void;
}

export function resolveMcpAppMetadata(
  responseMeta: UiMeta | undefined
): { resourceUri: string; extensionName: string; toolName: string } | null {
  const resourceUri = responseMeta?.ui?.resourceUri;
  const extensionName = responseMeta?.extensionName;
  const toolName = responseMeta?.toolName;
  if (resourceUri && extensionName && toolName) {
    const legacyPrefix = `${extensionName}__`;
    const actualToolName = responseMeta.toolNameIsActual
      ? toolName
      : toolName.startsWith(legacyPrefix)
        ? toolName.slice(legacyPrefix.length)
        : toolName;
    if (actualToolName) {
      return { resourceUri, extensionName, toolName: actualToolName };
    }
  }

  return null;
}

function McpAppWrapper({
  toolRequest,
  toolResponse,
  sessionId,
  append,
}: McpAppWrapperProps): React.ReactNode {
  const requestWithMeta = toolRequest as ToolRequestWithMeta;
  const resultWithMeta = toolResponse?.toolResult as ToolResultWithMeta | undefined;
  const responseMeta =
    resultWithMeta?.status === 'success' && resultWithMeta.value
      ? resultWithMeta.value._meta
      : undefined;
  const appMetadata = resolveMcpAppMetadata(responseMeta);

  const toolArguments =
    requestWithMeta.toolCall.status === 'success'
      ? requestWithMeta.toolCall.value.arguments
      : undefined;

  const toolInput = { arguments: toolArguments || {} };

  const toolResult =
    resultWithMeta?.status === 'success' && resultWithMeta.value
      ? (resultWithMeta.value as unknown as CallToolResult)
      : undefined;

  if (!appMetadata) return null;
  if (requestWithMeta.toolCall.status !== 'success') return null;

  const { resourceUri, extensionName, toolName } = appMetadata;

  return (
    <div className="mt-3">
      <McpAppRenderer
        resourceUri={resourceUri}
        toolInput={toolInput}
        toolResult={toolResult}
        extensionName={extensionName}
        toolName={toolName}
        sessionId={sessionId}
        append={append}
      />
    </div>
  );
}

export default function ToolCallWithResponse({
  requestUnavailable = false,
  currentAction,
  recoveredFailure = false,
  presentation = 'all',
  sessionId,
  isCancelledMessage,
  toolRequest,
  toolResponse,
  notifications,
  isStreamingMessage,
  isPendingApproval,
  append,
  confirmationContent,
  isApprovalClicked,
}: ToolCallWithResponseProps) {
  const intl = useIntl();
  const finalSources = useContext(FinalImageSourcesContext);
  // Handle both the wrapped ToolResult format and the unwrapped format
  // The server serializes ToolResult<T> as { status: "success", value: T } or { status: "error", error: string }
  const toolCallData = toolRequest.toolCall as Record<string, unknown>;
  const toolCall =
    toolCallData?.status === 'success'
      ? (toolCallData.value as { name: string; arguments: Record<string, unknown> })
      : (toolCallData as { name: string; arguments: Record<string, unknown> });

  if (!toolCall || typeof toolCall.name !== 'string' || toolCallData?.status === 'error') {
    if (
      presentation === 'attachments' ||
      presentation === 'images' ||
      presentation === 'interactive'
    )
      return null;
    const error = typeof toolCallData?.error === 'string' ? toolCallData.error : undefined;
    return (
      <div role="alert" className="rounded-lg border border-red-500/30 p-3 text-sm">
        <span>{intl.formatMessage(i18n.invalidRequest)}</span>
        {error && (
          <details className="mt-2 text-text-secondary">
            <summary className="cursor-pointer">{intl.formatMessage(i18n.toolDetails)}</summary>
            <pre className="mt-2 whitespace-pre-wrap break-all text-xs">{error}</pre>
          </details>
        )}
      </div>
    );
  }

  const resultWithMeta = toolResponse?.toolResult as ToolResultWithMeta;
  const hasMcpAppResourceURI = Boolean(resultWithMeta?.value?._meta?.ui?.resourceUri);

  const shouldShowMcpContent = !isPendingApproval;

  const showInlineApproval = isPendingApproval && confirmationContent && sessionId;
  const images = (
    <ImageGallery
      images={deliverableToolImages(toolResponse, finalSources)}
      sessionId={sessionId}
    />
  );
  const interactive =
    !requestUnavailable && shouldShowMcpContent && hasMcpAppResourceURI && sessionId ? (
      <McpAppWrapper
        toolRequest={toolRequest}
        toolResponse={toolResponse}
        sessionId={sessionId}
        append={append}
      />
    ) : null;
  const attachments = (
    <>
      {images}
      {interactive}
    </>
  );
  if (presentation === 'attachments') return attachments;
  if (presentation === 'images') return images;
  if (presentation === 'interactive') return interactive;

  return (
    <>
      {presentation === 'all' && attachments}
      <div
        className={cn(
          'w-full min-w-0 text-sm font-sans',
          showInlineApproval && 'overflow-hidden rounded-lg border border-amber-500/50 bg-amber-50/5'
        )}
      >
        <ToolCallView
          sessionId={sessionId}
          presentation={presentation}
          requestUnavailable={requestUnavailable}
          currentAction={currentAction}
          recoveredFailure={recoveredFailure}
          {...{
            isCancelledMessage,
            toolCall,
            toolResponse,
            notifications,
            isStreamingMessage,
            isPendingApproval,
          }}
        />
        {/* Inline approval UI */}
        {showInlineApproval && (
          <div className="border-t border-amber-500/30">
            {confirmationContent.prompt && (
              <div className="px-4 py-2 text-sm text-amber-600 dark:text-amber-400 bg-amber-50/10">
                {confirmationContent.prompt}
              </div>
            )}
            <div className="px-4 pb-2">
              <ToolApprovalButtons
                data={{
                  generation: confirmationContent.generation,
                  decision: confirmationContent.decision,
                  isSubmitted: confirmationContent.isSubmitted,
                  id: confirmationContent.id,
                  toolName: confirmationContent.toolName,
                  prompt: confirmationContent.prompt ?? undefined,
                  sessionId,
                  isClicked: isApprovalClicked,
                }}
              />
            </div>
          </div>
        )}
      </div>
    </>
  );
}

interface ToolCallExpandableProps {
  compact?: boolean;
  description?: string;
  label: string | React.ReactNode;
  isStartExpanded?: boolean;
  children: React.ReactNode;
  className?: string;
}

function ToolCallExpandable({
  compact = false,
  description,
  label,
  isStartExpanded = false,
  children,
  className = '',
}: ToolCallExpandableProps) {
  const [isExpandedState, setIsExpanded] = React.useState<boolean | null>(null);
  const isExpanded = isExpandedState === null ? isStartExpanded : isExpandedState;
  const toggleExpand = () => setIsExpanded(!isExpanded);
  const trigger = (
    <Button
      type="button"
      aria-expanded={isExpanded}
      aria-description={description}
      onClick={toggleExpand}
      className={cn(
        'group w-full flex justify-between items-center gap-2 transition-colors',
        compact ? 'pc-work-tool-trigger rounded-md' : 'rounded-none pr-2'
      )}
      variant="ghost"
    >
      <span className="flex items-center font-sans font-normal min-w-0 flex-1 overflow-hidden">
        {label}
      </span>
      {!compact && (
        <ChevronRight
          className={cn(
            'size-3.5 shrink-0 text-text-secondary transition-transform',
            isExpanded && 'rotate-90'
          )}
        />
      )}
    </Button>
  );
  return (
    <div className={className}>
      {trigger}
      {isExpanded && <div>{children}</div>}
    </div>
  );
}

interface ToolCallViewProps {
  sessionId?: string;
  presentation?: ToolCallWithResponseProps['presentation'];
  requestUnavailable?: boolean;
  currentAction?: boolean;
  recoveredFailure?: boolean;
  isCancelledMessage: boolean;
  toolCall: {
    name: string;
    arguments: Record<string, unknown>;
  };
  toolResponse?: ToolResponseMessageContent;
  notifications?: NotificationEvent[];
  isStreamingMessage?: boolean;
  isPendingApproval?: boolean;
}

interface Progress {
  progress: number;
  progressToken: string;
  total?: number;
  message?: string;
}

interface SubagentToolRequestData {
  type: 'subagent_tool_request';
  subagent_id: string;
  tool_call: {
    name: string;
    arguments?: { tool_graph?: ToolGraphNode[] };
  };
}

const isSubagentToolRequestData = (data: unknown): data is SubagentToolRequestData => {
  if (!data || typeof data !== 'object') {
    return false;
  }
  const record = data as Record<string, unknown>;
  if (record.type !== 'subagent_tool_request') {
    return false;
  }
  if (typeof record.subagent_id !== 'string') {
    return false;
  }
  if (!record.tool_call || typeof record.tool_call !== 'object') {
    return false;
  }
  const toolCall = record.tool_call as Record<string, unknown>;
  return typeof toolCall.name === 'string';
};

const formatSubagentToolCall = (data: SubagentToolRequestData): string => {
  const subagentId = data.subagent_id;
  const toolCall = data.tool_call;
  const toolCallName = toolCall.name;

  const shortId = subagentId?.split('_').pop() || subagentId;

  const parts = toolCallName.split('__').reverse();
  const toolName = parts[0] || 'unknown';
  const extensionName = parts.slice(1).reverse().join('__') || '';
  const toolGraph = toolCall.arguments?.tool_graph;

  if (toolName === 'execute_typescript' && toolGraph && toolGraph.length > 0) {
    const plural = toolGraph.length === 1 ? '' : 's';
    const header = `[subagent:${shortId}] ${toolGraph.length} tool call${plural} | execute_typescript`;
    const lines = toolGraph.map((node, idx) => {
      const deps =
        node.depends_on && node.depends_on.length > 0
          ? ` (uses ${node.depends_on.map((d) => d + 1).join(', ')})`
          : '';
      return `  ${idx + 1}. ${node.tool}: ${node.description}${deps}`;
    });
    return [header, ...lines].join('\n');
  }

  return extensionName
    ? `[subagent:${shortId}] ${toolName} | ${extensionName}`
    : `[subagent:${shortId}] ${toolName}`;
};

const logToString = (logMessage: NotificationEvent) => {
  const message = logMessage.message as { method: string; params: unknown };
  const params = message.params as Record<string, unknown>;

  if (
    params &&
    params.data &&
    typeof params.data === 'object' &&
    'type' in params.data &&
    params.data.type === 'subagent_tool_request'
  ) {
    if (isSubagentToolRequestData(params.data)) {
      return formatSubagentToolCall(params.data);
    }
  }

  // Special case for the developer system shell logs
  if (
    params &&
    params.data &&
    typeof params.data === 'object' &&
    'output' in params.data &&
    'stream' in params.data
  ) {
    return `[${params.data.stream}] ${params.data.output}`;
  }

  return typeof params.data === 'string' ? params.data : JSON.stringify(params.data);
};

const notificationToProgress = (notification: NotificationEvent): Progress => {
  const message = notification.message as { method: string; params: unknown };
  return message.params as Progress;
};

const liveOutputToString = (notifications: NotificationEvent[] | undefined): string =>
  notifications
    ?.filter((notification) => {
      const message = notification.message as { method?: string };
      return message.method === 'particraft/live_output';
    })
    .flatMap((notification) => {
      const message = notification.message as { params?: LiveOutputNotificationParams };
      return message.params?.chunks.map((chunk) => chunk.output) ?? [];
    })
    .join('') ?? '';

function ToolCallView({
  sessionId,
  presentation = 'all',
  requestUnavailable = false,
  currentAction,
  recoveredFailure = false,
  isCancelledMessage,
  toolCall,
  toolResponse,
  notifications,
  isStreamingMessage = false,
  isPendingApproval = false,
}: ToolCallViewProps) {
  const intl = useIntl();
  const { toolCollapseMode } = useUiPreferences();

  const isToolDetails = toolCall?.arguments && Object.entries(toolCall.arguments).length > 0;

  const toolResult = toolResponse?.toolResult as Record<string, unknown> | undefined;
  const toolResultValue = toolResult?.value as ToolResultValue | undefined;
  const hasCompleteResult = hasCompleteToolResult(toolResult);
  const inspectedImages = inspectedToolImages(toolResponse);

  const loadingStatus: LoadingStatus = toolActivityStatus(
    toolResponse,
    isStreamingMessage,
    isCancelledMessage,
    isPendingApproval
  );
  // A finished prompt (or a cancelled one) is not an execution receipt.
  const resultNotice = !toolResponse
    ? !isStreamingMessage && !isPendingApproval
      ? intl.formatMessage(isCancelledMessage ? i18n.cancelledWithoutResult : i18n.missingResult)
      : undefined
    : !hasCompleteResult && toolResult?.status !== 'error'
      ? intl.formatMessage(i18n.incompleteResult)
      : undefined;

  // Images have a dedicated preview.
  const toolResults = toolResult
    ? getToolResultContent(toolResult).filter((item) => item.type !== 'image')
    : [];
  const isRouting = ['request_model_upgrade', 'handoff_execution'].includes(
    getToolBaseName(toolCall.name)
  );
  const upgradeStatus =
    isRouting && loadingStatus === 'success'
      ? upgradeReceipt(toolResultValue?.structuredContent, toolResults).queued
        ? routingMessages.requested
        : i18n.stepUnconfirmed
      : null;
  const audioResults = toolResults.filter((item) => item.type === 'audio');
  const liveOutput = toolResponse ? '' : liveOutputToString(notifications);

  const logs = notifications
    ?.filter((notification) => {
      const message = notification.message as { method?: string };
      return message.method === 'notifications/message';
    })
    .map(logToString);

  const progress = notifications
    ?.filter((notification) => {
      const message = notification.message as { method?: string };
      return message.method === 'notifications/progress';
    })
    .map(notificationToProgress)
    .reduce((map, item) => {
      const key = item.progressToken;
      if (!map.has(key)) {
        map.set(key, []);
      }
      map.get(key)!.push(item);
      return map;
    }, new Map<string, Progress[]>());

  const progressEntries = [...(progress?.values() || [])].map(
    (entries) => entries.sort((a, b) => b.progress - a.progress)[0]
  );

  // Extract tool label content to avoid duplication
  const getToolLabelContent = () => {
    if (requestUnavailable) return intl.formatMessage(i18n.earlierResult);
    const description = toolActivityDescription(toolCall, intl);
    if (description) {
      return description;
    }
    // Fallback tool name formatting
    return snakeToTitleCase(getToolBaseName(toolCall.name));
  };
  const isActiveLoading = loadingStatus === 'loading' && !isPendingApproval;
  const title = currentAction ? intl.formatMessage(i18n.toolDetails) : getToolLabelContent();
  const toolStatusText = !upgradeStatus && loadingStatus === 'success' ? undefined : intl.formatMessage(
    upgradeStatus ??
      (loadingStatus === 'error'
        ? i18n.stepFailed
        : isPendingApproval
          ? i18n.stepWaiting
          : loadingStatus === 'loading'
            ? i18n.stepRunning
            : i18n.stepUnconfirmed)
  );
  const toolLabel = (
    <span className="pc-work-columns flex flex-1 items-center gap-2 min-w-0 w-full">
      <ToolActivityMarker
        name={toolCall.name}
        args={toolCall.arguments}
        status={loadingStatus}
        recovered={recoveredFailure}
      />
      <span className="flex-1 min-w-0 truncate whitespace-nowrap">
        {isActiveLoading ? (
          <span className="pc-text-shimmer max-w-full truncate align-bottom">{title}</span>
        ) : (
          title
        )}
      </span>
    </span>
  );
  const detailsMedia = (
    <>
      {inspectedImages.length > 0 && (
        <WorkRecordImageStrip images={inspectedImages} sessionId={sessionId} />
      )}
      {audioResults.map((result, index) => (
        <ToolAudioResult key={index} data={result.data} mimeType={result.mimeType} />
      ))}
    </>
  );
  const hasDetailsMedia = inspectedImages.length > 0 || audioResults.length > 0;
  return (
    <ToolCallExpandable
      compact
      isStartExpanded={toolCollapseMode === 'expanded'}
      label={toolLabel}
      description={toolStatusText}
    >
      <ToolActivityDetails
        evidence={presentation !== 'details' && (
          <Evidence id={sessionId} value={toolResultValue?.structuredContent} />
        )}
        action={getToolLabelContent()}
        name={toolCall.name}
        args={toolCall.arguments ?? {}}
        structured={toolResultValue?.structuredContent}
        results={toolResults}
        status={loadingStatus}
        notice={resultNotice}
        media={hasDetailsMedia ? detailsMedia : null}
      >
        <div className="px-4 py-2 font-mono text-xs text-text-secondary break-all">
          {toolCall.name}
        </div>
        {resultNotice && (
          <p role="status" className="border-t border-border-primary px-4 py-2 text-text-secondary">
            {resultNotice}
          </p>
        )}
        {(() => {
          const code = toolCall.arguments?.code as unknown as string | undefined;
          const toolGraph = toolCall.arguments?.tool_graph as unknown as
            ToolGraphNode[] | undefined;

          if (
            toolCall.name === 'code_execution__execute_typescript' &&
            (typeof code === 'string' || Array.isArray(toolGraph))
          ) {
            return (
              <div className="border-t border-border-primary">
                <CodeModeView toolGraph={toolGraph} code={code} />
              </div>
            );
          }

          if (isToolDetails) {
            return (
              <div className="border-t border-border-primary">
                <ToolDetailsView toolCall={toolCall} isStartExpanded />
              </div>
            );
          }

          return null;
        })()}

        {logs && logs.length > 0 && (
          <div className="border-t border-border-primary">
            <ToolLogsView logs={logs} working={loadingStatus === 'loading'} isStartExpanded />
          </div>
        )}

        {liveOutput && (
          <div className="border-t border-border-primary">
            <LiveOutputView output={liveOutput} />
          </div>
        )}

        {toolResults.length === 0 &&
          progressEntries.length > 0 &&
          progressEntries.map((entry, index) => (
            <div className="p-3 border-t border-border-primary" key={index}>
              <ProgressBar progress={entry.progress} total={entry.total} message={entry.message} />
            </div>
          ))}

        {/* Tool Output */}
        <>
          {toolResults
            .filter((result) => result.type !== 'audio')
            .map((result, index) => (
              <div key={index} className={cn('border-t border-border-primary')}>
                <ToolResultView toolCall={toolCall} result={result} isStartExpanded />
              </div>
            ))}
        </>

        {toolResultValue?.structuredContent !== undefined && (
          <div className="border-t border-border-primary">
            <ToolCallExpandable
              label={
                <span className="pl-4 py-1 font-sans text-sm">
                  {intl.formatMessage(i18n.structuredOutput)}
                </span>
              }
            >
              <StructuredResultBody value={toolResultValue.structuredContent} />
            </ToolCallExpandable>
          </div>
        )}

        {(() => {
          if (loadingStatus === 'loading') return null;
          const subagentSessionId = getSubagentSessionId(toolResponse, notifications);
          if (!subagentSessionId) return null;
          return (
            <div className="border-t border-border-primary">
              <button
                onClick={() => {
                  window.electron.createChatWindow({
                    resumeSessionId: subagentSessionId,
                    viewType: 'pair',
                  });
                }}
                className="w-full flex items-center gap-2 px-4 py-2 text-xs text-text-secondary hover:text-text-primary hover:bg-background-secondary transition-colors cursor-pointer"
              >
                <ExternalLink className="w-3 h-3 flex-shrink-0" />
                <span>{intl.formatMessage(i18n.viewSubagentSession)}</span>
              </button>
            </div>
          );
        })()}
      </ToolActivityDetails>
    </ToolCallExpandable>
  );
}

interface ToolDetailsViewProps {
  toolCall: {
    name: string;
    arguments: Record<string, unknown>;
  };
  isStartExpanded: boolean;
}

// This component is not mounted until the user opens the structured result.
// A large geometry receipt must not be serialized on every streamed event.
const StructuredResultBody = React.memo(function StructuredResultBody({
  value,
}: {
  value: unknown;
}) {
  return (
    <pre
      data-testid="structured-tool-result"
      className="max-h-[32rem] overflow-auto whitespace-pre-wrap break-words px-4 py-3 font-mono text-xs"
    >
      {JSON.stringify(value, null, 2)}
    </pre>
  );
});

function ToolDetailsView({ toolCall, isStartExpanded }: ToolDetailsViewProps) {
  const intl = useIntl();
  return (
    <ToolCallExpandable
      label={<span className="pl-4 font-sans text-sm">{intl.formatMessage(i18n.toolDetails)}</span>}
      isStartExpanded={isStartExpanded}
    >
      <div className="pr-4 pl-8">
        {toolCall.arguments && (
          <ToolCallArguments args={toolCall.arguments as Record<string, ToolCallArgumentValue>} />
        )}
      </div>
    </ToolCallExpandable>
  );
}

interface CodeModeViewProps {
  toolGraph?: ToolGraphNode[];
  code?: string;
}

function CodeModeView({ toolGraph, code }: CodeModeViewProps) {
  const intl = useIntl();
  const renderGraph = () => {
    const graph = toolGraph ?? [];
    if (graph.length === 0) return null;

    const lines: string[] = [];

    graph.forEach((node, index) => {
      const deps =
        node.depends_on.length > 0 ? ` (uses ${node.depends_on.map((d) => d + 1).join(', ')})` : '';
      lines.push(`${index + 1}. ${node.tool}: ${node.description}${deps}`);
    });

    return lines.join('\n');
  };

  return (
    <div className="px-4 py-2">
      {toolGraph && (
        <pre className="font-mono text-xs text-textSubtle whitespace-pre-wrap">{renderGraph()}</pre>
      )}
      {code && (
        <div className="border-t border-border-primary -mx-4 mt-2">
          <ToolCallExpandable
            label={<span className="pl-4 font-sans text-sm">{intl.formatMessage(i18n.code)}</span>}
            isStartExpanded={false}
          >
            <MarkdownContent
              content={'```typescript\n' + code + '\n```'}
              className="whitespace-pre-wrap max-w-full overflow-x-auto"
            />
          </ToolCallExpandable>
        </div>
      )}
    </div>
  );
}

interface ToolResultViewProps {
  toolCall: {
    name: string;
    arguments: Record<string, unknown>;
  };
  result: ContentBlock;
  isStartExpanded: boolean;
}

function LiveOutputView({ output }: { output: string }) {
  const intl = useIntl();
  const outputRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (outputRef.current) {
      outputRef.current.scrollTop = outputRef.current.scrollHeight;
    }
  }, [output]);

  return (
    <ToolCallExpandable
      label={<span className="pl-4 py-1 font-sans text-sm">{intl.formatMessage(i18n.output)}</span>}
      isStartExpanded={true}
    >
      <div ref={outputRef} className="max-h-[20rem] overflow-y-auto px-4 py-3">
        <pre className="font-mono text-xs text-textSubtle whitespace-pre-wrap break-words">
          {output}
        </pre>
      </div>
    </ToolCallExpandable>
  );
}

function ToolResultView({ result, isStartExpanded }: ToolResultViewProps) {
  const intl = useIntl();
  const hasText = (c: ContentBlock): c is ContentBlock & { text: string } =>
    'text' in c && typeof (c as Record<string, unknown>).text === 'string';

  const hasImage = (c: ContentBlock): c is ContentBlock & { data: string; mimeType: string } => {
    if (!('data' in c && 'mimeType' in c)) return false;
    const mimeType = (c as Record<string, unknown>).mimeType;
    return typeof mimeType === 'string' && mimeType.startsWith('image');
  };

  const hasResource = (c: ContentBlock): c is ContentBlock & { resource: unknown } =>
    'resource' in c;

  return (
    <ToolCallExpandable
      label={<span className="pl-4 py-1 font-sans text-sm">{intl.formatMessage(i18n.output)}</span>}
      isStartExpanded={isStartExpanded}
    >
      <div className="pl-4 pr-4 py-4">
        {result.type === 'resource_link' && (
          <div className="flex min-w-0 items-start gap-3 rounded-lg border border-border-primary bg-background-primary p-3">
            <MessageLinkIcon
              target={result.uri}
              label={result.title || result.name}
              size={18}
              className="mt-0.5 shrink-0"
            />
            <div className="min-w-0 text-sm">
              <MarkdownLink
                href={result.uri}
                showIcon={false}
                className="break-all underline underline-offset-2"
              >
                {result.title || result.name || result.uri}
              </MarkdownLink>
              {result.description && (
                <p className="mt-1 break-words text-xs text-text-secondary">{result.description}</p>
              )}
              <p className="mt-1 break-all text-xs text-text-secondary">{result.uri}</p>
            </div>
          </div>
        )}
        {result.type === 'audio' && (
          <ToolAudioResult data={result.data} mimeType={result.mimeType} />
        )}
        {hasText(result) && (
          <pre className="font-mono text-xs whitespace-pre-wrap max-w-full overflow-x-auto">
            {result.text.trim()}
          </pre>
        )}
        {hasImage(result) && (
          <img
            src={`data:${result.mimeType};base64,${result.data}`}
            alt={intl.formatMessage(i18n.toolResultAlt)}
            className="max-w-full h-auto rounded-md my-2"
            onError={(e) => {
              console.error('Failed to load image');
              e.currentTarget.style.display = 'none';
            }}
          />
        )}
        {hasResource(result) && (
          <pre className="font-sans text-sm">{JSON.stringify(result, null, 2)}</pre>
        )}
      </div>
    </ToolCallExpandable>
  );
}

function SubagentLogEntry({ log }: { log: string }) {
  const subagentMatch = log.match(/^\[subagent:(\w+)\]\s*([\s\S]*)/);
  if (!subagentMatch) {
    return <span className="font-sans text-sm text-textSubtle">{log}</span>;
  }

  const [, , rest] = subagentMatch;
  const [firstLine, ...detailLines] = rest.split('\n');
  const parts = firstLine.split(' | ');
  const toolName = parts[0]?.trim() || firstLine;
  const extensionName = parts[1]?.trim();

  return (
    <div className="font-sans text-sm text-textSubtle">
      <span className="flex items-center gap-1.5">
        <span
          className="inline-block h-3 w-[2px] flex-shrink-0 bg-accent/70"
          aria-hidden="true"
        />
        <span className="font-medium text-text-secondary">{toolName}</span>
        {extensionName && <span className="text-textSubtle opacity-60">· {extensionName}</span>}
      </span>
      {detailLines.length > 0 && (
        <pre className="ml-3 mt-0.5 text-xs text-textSubtle whitespace-pre-wrap">
          {detailLines.join('\n')}
        </pre>
      )}
    </div>
  );
}

function ToolLogsView({
  logs,
  working,
  isStartExpanded,
}: {
  logs: string[];
  working: boolean;
  isStartExpanded?: boolean;
}) {
  const intl = useIntl();
  const boxRef = useRef<HTMLDivElement>(null);

  // Whenever logs update, jump to the newest entry
  useEffect(() => {
    if (boxRef.current) {
      boxRef.current.scrollTop = boxRef.current.scrollHeight;
    }
  }, [logs.length]);
  // normally we do not want to put .length on an array in react deps:
  //
  // if the objects inside the array change but length doesn't change you want updates
  //
  // in this case, this is array of strings which once added do not change so this cuts
  // down on the possibility of unwanted runs

  const subagentLogCount = logs.filter((l) => l.startsWith('[subagent:')).length;
  const labelText =
    subagentLogCount > 0
      ? intl.formatMessage(i18n.activityCount, { count: subagentLogCount })
      : intl.formatMessage(i18n.logs);

  return (
    <ToolCallExpandable
      label={
        <span className="pl-4 py-1 font-sans text-sm flex items-center">
          <span>{labelText}</span>
          {working && (
            <div className="mx-2 inline-block">
              <span
                className="inline-block animate-spin rounded-full border-2 border-t-transparent border-current"
                style={{ width: 8, height: 8 }}
                role="status"
                aria-label={intl.formatMessage(i18n.loadingSpinner)}
              />
            </div>
          )}
        </span>
      }
      isStartExpanded={isStartExpanded}
    >
      <div
        ref={boxRef}
        className={`flex flex-col items-start space-y-2 overflow-y-auto p-4 ${working ? 'max-h-[4rem]' : 'max-h-[20rem]'}`}
      >
        {logs.map((log, i) => (
          <SubagentLogEntry key={i} log={log} />
        ))}
      </div>
    </ToolCallExpandable>
  );
}

const ProgressBar = ({ progress, total, message }: Omit<Progress, 'progressToken'>) => {
  const isDeterminate = typeof total === 'number';
  const percent = isDeterminate ? Math.min((progress / total!) * 100, 100) : 0;

  return (
    <div className="w-full space-y-2">
      {message && <div className="font-sans text-sm text-textSubtle">{message}</div>}

      <div className="w-full bg-background-subtle rounded-full h-4 overflow-hidden relative">
        {isDeterminate ? (
          <div
            className="bg-primary h-full transition-all duration-300"
            style={{ width: `${percent}%` }}
          />
        ) : (
          <div className="absolute inset-0 animate-indeterminate bg-primary" />
        )}
      </div>
    </div>
  );
};
