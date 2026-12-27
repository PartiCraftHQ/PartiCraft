import { Fragment, type ReactNode } from 'react';
import { Clock3 } from 'lucide-react';
import { Tooltip, TooltipContent, TooltipTrigger } from './ui/Tooltip';
import { defineMessages, useIntl } from '../i18n';
import { cn } from '../utils';
import type { MessageUsage } from '../types/message';
import {
  formatCost,
  formatDuration,
  formatTokenCount,
  formatTokensPerSecond,
  tokensPerSecond,
} from '../utils/usageFormatting';

const i18n = defineMessages({
  details: {
    id: 'messageUsageStats.details',
    defaultMessage: 'Message usage and timing',
  },
  tokensPerSecondUnit: {
    id: 'messageUsageStats.tokensPerSecondUnit',
    defaultMessage: 'tok/s',
  },
  tokenUnit: {
    id: 'messageUsageStats.tokenUnit',
    defaultMessage: 'tok',
  },
  input: {
    id: 'messageUsageStats.input',
    defaultMessage: 'Input',
  },
  cacheRead: {
    id: 'messageUsageStats.cacheRead',
    defaultMessage: 'cache read',
  },
  cacheWrite: {
    id: 'messageUsageStats.cacheWrite',
    defaultMessage: 'cache write',
  },
  uncachedInput: {
    id: 'messageUsageStats.uncachedInput',
    defaultMessage: 'uncached input',
  },
  cacheHitRate: {
    id: 'messageUsageStats.cacheHitRate',
    defaultMessage: '({percent}% of input)',
  },
  output: {
    id: 'messageUsageStats.output',
    defaultMessage: 'Output',
  },
  total: {
    id: 'messageUsageStats.total',
    defaultMessage: 'Total',
  },
  firstToken: {
    id: 'messageUsageStats.firstToken',
    defaultMessage: 'First token',
  },
  totalTime: {
    id: 'messageUsageStats.totalTime',
    defaultMessage: 'Total time',
  },
  speed: {
    id: 'messageUsageStats.speed',
    defaultMessage: 'Speed',
  },
  cost: {
    id: 'messageUsageStats.cost',
    defaultMessage: 'Cost',
  },
  compaction: {
    id: 'messageUsageStats.compaction',
    defaultMessage: 'Compaction',
  },
  requestTime: {
    id: 'messageUsageStats.requestTime',
    defaultMessage: 'Request time',
  },
  postContent: {
    id: 'messageUsageStats.postContent',
    defaultMessage: 'Streaming',
  },
  unknown: {
    id: 'messageUsageStats.unknown',
    defaultMessage: 'Unknown',
  },
});

function hasValue(value: number | null | undefined): value is number {
  return typeof value === 'number' && Number.isFinite(value) && value >= 0;
}

/** One label/value row of the tooltip's stats card. */
function StatRow({
  label,
  value,
  sub,
}: {
  label: string;
  value: ReactNode;
  /** Dimmer, indented breakdown row (e.g. cache read/write). */
  sub?: boolean;
}) {
  return (
    <div className={cn('flex items-baseline justify-between gap-8', sub && 'pl-3')}>
      <span className={cn('text-text-secondary', sub && 'text-text-tertiary')}>{label}</span>
      <span
        className={cn(
          'font-mono tabular-nums text-right',
          sub ? 'text-text-secondary' : 'text-text-primary'
        )}
      >
        {value}
      </span>
    </div>
  );
}

/**
 * Compact per-message usage chip with a tooltip breaking
 * down tokens, caching, timing, and cost. Renders nothing without data.
 */
