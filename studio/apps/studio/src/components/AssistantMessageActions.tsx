import { useEffect, useRef, useState, type ReactNode } from 'react';
import { Check, FileText, GitBranch, RotateCcw } from 'lucide-react';
import { defineMessages, useIntl } from '../i18n';
import { acpForkSession } from '../acp/sessions';
import { AppEvents } from '../constants/events';
import type { MessageUsage } from '../types/message';
import { formatTokenCount } from '../utils/usageFormatting';
import { stripMarkdownToPlainText } from '../utils/stripMarkdown';
import { useUiPreferences } from '../utils/uiPreferences';
import MessageCopyLink from './MessageCopyLink';
import { HintTooltip } from './ui/Tooltip';

const i18n = defineMessages({
  branch: { id: 'assistantActions.branch', defaultMessage: 'Branch from here' },
  branching: { id: 'assistantActions.branching', defaultMessage: 'Creating branch…' },
  failed: { id: 'assistantActions.failed', defaultMessage: 'Could not create branch. {detail}' },
  copyPlainText: { id: 'assistantActions.copyPlainText', defaultMessage: 'Copy plain text' },
  copiedPlainText: { id: 'assistantActions.copiedPlainText', defaultMessage: 'Plain text copied' },
  regenerate: { id: 'assistantActions.regenerate', defaultMessage: 'Regenerate' },
  input: { id: 'messageUsageStats.input', defaultMessage: 'Input' },
  output: { id: 'messageUsageStats.output', defaultMessage: 'Output' },
  total: { id: 'messageUsageStats.total', defaultMessage: 'Total' },
  cacheRead: { id: 'messageUsageStats.cacheRead', defaultMessage: 'cache read' },
});

function finiteTokenCount(value: number | null | undefined): number | null {
  return typeof value === 'number' && Number.isFinite(value) && value >= 0 ? value : null;
}

