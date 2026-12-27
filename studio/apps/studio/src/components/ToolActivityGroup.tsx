import {
  Children,
  isValidElement,
  useEffect,
  useId,
  useLayoutEffect,
  useRef,
  useState,
  type ReactNode,
} from 'react';
import { ChevronRight } from 'lucide-react';
import { defineMessages, useIntl } from '../i18n';
import { WorkElapsed } from './WorkElapsed';
import type { PromptActivity } from '../types/chatActivity';
import { ModelActivityNotice } from './ModelActivityNotice';
import { cn, hasRunningEllipsis } from '../utils';
import { useUiPreferences } from '../utils/uiPreferences';

import { WorkIcon, type WorkSymbol } from './ToolActivityMarker';
import MarkdownContent from './MarkdownContent';
import './workActivity.css';

const historyPageSize = 12;
const i18n = defineMessages({
  history: { id: 'workActivity.history', defaultMessage: 'Work history' },
  earlier: { id: 'workActivity.earlier', defaultMessage: 'Show earlier entries' },
  inProgress: { id: 'workActivity.inProgress', defaultMessage: 'Let me think' },
  working: { id: 'mpm.activity.working', defaultMessage: 'Working…' },
  earlierFailures: {
    id: 'workActivity.earlierFailures',
    defaultMessage: 'Show earlier failures ({count})',
  },
  errors: {
    id: 'workActivity.errors',
    defaultMessage: '{count} failed actions · Expand for details',
  },
  incomplete: {
    id: 'workActivity.incomplete',
    defaultMessage: '{count} actions have no confirmed result',
  },
  waiting: { id: 'workActivity.waiting', defaultMessage: 'Waiting for your input' },
});

/** Live public summary and work history have separate disclosures. Technical output is mounted only
 * when requested; decisions and application interactions remain outside it. */
