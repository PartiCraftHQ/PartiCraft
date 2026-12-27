import { useEffect } from 'react';
import { useLocation, useNavigate } from 'react-router';
import { toast } from 'react-toastify';
import { useIntl } from '../i18n';
import { jobMessages } from './messages';
import { useJobUpdates } from './useJobUpdates';
import { consumeJobContinuations } from '../acp/jobContinuation';
import type { JobContinuation } from './types';
import { getToastPreferences } from '../utils/uiPreferences';
import { playTactileCompletionChime } from '../utils/completionSound';

export const DISMISSED_CONTINUATION_STORAGE_KEY =
  'particraft.jobs.dismissedContinuationNotices.v1';
const MAX_PERSISTED_KEYS = 300;
const CONTINUATION_TOAST_ID = 'jobs:continuation-interrupted';

const notifiedContinuationKeys = new Set<string>();
const appMountedAtMs = Date.now();

function continuationDedupKeys(intent: Pick<JobContinuation, 'id' | 'job_id' | 'state'>): string[] {
  const keys = [`job:${intent.job_id}:${intent.state}`];
  if (intent.id) keys.push(`intent:${intent.id}:${intent.state}`);
  return keys;
}

function readPersistedKeys(): Set<string> {
  try {
    const raw = window.localStorage.getItem(DISMISSED_CONTINUATION_STORAGE_KEY);
    if (!raw) return new Set();
    const parsed = JSON.parse(raw) as unknown;
    if (!Array.isArray(parsed)) return new Set();
    return new Set(parsed.filter((entry): entry is string => typeof entry === 'string'));
  } catch {
    return new Set();
  }
}

function persistDismissedKeys(keys: readonly string[]): void {
  const merged = readPersistedKeys();
  for (const key of keys) {
    notifiedContinuationKeys.add(key);
    merged.add(key);
  }
  const bounded = Array.from(merged).slice(-MAX_PERSISTED_KEYS);
  try {
    window.localStorage.setItem(DISMISSED_CONTINUATION_STORAGE_KEY, JSON.stringify(bounded));
  } catch {
    // Storage quota/privacy errors must never break notification deduplication.
  }
}

function isContinuationAlreadyDismissed(
  intent: Pick<JobContinuation, 'id' | 'job_id' | 'state' | 'notified_at'>
): boolean {
  if (intent.notified_at) return true;
  const keys = continuationDedupKeys(intent);
  if (keys.some((key) => notifiedContinuationKeys.has(key))) return true;
  const persisted = readPersistedKeys();
  if (keys.some((key) => persisted.has(key))) {
    for (const key of keys) notifiedContinuationKeys.add(key);
    return true;
  }
  return false;
}

/** Test-only reset for module-level in-memory deduplication state. */
export function resetJobNotificationMemoryForTests(): void {
  notifiedContinuationKeys.clear();
}

export function useJobNotifications() {
  const update = useJobUpdates();
  const intl = useIntl();
  const navigate = useNavigate();
  const location = useLocation();
  useEffect(
    () =>
      window.electron.jobs?.onNavigate(() => {
        if (location.pathname !== '/jobs')
          window.sessionStorage.setItem('tianix.jobs.return', location.pathname + location.search);
        navigate('/jobs');
      }),
    [navigate, location]
  );
  useEffect(() => {
    consumeJobContinuations(update);
    const toastableKeys: string[] = [];
    for (const { intent, job } of update.continuations ?? []) {
      if (!['interrupted', 'failed'].includes(intent.state)) continue;
      if (isContinuationAlreadyDismissed(intent)) continue;

      const keys = continuationDedupKeys(intent);
      persistDismissedKeys(keys);

      void window.electron.jobs
        ?.action(intent, 'metadata', {
          continuation: { id: intent.id, state: 'notified' },
        })
        .catch(() => {});

      const tsMs = Date.parse(intent.updated_at ?? intent.created_at);
      // Skip toasting stale historical continuations from prior sessions or jobs already succeeded with results
      if (
        (Number.isFinite(tsMs) && tsMs < appMountedAtMs - 60_000) ||
        (job && (job.status === 'succeeded' || job.status === 'completed') && job.results_available)
      ) {
        continue;
      }
      toastableKeys.push(...keys);
    }

    if (toastableKeys.length > 0 && !toast.isActive(CONTINUATION_TOAST_ID)) {
      toast(intl.formatMessage(jobMessages.continuationInterrupted), {
        toastId: CONTINUATION_TOAST_ID,
        autoClose: 6000,
        closeButton: true,
        closeOnClick: true,
        onClose: () => {
          persistDismissedKeys(toastableKeys);
        },
      });
    }

    const { toastDurationMode } = getToastPreferences();
    const completionAutoClose = toastDurationMode === 'manual' ? false : 6000;

    if (update.completed.length > 0) {
      void playTactileCompletionChime();
    }

    for (const job of update.completed) {
      const status = intl.formatMessage(
        jobMessages[job.status as keyof typeof jobMessages] ?? jobMessages.unknown
      );
      toast(intl.formatMessage(jobMessages.completedNotice, { name: job.title, status }), {
        toastId: `job:${job.backend}:${job.job_id}:${job.status}`,
        autoClose: completionAutoClose,
        closeButton: true,
        onClick: () => {
          if (location.pathname !== '/jobs')
            window.sessionStorage.setItem(
              'tianix.jobs.return',
              location.pathname + location.search
            );
          navigate(`/jobs?backend=${job.backend}&job=${encodeURIComponent(job.job_id)}`);
        },
      });
    }
  }, [update, intl, location.pathname, location.search, navigate]);
}
