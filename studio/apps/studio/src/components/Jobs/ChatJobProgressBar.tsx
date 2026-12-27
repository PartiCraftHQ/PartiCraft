import { useCallback, useEffect, useMemo, useRef, useState, type MouseEvent } from 'react';
import { Activity, CheckCircle2, Clock, PauseCircle, X, XCircle } from 'lucide-react';
import { useIntl } from '../../i18n';
import { jobMessages as m } from '../../jobs/messages';
import { parseJobLink, type ManagedJob } from '../../jobs/types';
import { isEquilibrating, progressPercent } from '../../jobs/progress';
import { newerJob } from '../../jobs/lifecycle';
import { useJobUpdates } from '../../jobs/useJobUpdates';

const POLL_INTERVAL_MS = 2500;
const MAX_TRANSIENT_BACKOFF_MS = 30_000;
const MAX_CONSECUTIVE_DETAIL_MISSES = 2;
const TERMINAL_STATUSES = new Set(['completed', 'succeeded', 'failed', 'cancelled', 'interrupted']);
const TRANSIENT_JOB_DETAIL_ERROR_RE =
  /fetch failed|ECONNREFUSED|ECONNRESET|ETIMEDOUT|EPIPE|UND_ERR_|socket hang up|timeout|AbortError|timed out|请求超时|计算服务尚未完成端口初始化|正在重连|暂未就绪|尚未初始化|DEVICE_BUSY|\bHTTP 50[234]\b/i;

export function isTransientJobDetailError(error: unknown): boolean {
  const raw = error instanceof Error ? error.message : String(error ?? '');
  if (TRANSIENT_JOB_DETAIL_ERROR_RE.test(raw)) return true;
  const cause = error instanceof Error ? (error as { cause?: unknown }).cause : undefined;
  if (cause) {
    const causeText = cause instanceof Error ? cause.message : String(cause);
    if (TRANSIENT_JOB_DETAIL_ERROR_RE.test(causeText)) return true;
  }
  return false;
}

function formatInlinePercent(percent: number | undefined, isDone: boolean): string {
  if (isDone || percent === 100) return '100%';
  if (percent === undefined || percent <= 0) return '0%';
  if (percent < 0.1) return `${percent.toFixed(2)}%`;
  return `${percent.toFixed(1)}%`;
}

export function ComposerJobProgressDock({ links }: { links: readonly string[] }) {
  const [settled, setSettled] = useState<Record<string, boolean>>({});
  const [dismissed, setDismissed] = useState<string>();
  const report = useCallback((link: string, value: boolean) => {
    setSettled(prev => !!prev[link] === value ? prev : { ...prev, [link]: value });
  }, []);
  const latest = links.every(link => settled[link]) ? links.at(-1) : undefined;
  return links.map(link => (
    <ChatJobProgressBar
      key={link}
      link={link}
      onSettledChange={report}
      onDismiss={link === latest && link !== dismissed ? () => setDismissed(link) : undefined}
    />
  ));
}

