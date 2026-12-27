import { ModelLabel, effortLabel } from './settings/models/ModelLabel';
import { getModelDisplayName } from './settings/models/predefinedModelsUtils';
import { getLocale } from '../i18n';
import { useLayoutEffect, useRef, type ReactNode } from 'react';
import type { Message, MessageUsage } from '../types/message';
import { getPendingToolConfirmationIds, getTextAndImageContent } from '../types/message';
import { formatMessageTimestamp } from '../utils/timeUtils';
import { formatTokenCount } from '../utils/usageFormatting';
import { useUiPreferences } from '../utils/uiPreferences';
import { AssistantMessageActions } from './AssistantMessageActions';

function finiteTokenCount(value: number | null | undefined): number | null {
  return typeof value === 'number' && Number.isFinite(value) && value >= 0 ? value : null;
}

export function summarizeTurnUsage(messages: Message[]): MessageUsage | null {
  const snapshots = messages
    .flatMap((m) => m.metadata.turnUsage ?? [])
    .flatMap((t) => t.usage ?? []);
  const usages = snapshots.length
    ? snapshots
    : messages
        .filter((message) => message.role === 'assistant' && message.metadata.usage)
        .map((message) => message.metadata.usage as MessageUsage);

  if (usages.length === 0) {
    return null;
  }

  let inputTokens = 0;
  let outputTokens = 0;
  let totalTokens = 0;
  let cacheReadTokens = 0;
  let cacheWriteTokens = 0;
  let hasInput = false;
  let hasOutput = false;
  let hasTotal = false;
  let hasCacheRead = false;
  let hasCacheWrite = false;

  for (const usage of usages) {
    const inp = finiteTokenCount(usage.inputTokens);
    const out = finiteTokenCount(usage.outputTokens);
    const tot = finiteTokenCount(usage.totalTokens);
    const cread = finiteTokenCount(usage.cacheReadTokens);
    const cwrite = finiteTokenCount(usage.cacheWriteTokens);
    if (inp !== null) {
      inputTokens += inp;
      hasInput = true;
    }
    if (out !== null) {
      outputTokens += out;
      hasOutput = true;
    }
    if (tot !== null) {
      totalTokens += tot;
      hasTotal = true;
    } else if (inp !== null || out !== null) {
      totalTokens += (inp ?? 0) + (out ?? 0);
      hasTotal = true;
    }
    if (cread !== null && cread > 0) {
      cacheReadTokens += cread;
      hasCacheRead = true;
    }
    if (cwrite !== null && cwrite > 0) {
      cacheWriteTokens += cwrite;
      hasCacheWrite = true;
    }
  }

  if (!hasTotal) {
    return null;
  }

  return {
    ...(hasInput ? { inputTokens } : {}),
    ...(hasOutput ? { outputTokens } : {}),
    totalTokens,
    ...(hasCacheRead ? { cacheReadTokens } : {}),
    ...(hasCacheWrite ? { cacheWriteTokens } : {}),
  };
}

function extractTurnModelName(messages: Message[]) {
  for (let i = messages.length - 1; i >= 0; i -= 1) {
    const msg = messages[i];
    if (msg.role !== 'assistant') continue;
    const inf = msg.metadata.inference;
    const name = inf?.resolvedModel || inf?.requestedModel;
    if (typeof name === 'string' && name.trim()) {
      return { name: getModelDisplayName(name), effort: inf?.thinkingEffort };
    }
  }
  return null;
}

function formatTurnDurationSeconds(
  startedAt: number | undefined,
  completedAt: number | undefined,
  messages: Message[]
): string | null {
  if (startedAt !== undefined && completedAt !== undefined && completedAt > startedAt) {
    const sec = (completedAt - startedAt) / 1000;
    return sec >= 60
      ? `${Math.floor(sec / 60)}m ${Math.round(sec % 60)} s`
      : `${sec >= 10 ? Math.round(sec) : sec.toFixed(1)} s`;
  }
  for (let i = messages.length - 1; i >= 0; i -= 1) {
    const elapsedMs = messages[i]?.metadata?.usage?.elapsedMs;
    if (typeof elapsedMs === 'number' && Number.isFinite(elapsedMs) && elapsedMs > 0) {
      const sec = elapsedMs / 1000;
      return sec >= 60
        ? `${Math.floor(sec / 60)}m ${Math.round(sec % 60)} s`
        : `${sec.toFixed(1)} s`;
    }
  }
  return null;
}