export default function MessageUsageStats({ usage }: { usage: MessageUsage }) {
  const intl = useIntl();
  const {
    inputTokens,
    outputTokens,
    totalTokens,
    cacheReadTokens,
    cacheWriteTokens,
    cost,
    elapsedMs,
    timeToFirstTokenMs,
    isCompaction,
  } = usage;

  const tps = tokensPerSecond(outputTokens, elapsedMs);
  const postContentMs =
    hasValue(elapsedMs) && hasValue(timeToFirstTokenMs) && timeToFirstTokenMs <= elapsedMs
      ? elapsedMs - timeToFirstTokenMs
      : null;

  const chipSegments: ReactNode[] = [];
  if (hasValue(elapsedMs)) {
    chipSegments.push(<span key="timing">{formatDuration(elapsedMs)}</span>);
  }
  if (hasValue(totalTokens)) {
    chipSegments.push(
      <span key="tokens">
        {formatTokenCount(totalTokens)} {intl.formatMessage(i18n.tokenUnit)}
      </span>
    );
  }

  if (
    chipSegments.length === 0 &&
    [inputTokens, outputTokens, cacheReadTokens, cacheWriteTokens, cost, timeToFirstTokenMs].some(
      hasValue
    )
  ) {
    chipSegments.push(<Clock3 key="details" className="h-3 w-3" aria-hidden="true" />);
  }

  if (chipSegments.length === 0) {
    return null;
  }

  const hasTokensSection =
    hasValue(inputTokens) ||
    hasValue(outputTokens) ||
    hasValue(totalTokens) ||
    hasValue(cacheReadTokens) ||
    hasValue(cacheWriteTokens);

  const section = 'py-1.5 first:pt-0 last:pb-0 space-y-[3px]';

  return (
    <Tooltip>
      <TooltipTrigger asChild>
        <button
          type="button"
          aria-label={intl.formatMessage(i18n.details)}
          className="flex items-center gap-1 text-xs font-mono text-text-secondary hover:text-text-primary transition-colors cursor-default"
        >
          {chipSegments.map((segment, index) => (
            <Fragment key={index}>
              {index > 0 && <span className="text-text-tertiary">·</span>}
              {segment}
            </Fragment>
          ))}
        </button>
      </TooltipTrigger>
      <TooltipContent side="top" align="end" className="px-3.5 py-2.5 rounded-lg text-left">
        <div className="min-w-44 text-xs divide-y divide-border-primary">
          {hasTokensSection && (
            <div className={section}>
              {hasValue(inputTokens) && (
                <StatRow
                  label={intl.formatMessage(i18n.input)}
                  value={formatTokenCount(inputTokens)}
                />
              )}
              {hasValue(cacheReadTokens) && (
                <StatRow
                  sub
                  label={intl.formatMessage(i18n.cacheRead)}
                  value={
                    <>
                      {formatTokenCount(cacheReadTokens)}
                      {hasValue(inputTokens) && inputTokens > 0 && (
                        <span className="text-text-tertiary">
                          {' '}
                          {intl.formatMessage(i18n.cacheHitRate, {
                            percent: Math.round((cacheReadTokens / inputTokens) * 100),
                          })}
                        </span>
                      )}
                    </>
                  }
                />
              )}
              {hasValue(cacheReadTokens) && hasValue(inputTokens) && (
                <StatRow
                  sub
                  label={intl.formatMessage(i18n.uncachedInput)}
                  value={formatTokenCount(Math.max(0, inputTokens - cacheReadTokens))}
                />
              )}
              {hasValue(cacheWriteTokens) && (
                <StatRow
                  sub
                  label={intl.formatMessage(i18n.cacheWrite)}
                  value={formatTokenCount(cacheWriteTokens)}
                />
              )}
              {hasValue(outputTokens) && (
                <StatRow
                  label={intl.formatMessage(i18n.output)}
                  value={formatTokenCount(outputTokens)}
                />
              )}
              {hasValue(totalTokens) && (
                <StatRow
                  label={intl.formatMessage(i18n.total)}
                  value={formatTokenCount(totalTokens)}
                />
              )}
            </div>
          )}

          {
            <div className={section}>
              <StatRow
                label={intl.formatMessage(i18n.firstToken)}
                value={
                  hasValue(timeToFirstTokenMs)
                    ? formatDuration(timeToFirstTokenMs)
                    : intl.formatMessage(i18n.unknown)
                }
              />
              <StatRow
                label={intl.formatMessage(i18n.requestTime)}
                value={
                  hasValue(elapsedMs) ? formatDuration(elapsedMs) : intl.formatMessage(i18n.unknown)
                }
              />
              <StatRow
                label={intl.formatMessage(i18n.postContent)}
                value={
                  hasValue(postContentMs)
                    ? formatDuration(postContentMs)
                    : intl.formatMessage(i18n.unknown)
                }
              />
              {tps !== null && (
                <StatRow
                  label={intl.formatMessage(i18n.speed)}
                  value={`${formatTokensPerSecond(tps)} ${intl.formatMessage(i18n.tokensPerSecondUnit)}`}
                />
              )}
            </div>
          }

          {hasValue(cost) && (
            <div className={section}>
              <StatRow label={intl.formatMessage(i18n.cost)} value={formatCost(cost)} />
            </div>
          )}

          {isCompaction && (
            <div className={cn(section, 'text-amber-600 dark:text-amber-300/90')}>
              {intl.formatMessage(i18n.compaction)}
            </div>
          )}
        </div>
      </TooltipContent>
    </Tooltip>
  );
}