export function ToolActivityGroup({
  failureCounts = [],
  errorCount = failureCounts.reduce((total, count) => total + count, 0),
  symbol,
  running,
  activeToolRunning = false,
  children,
  attachments,
  status,
  incompleteCount = 0,
  waiting = false,
  interactive,
  startedAt,
  completedAt,
  receipts,
  messageIds,
  completedNormally = true,
  fullWidth = false,
  modelActivity,
}: {
  count?: number;
  symbol?: WorkSymbol;
  running: boolean;
  activeToolRunning?: boolean;
  children: ReactNode;
  attachments: ReactNode;
  status?: string;
  /** Unrecovered actions per timeline row, including zeros for progress and notices. */
  failureCounts?: number[];
  errorCount?: number;
  incompleteCount?: number;
  waiting?: boolean;
  interactive?: ReactNode;
  startedAt?: number;
  completedAt?: number;
  receipts?: ReactNode;
  messageIds?: string[];
  completedNormally?: boolean;
  fullWidth?: boolean;
  modelActivity?: PromptActivity;
}) {
  const intl = useIntl();
  const { toolCollapseMode } = useUiPreferences();
  const [expanded, setExpanded] = useState(() => {
    if (toolCollapseMode === 'expanded') return true;
    if (toolCollapseMode === 'collapsed') return false;
    return running;
  });
  const [summaryOpen, setSummaryOpen] = useState(toolCollapseMode !== 'collapsed');
  const [limit, setLimit] = useState(historyPageSize);
  const [pinned, setPinned] = useState<string | null>(null);
  const [revealed, setRevealed] = useState<Set<string>>(() => new Set());
  const history = useRef<HTMLDivElement>(null);
  const focusRow = useRef<number | null>(null);
  useLayoutEffect(() => {
    if (focusRow.current === null) return;
    history.current?.children[focusRow.current]?.querySelector<HTMLButtonElement>('button')?.focus();
    focusRow.current = null;
  }, [revealed]);
  const group = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const element = group.current;
    const reveal = () => {
      userToggledRef.current = true;
      setExpanded(true);
      setLimit(Infinity);
    };
    element?.addEventListener('reveal-work-history', reveal);
    return () => element?.removeEventListener('reveal-work-history', reveal);
  }, []);
  const summaryId = useId();
  const userToggledRef = useRef(false);
  const prevRunningRef = useRef(running);
  const prevModeRef = useRef(toolCollapseMode);
  const recordId = useId();

  useEffect(() => {
    if (prevModeRef.current !== toolCollapseMode) {
      prevModeRef.current = toolCollapseMode;
      setSummaryOpen(toolCollapseMode !== 'collapsed');
      userToggledRef.current = false;
      setExpanded(
        toolCollapseMode === 'expanded' ? true : toolCollapseMode === 'collapsed' ? false : running
      );
    }
  }, [toolCollapseMode, running]);

  useEffect(() => {
    const wasRunning = prevRunningRef.current;
    prevRunningRef.current = running;

    if (userToggledRef.current) return;
    if (running && !wasRunning) {
      if (toolCollapseMode !== 'collapsed') {
        setExpanded(true);
      }
      return;
    }

    if (!running && completedNormally && !waiting) {
      if (toolCollapseMode === 'auto_collapse_done' && wasRunning) {
        setExpanded(false);
      } else if (toolCollapseMode === 'collapsed') {
        setExpanded(false);
      }
    }
  }, [running, completedNormally, waiting, toolCollapseMode]);
  const thinking = running && !waiting && modelActivity?.phase === 'thinking';
  const summary = thinking ? modelActivity.thinkingSummary : undefined;
  const steps = [...(summary?.steps ?? [])];
  if (summary?.current && steps.at(-1) !== summary.current) steps.push(summary.current);
  const rows = Children.toArray(children);
  // Keep an inspected row mounted as later streaming entries arrive.
  const pinnedIndex = pinned
    ? rows.findIndex((row) => isValidElement(row) && row.key === pinned)
    : -1;
  const first = Math.max(
    0,
    Math.min(rows.length - limit, pinnedIndex < 0 ? rows.length : pinnedIndex)
  );
  // Earlier failures share the same keyed list as the normal page so paging or
  // searching never duplicates a record or remounts an open detail.
  const hidden: { key: string; offset: number }[] = [];
  const earlier: ReactNode[] = [];
  let hiddenCount = 0;
  let lastHidden = -1;
  for (let index = 0; index < first; index++) {
    const row = rows[index];
    if (failureCounts[index] && isValidElement(row) && row.key !== null) {
      if (revealed.has(row.key)) {
        earlier.push(row);
        continue;
      }
      hidden.push({ key: row.key, offset: earlier.length });
      hiddenCount += failureCounts[index];
    }
    lastHidden = index;
  }
  const separateThought = thinking && rows.length > 0;
  const hasDetails = rows.length > 0 || (!separateThought && steps.length > 0);
  const finished =
    !running &&
    !waiting &&
    !errorCount &&
    !incompleteCount &&
    completedNormally;
  const label = waiting
    ? intl.formatMessage(i18n.waiting)
    : separateThought
      ? intl.formatMessage(i18n.history)
      : running
        ? status || intl.formatMessage(i18n.working)
        : intl.formatMessage(i18n.history);
  const icon = waiting
    ? 'ask'
    : separateThought
      ? 'work'
      : thinking
        ? 'think'
        : running
          ? (symbol ?? 'work')
          : errorCount
            ? 'alert'
            : incompleteCount
              ? 'pause'
              : finished
                ? 'done'
                : 'work';
  const summaryList = steps.length > 0 && (
    <ol
      id={summaryId}
      data-testid="thinking-summary"
      aria-live="polite"
      className="pc-work-summary text-text-primary"
    >
      {steps.map((step, index) => (
        <li key={index}>
          <MarkdownContent
            content={step}
            showImages={false}
            className="text-[max(12.5px,calc(var(--pc-chat-font-size,14px)*0.91))] leading-[1.62] text-text-primary [&_p]:my-0 [&_p]:leading-[1.62]"
          />
        </li>
      ))}
    </ol>
  );
  const action = (text: string) => (
    <span data-testid="work-current-action" aria-live={running ? 'polite' : undefined}>
      <span
        className={cn(
          running && !waiting && (activeToolRunning || hasRunningEllipsis(text)) && 'pc-text-shimmer'
        )}
      >
        {text}
      </span>
    </span>
  );
  const arrow = (open: boolean) => (
    <ChevronRight
      aria-hidden="true"
      className={cn(
        'size-3.5 shrink-0 text-text-secondary transition-transform',
        open && 'rotate-90'
      )}
    />
  );
  return (
    <div
      ref={group}
      className="my-2 w-full min-w-0"
      data-testid="tool-activity-group"
      data-running={running}
      data-history-anchor={messageIds?.at(-1)}
      data-message-ids={JSON.stringify(messageIds)}
    >
      <div className={cn('pc-work min-w-0', fullWidth ? 'w-full' : 'w-[90%]')}>
        {separateThought && (
          <div data-testid="work-live-stage" className="mb-2">
            <button
              type="button"
              className="pc-work-heading"
              disabled={!summaryList}
              aria-expanded={summaryList ? summaryOpen : undefined}
              aria-controls={summaryList && summaryOpen ? summaryId : undefined}
              onClick={() => setSummaryOpen(!summaryOpen)}
            >
              <WorkIcon name="think" size={18} />
              <span className="pc-work-line">
                {action(status || intl.formatMessage(i18n.working))}
                {summaryList && arrow(summaryOpen)}
              </span>
            </button>
            {summaryOpen && summaryList}
          </div>
        )}
        <button
          type="button"
          className="pc-work-heading"
          disabled={!hasDetails}
          aria-expanded={hasDetails ? expanded : undefined}
          aria-controls={expanded && hasDetails ? recordId : undefined}
          aria-label={label}
          onClick={() => {
            userToggledRef.current = true;
            setExpanded(!expanded);
          }}
        >
          <WorkIcon name={icon} size={18} />
          <span className="pc-work-line">
            {separateThought ? label : action(label)}
            <WorkElapsed startedAt={startedAt} completedAt={completedAt} running={running} />
            <span className="pc-work-fold text-text-secondary tabular-nums">
              {hasDetails && arrow(expanded)}
            </span>
          </span>
        </button>
        {running && !waiting && modelActivity && <ModelActivityNotice activity={modelActivity} />}
        {!running && incompleteCount > 0 && (
          <div role="status" className="pc-work-note text-xs text-text-secondary">
            {intl.formatMessage(i18n.incomplete, { count: incompleteCount })}
          </div>
        )}
        {expanded && hasDetails && (
          <div
            id={recordId}
            data-testid="work-record"
            className="pc-chat-meta [&_p]:my-1 [&_ul]:my-1 [&_ol]:my-1"
          >
            {!separateThought && summaryList}
            {lastHidden >= 0 && (
              <button
                type="button"
                className="pc-work-more text-xs text-text-secondary hover:underline"
                onClick={() => setLimit(rows.length - lastHidden - 1 + historyPageSize)}
              >
                {intl.formatMessage(i18n.earlier)}
              </button>
            )}
            {hidden.length > 0 && (
              <button
                type="button"
                className="pc-work-more text-xs text-text-secondary hover:underline"
                onClick={() => {
                  userToggledRef.current = true;
                  const page = hidden.slice(-historyPageSize);
                  const next = new Set(revealed);
                  for (const { key } of page) next.add(key);
                  focusRow.current = page[0].offset;
                  setRevealed(next);
                }}
              >
                {intl.formatMessage(i18n.earlierFailures, {
                  count: hiddenCount,
                })}
              </button>
            )}
            <div
              ref={history}
              className="pc-work-history"
              onClickCapture={() => {
                const entry = rows[first];
                if (isValidElement(entry)) setPinned(entry.key);
              }}
            >
              {earlier.concat(rows.slice(first))}
            </div>
            {running && attachments}
          </div>
        )}
      </div>
      {!running && attachments}
      {receipts}
      {interactive}
    </div>
  );
}