export function AssistantMessageActions({
  sessionId,
  messageId,
  text,
  contentRef,
  timestamp,
  elapsed,
  usage,
  iconOnly = false,
  showMetadata,
  onRegenerate,
}: {
  sessionId: string;
  messageId?: string | null;
  text: string;
  contentRef: React.RefObject<HTMLDivElement | null>;
  timestamp?: string;
  elapsed?: ReactNode;
  usage?: MessageUsage | null;
  iconOnly?: boolean;
  showMetadata?: boolean;
  onRegenerate?: () => void | Promise<void>;
}) {
  const intl = useIntl();
  const prefs = useUiPreferences();
  const effectiveShowMetadata = showMetadata ?? prefs.showTurnMetadata;
  const [branching, setBranching] = useState(false);
  const [copiedPlain, setCopiedPlain] = useState(false);
  const [error, setError] = useState('');
  const pending = useRef(false);
  const plainTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);

  useEffect(() => {
    return () => {
      if (plainTimerRef.current !== null) {
        clearTimeout(plainTimerRef.current);
      }
    };
  }, []);

  const inputTokens = finiteTokenCount(usage?.inputTokens);
  const outputTokens = finiteTokenCount(usage?.outputTokens);
  const cacheReadTokens = finiteTokenCount(usage?.cacheReadTokens);
  const rawTotalTokens = finiteTokenCount(usage?.totalTokens);
  const totalTokens =
    rawTotalTokens !== null && rawTotalTokens > 0
      ? rawTotalTokens
      : inputTokens !== null || outputTokens !== null
        ? (inputTokens ?? 0) + (outputTokens ?? 0) > 0
          ? (inputTokens ?? 0) + (outputTokens ?? 0)
          : null
        : null;
  const tokenBreakdownParts: string[] = [];
  if (inputTokens !== null) {
    tokenBreakdownParts.push(
      `${intl.formatMessage(i18n.input)} ${intl.formatNumber(inputTokens)}`
    );
  }
  if (outputTokens !== null) {
    tokenBreakdownParts.push(
      `${intl.formatMessage(i18n.output)} ${intl.formatNumber(outputTokens)}`
    );
  }
  if (cacheReadTokens !== null && cacheReadTokens > 0) {
    tokenBreakdownParts.push(
      `${intl.formatMessage(i18n.cacheRead)} ${intl.formatNumber(cacheReadTokens)}`
    );
  }
  if (totalTokens !== null) {
    tokenBreakdownParts.push(
      `${intl.formatMessage(i18n.total)} ${intl.formatNumber(totalTokens)} tokens`
    );
  }
  const tokenTooltip = tokenBreakdownParts.join(' · ');

  const handleCopyPlainText = async () => {
    const plain = stripMarkdownToPlainText(text);
    if (!plain) return;
    try {
      await navigator.clipboard.writeText(plain);
      setCopiedPlain(true);
      if (plainTimerRef.current !== null) clearTimeout(plainTimerRef.current);
      plainTimerRef.current = setTimeout(() => {
        setCopiedPlain(false);
        plainTimerRef.current = null;
      }, 2000);
    } catch (cause) {
      console.error('Failed to copy plain text:', cause);
    }
  };

  const branch = async () => {
    if (!messageId || pending.current) return;
    pending.current = true;
    setBranching(true);
    setError('');
    try {
      const newSessionId = await acpForkSession(sessionId, undefined, messageId);
      window.dispatchEvent(
        new CustomEvent(AppEvents.SESSION_FORKED, {
          detail: {
            sourceSessionId: sessionId,
            newSessionId,
            shouldStartAgent: false,
            editedMessage: '',
            editedImages: [],
          },
        })
      );
    } catch (cause) {
      setError(
        intl.formatMessage(i18n.failed, {
          detail: cause instanceof Error ? cause.message : String(cause),
        })
      );
    } finally {
      pending.current = false;
      setBranching(false);
    }
  };

  const showTokens = effectiveShowMetadata && totalTokens !== null;

  return (
    <div
      className={`flex flex-wrap items-center ${iconOnly ? 'gap-1' : 'mt-2 gap-3'}`}
      data-testid="assistant-message-actions"
      data-source-message-id={messageId}
    >
      {timestamp && (
        <time
          className={`${showTokens ? 'mr-0' : 'mr-2'} text-xs tabular-nums text-text-secondary`}
          data-testid="assistant-reply-time"
        >
          {elapsed}
          {timestamp}
        </time>
      )}
      {showTokens && (
        <HintTooltip content={tokenTooltip} side="top">
          <span
            className="mr-2 inline-flex items-center gap-1 text-xs tabular-nums text-text-secondary"
            data-testid="assistant-reply-tokens"
            aria-label={tokenTooltip}
          >
            {timestamp && (
              <span aria-hidden="true" className="text-text-tertiary">
                ·
              </span>
            )}
            <span>{`${formatTokenCount(totalTokens)} tokens`}</span>
          </span>
        </HintTooltip>
      )}
      {text.trim() && <MessageCopyLink text={text} contentRef={contentRef} iconOnly={iconOnly} />}
      {text.trim() && (
        <HintTooltip
          content={intl.formatMessage(copiedPlain ? i18n.copiedPlainText : i18n.copyPlainText)}
          side="top"
        >
          <button
            type="button"
            data-testid="copy-plain-text-btn"
            className={`inline-flex items-center gap-1 text-xs text-text-secondary hover:text-text-primary focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-border-primary ${iconOnly ? 'h-7 w-7 justify-center rounded-md hover:bg-background-secondary' : ''}`}
            aria-label={intl.formatMessage(
              copiedPlain ? i18n.copiedPlainText : i18n.copyPlainText
            )}
            onClick={() => void handleCopyPlainText()}
          >
            {copiedPlain ? <Check className="h-3 w-3" aria-hidden="true" /> : <FileText className="h-3 w-3" />}
            {!iconOnly &&
              intl.formatMessage(copiedPlain ? i18n.copiedPlainText : i18n.copyPlainText)}
          </button>
        </HintTooltip>
      )}
      {onRegenerate && (
        <HintTooltip content={intl.formatMessage(i18n.regenerate)} side="top">
          <button
            type="button"
            data-testid="regenerate-turn-btn"
            className={`inline-flex items-center gap-1 text-xs text-text-secondary hover:text-text-primary focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-border-primary ${iconOnly ? 'h-7 w-7 justify-center rounded-md hover:bg-background-secondary' : ''}`}
            aria-label={intl.formatMessage(i18n.regenerate)}
            onClick={() => void onRegenerate()}
          >
            <RotateCcw className="h-3 w-3" />
            {!iconOnly && intl.formatMessage(i18n.regenerate)}
          </button>
        </HintTooltip>
      )}
      {messageId && (
        <HintTooltip content={intl.formatMessage(branching ? i18n.branching : i18n.branch)} side="top">
          <button
            type="button"
            className={`inline-flex items-center gap-1 text-xs text-text-secondary hover:text-text-primary disabled:opacity-50 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-border-primary ${iconOnly ? 'h-7 w-7 justify-center rounded-md hover:bg-background-secondary' : ''}`}
            aria-label={intl.formatMessage(branching ? i18n.branching : i18n.branch)}
            onClick={() => void branch()}
            disabled={branching}
          >
            <GitBranch className="h-3 w-3" />
            {!iconOnly && intl.formatMessage(branching ? i18n.branching : i18n.branch)}
          </button>
        </HintTooltip>
      )}
      {error && (
        <span role="alert" className="text-xs text-red-600">
          {error}
        </span>
      )}
    </div>
  );
}