/** Restored decisions remain actionable even without a live streaming state. */
export function hasPendingTurnDecision(messages: Message[]): boolean {
  if (getPendingToolConfirmationIds(messages).size > 0) return true;
  const responses = new Set(
    messages.flatMap((message) =>
      message.content.flatMap((content) =>
        content.type === 'actionRequired' && content.data.actionType === 'elicitationResponse'
          ? [content.data.id]
          : []
      )
    )
  );
  return messages.some((message) =>
    message.content.some((content) => {
      if (content.type !== 'actionRequired' || content.data.actionType !== 'elicitation')
        return false;
      const data = content.data as typeof content.data & {
        isSubmitted?: boolean;
        isCancelled?: boolean;
      };
      return !data.isSubmitted && !data.isCancelled && !responses.has(data.id);
    })
  );
}

/** A visual turn does not merge message identities or replay any content. */
export function AssistantTurn({
  children,
  messages,
  sessionId,
  running,
  waiting,
  startedAt,
  completedAt,
  onRegenerate,
}: {
  children: ReactNode;
  messages: Message[];
  sessionId: string;
  running: boolean;
  waiting: boolean;
  startedAt?: number;
  completedAt?: number;
  onRegenerate?: () => void | Promise<void>;
}) {
  const { showTurnMetadata } = useUiPreferences();
  const container = useRef<HTMLDivElement | null>(null);
  const copyContent = useRef<HTMLDivElement | null>(null);
  const publicMessages = messages.filter((message) => {
    const content = getTextAndImageContent(message);
    return (
      message.role === 'assistant' &&
      message.metadata.userVisible &&
      (content.textContent.trim() || content.imagePaths.length)
    );
  });
  const source = publicMessages.at(-1);
  const finals = publicMessages.filter((message) => message.metadata.messageChannel === 'final');
  const legacy = publicMessages.filter((message) => !message.metadata.messageChannel);
  const copyMessages = source?.metadata.messageError
    ? [source]
    : finals.length
      ? finals
      : legacy.length
        ? legacy
        : source
          ? [source]
          : [];
  const text = copyMessages
    .map((message) => getTextAndImageContent(message).textContent)
    .filter((text) => text.trim())
    .join('\n\n');
  const turnUsage = summarizeTurnUsage(messages);
  const zh = getLocale().locale.startsWith('zh');
  const reported = turnUsage?.totalTokens;
  const turnModel = extractTurnModelName(messages);
  const turnDuration = formatTurnDurationSeconds(startedAt, completedAt, messages);
  const metadataParts = [
    turnDuration,
    reported != null
      ? `${zh ? '消耗 ' : ''}${formatTokenCount(reported)} tokens`
      : null,
  ].filter((part): part is string => Boolean(part));
  const turnMetadataSummary = [
    turnModel && [turnModel.name, effortLabel(turnModel.effort)].filter(Boolean).join(' '),
    ...metadataParts,
  ].filter(Boolean).join(' · ');

  const copyRenderedSource =
    copyMessages.length === 1 && copyMessages[0] === source && !source?.metadata.messageError;
  useLayoutEffect(() => {
    const row = [...(container.current?.querySelectorAll('[data-message-id]') ?? [])].find(
      (element) => element.getAttribute('data-message-id') === source?.id
    );
    // An unopened diagnostic is still copied in full as plain text.
    copyContent.current = copyRenderedSource
      ? (row?.querySelector<HTMLDivElement>('[data-assistant-body]') ?? null)
      : null;
  }, [source, text, copyRenderedSource]);
  return (
    <div
      ref={container}
      className="group/turn pc-turn my-2 w-full min-w-0"
      data-testid="assistant-turn"
      data-running={running}
    >
      <div className="space-y-2">{children}</div>
      {!running && !waiting && (source || showTurnMetadata) && (
        <div
          className="group/turn-footer flex min-h-8 items-center justify-between gap-3 pt-1"
          data-testid="assistant-turn-footer"
        >
          {source && (
            <div className="opacity-0 transition-opacity group-hover/turn:opacity-100 group-hover/turn-footer:opacity-100 focus-within:opacity-100">
              <AssistantMessageActions
                sessionId={sessionId}
                messageId={source.id}
                text={text}
                contentRef={copyContent}
                timestamp={formatMessageTimestamp(
                  completedAt !== undefined ? completedAt / 1000 : source.created
                )}
                usage={turnUsage}
                showMetadata={showTurnMetadata}
                onRegenerate={onRegenerate}
                iconOnly
              />
            </div>
          )}
          {showTurnMetadata && turnMetadataSummary && (
            <span
              title={turnMetadataSummary}
              data-testid="assistant-turn-metadata"
              className="ml-auto truncate tabular-nums text-xs leading-[1.45] text-text-secondary select-none"
            >
              {turnModel && <ModelLabel {...turnModel} />}
              {turnModel && metadataParts.length > 0 && ' · '}
              {metadataParts.join(' · ')}
            </span>
          )}
        </div>
      )}
    </div>
  );
}