export function ChatJobProgressBar({ link, onSettledChange, onDismiss }: {
  link: string;
  onSettledChange?: (link: string, settled: boolean) => void;
  onDismiss?: () => void;
}) {
  const intl = useIntl();
  const jobRef = useMemo(() => parseJobLink(link), [link]);
  const update = useJobUpdates();
  const [job, setJob] = useState<ManagedJob | null>(null);
  const [pollExhausted, setPollExhausted] = useState(false);
  const [recoveryTick, setRecoveryTick] = useState(0);
  const jobStateRef = useRef<ManagedJob | null>(null);
  const consecutiveMissesRef = useRef(0);
  const transientFailuresRef = useRef(0);
  const prevMonitorRef = useRef({
    connected: update.connected,
    active_count: update.active_count,
  });
  jobStateRef.current = job;

  // Reset cached job when link identity changes.
  useEffect(() => {
    setJob(null);
    setPollExhausted(false);
    jobStateRef.current = null;
    consecutiveMissesRef.current = 0;
    transientFailuresRef.current = 0;
    prevMonitorRef.current = {
      connected: update.connected,
      active_count: update.active_count,
    };
  }, [link]);

  // Apply completed job updates pushed by the background monitor immediately.
  useEffect(() => {
    if (!jobRef) return;
    const matched = update.completed.find(
      (item) => item.job_id === jobRef.job_id && item.backend === jobRef.backend
    );
    if (matched) {
      consecutiveMissesRef.current = 0;
      transientFailuresRef.current = 0;
      setPollExhausted(false);
      setJob((prev) => newerJob(prev, matched));
    }
  }, [jobRef, update.completed]);

  const isTerminal = job != null && TERMINAL_STATUSES.has(job.status);

  // Self-heal when the background monitor reconnects or active job count changes.
  useEffect(() => {
    const prev = prevMonitorRef.current;
    const reconnected = !prev.connected && update.connected;
    const activeChanged = prev.active_count !== update.active_count;
    prevMonitorRef.current = {
      connected: update.connected,
      active_count: update.active_count,
    };
    if (!isTerminal && (reconnected || activeChanged)) {
      consecutiveMissesRef.current = 0;
      transientFailuresRef.current = 0;
      setPollExhausted(false);
      setRecoveryTick((tick) => tick + 1);
    }
  }, [isTerminal, update.connected, update.active_count]);

  // Initial fetch on mount and reactive refresh while active;
  // stops permanently once terminal or after 2 consecutive deterministic not-found queries,
  // while backing off exponentially across transient connection / busy errors.
  useEffect(() => {
    if (!jobRef || isTerminal || pollExhausted) return;
    const detailFn = window.electron?.jobs?.detail;
    if (typeof detailFn !== 'function') return;

    let disposed = false;
    let inFlight = false;
    let timer: number | undefined;

    const stopTimer = () => {
      if (timer !== undefined) {
        window.clearTimeout(timer);
        timer = undefined;
      }
    };

    const nextPollDelayMs = () => {
      const failures = transientFailuresRef.current;
      if (failures <= 0) return POLL_INTERVAL_MS;
      return Math.min(
        MAX_TRANSIENT_BACKOFF_MS,
        POLL_INTERVAL_MS * 2 ** Math.min(4, failures - 1)
      );
    };

    const scheduleNext = (delayMs: number) => {
      stopTimer();
      if (disposed) return;
      if (
        (jobStateRef.current && TERMINAL_STATUSES.has(jobStateRef.current.status)) ||
        consecutiveMissesRef.current >= MAX_CONSECUTIVE_DETAIL_MISSES
      ) {
        return;
      }
      timer = window.setTimeout(() => {
        timer = undefined;
        if (disposed) return;
        if (document.hidden) {
          scheduleNext(nextPollDelayMs());
          return;
        }
        void fetchDetail();
      }, delayMs);
    };

    const recordMiss = () => {
      consecutiveMissesRef.current += 1;
      if (consecutiveMissesRef.current >= MAX_CONSECUTIVE_DETAIL_MISSES) {
        stopTimer();
        if (!disposed) {
          setPollExhausted(true);
        }
      }
    };

    const fetchDetail = async () => {
      if (disposed || inFlight) return;
      if (jobStateRef.current && TERMINAL_STATUSES.has(jobStateRef.current.status)) {
        stopTimer();
        return;
      }
      if (consecutiveMissesRef.current >= MAX_CONSECUTIVE_DETAIL_MISSES) {
        stopTimer();
        return;
      }
      inFlight = true;
      try {
        const snapshot = await detailFn(jobRef);
        if (disposed) return;
        if (snapshot && snapshot.job_id === jobRef.job_id) {
          consecutiveMissesRef.current = 0;
          transientFailuresRef.current = 0;
          setJob((prev) => newerJob(prev, snapshot));
          if (TERMINAL_STATUSES.has(snapshot.status)) {
            stopTimer();
            return;
          }
        } else {
          recordMiss();
        }
      } catch (error) {
        if (!disposed) {
          if (isTransientJobDetailError(error)) {
            transientFailuresRef.current += 1;
          } else {
            recordMiss();
          }
        }
      } finally {
        inFlight = false;
      }
      if (!disposed) {
        scheduleNext(nextPollDelayMs());
      }
    };

    void fetchDetail();

    return () => {
      disposed = true;
      stopTimer();
    };
  }, [jobRef, isTerminal, pollExhausted, recoveryTick]);

  const settled = isTerminal || pollExhausted;
  useEffect(() => onSettledChange?.(link, settled), [link, settled, onSettledChange]);

  if (!jobRef || !job || pollExhausted) return null;
  if (isTerminal && onSettledChange && !onDismiss) return null;

  const status = job.status;
  const isDone = status === 'completed' || status === 'succeeded';
  const isFailed = status === 'failed';
  const isCancelled = status === 'cancelled' || status === 'interrupted';
  const isPaused = status === 'paused' || status === 'pause_requested';

  const percent = progressPercent(job);
  const percentText = formatInlinePercent(percent, isDone);
  const isZh = intl.locale.toLowerCase().startsWith('zh');

  const statusLabel = (() => {
    if (isDone) return intl.formatMessage(m.completed);
    if (status === 'paused') return isZh ? '已暂停' : 'Paused';
    if (status === 'pause_requested') return isZh ? '暂停中' : 'Pausing';
    if (isEquilibrating(job)) return intl.formatMessage(m.equilibratingShort);
    if (status in m) return intl.formatMessage(m[status as keyof typeof m]);
    return intl.formatMessage(m.running);
  })();

  const Icon = isDone
    ? CheckCircle2
    : isFailed
      ? XCircle
      : isPaused
        ? PauseCircle
        : status === 'queued' || status === 'preparing'
          ? Clock
          : Activity;

  const iconTone = isDone
    ? 'text-text-success'
    : isFailed
      ? 'text-text-danger'
      : isCancelled
        ? 'text-text-tertiary'
        : isPaused
          ? 'text-text-warning'
          : 'text-accent-strong';

  const barTone = isFailed
    ? 'bg-text-danger'
    : isCancelled
      ? 'bg-text-tertiary/70'
      : isPaused
        ? 'bg-text-warning'
        : 'bg-accent';

  const handleOpenDetails = (event: MouseEvent) => {
    event.preventDefault();
    event.stopPropagation();
    window.sessionStorage.setItem('tianix.jobs.return', window.location.hash.slice(1) || '/');
    window.location.hash = `/jobs?backend=${jobRef.backend}&job=${jobRef.job_id}`;
  };

  const details = (
    <a
      href={link}
      onClick={handleOpenDetails}
      data-testid="chat-job-progress"
      data-job-status={status}
      aria-label={`${job.title || intl.formatMessage(m.details)} · ${statusLabel} ${percentText}`}
      className="flex min-w-0 flex-1 items-center gap-3 !no-underline"
    >
      <span className="inline-flex shrink-0 items-center gap-1.5 font-medium text-text-primary">
        <Icon className={`size-3.5 shrink-0 ${iconTone}`} strokeWidth={1.75} aria-hidden="true" />
        {statusLabel}
      </span>
      <span className="min-w-0 flex-1 truncate text-text-secondary">{job.title}</span>
      <div
        role="progressbar"
        aria-label={statusLabel}
        aria-valuemin={0}
        aria-valuemax={100}
        aria-valuenow={percent}
        aria-valuetext={percentText}
        className="h-1.5 w-28 shrink-0 overflow-hidden rounded-full bg-background-tertiary sm:w-36"
      >
        <div
          className={`h-full rounded-full transition-[width] duration-300 ${barTone}`}
          style={{ width: `${percent ?? 0}%` }}
        />
      </div>
      <span className="w-11 shrink-0 text-right font-mono text-xs font-medium tabular-nums text-text-primary">
        {percentText}
      </span>
    </a>
  );
  return (
    <div className="mb-2 flex w-full items-center gap-3 rounded-2xl bg-background-secondary/85 px-3.5 py-2 text-xs shadow-[var(--shadow-hairline)] backdrop-blur-md transition-colors hover:bg-background-secondary">
      {details}
      {isTerminal && onDismiss && (
        <button type="button" aria-label={intl.formatMessage(m.close)} onClick={onDismiss}
          className="-m-1 shrink-0 rounded-full p-1 text-text-secondary hover:text-text-primary">
          <X className="size-3.5" aria-hidden="true" />
        </button>
      )}
    </div>
  );
}

export default ChatJobProgressBar;
