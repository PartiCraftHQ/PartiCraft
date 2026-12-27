import { toast } from 'react-toastify';
import { getLocale } from '../i18n';
import type { JobContinuation, JobUpdate, ManagedJob, PythonEvent } from '../jobs/types';
import { ChatState } from '../types/chatState';
import { createUserMessage } from '../types/message';
import { acpChatSessionStore } from './chatSessionStore';
import { acpChatSessionController } from './chatSessionController';
import { isSessionLifecycleDeleted } from './sessionLifecycle';

const terminal = new Set(['succeeded', 'completed', 'failed', 'cancelled', 'interrupted']);
const busy = new Set<string>();
const dispatcher = window.crypto.randomUUID();
const interruptedPythonBySession = new Map<string, PythonEvent>();
const interruptedListeners = new Set<() => void>();

function notifyInterruptedListeners(): void {
  for (const listener of interruptedListeners) {
    listener();
  }
}

function setInterruptedPython(sessionId: string, event?: PythonEvent): void {
  const prev = interruptedPythonBySession.get(sessionId);
  if (
    prev?.task === event?.task &&
    prev?.revision === event?.revision &&
    prev?.seq === event?.seq &&
    prev?.status === event?.status
  ) {
    return;
  }
  if (event) {
    interruptedPythonBySession.set(sessionId, { ...event, interrupted: true });
  } else {
    interruptedPythonBySession.delete(sessionId);
  }
  notifyInterruptedListeners();
}

export function getInterruptedPythonContinuation(sessionId: string): PythonEvent | undefined {
  return interruptedPythonBySession.get(sessionId);
}

export function subscribeInterruptedPythonContinuations(listener: () => void): () => void {
  interruptedListeners.add(listener);
  return () => {
    interruptedListeners.delete(listener);
  };
}

let interruptedRefreshSeq = 0;

/**
 * Inspect whether the active session has a finished background Python task
 * whose one-time automatic continuation permit was interrupted or consumed.
 * Never triggers an automatic message replay.
 */
export async function refreshInterruptedPythonContinuation(sessionId?: string): Promise<void> {
  const request = window.electron?.jobs?.pythonContinuation;
  if (!request) return;
  const seq = ++interruptedRefreshSeq;
  try {
    const found = await request(
      sessionId ? { action: 'scan_interrupted', session: sessionId } : { action: 'scan_interrupted' }
    );
    if (seq !== interruptedRefreshSeq) return;
    if (found?.session) {
      if ((!sessionId || found.session === sessionId) && !isSessionLifecycleDeleted(found.session)) {
        setInterruptedPython(found.session, found);
      }
      return;
    }
    if (sessionId) {
      setInterruptedPython(sessionId, undefined);
    }
  } catch {
    // Non-fatal UI hint probe; never surface background scan errors as alerts.
  }
}

export async function dismissInterruptedPythonContinuation(sessionId: string): Promise<void> {
  const pending = interruptedPythonBySession.get(sessionId);
  setInterruptedPython(sessionId, undefined);
  const request = window.electron?.jobs?.pythonContinuation;
  if (!pending || !request) return;
  await request({ action: 'dismiss', event: pending }).catch(() => {
    // Already cleared in UI; ignore transient marker errors.
  });
}

export async function resumeInterruptedPythonContinuation(
  sessionId: string,
  submit: (text: string) => Promise<boolean | void>,
  formatPrompt: (event: PythonEvent) => string
): Promise<boolean> {
  const pending = interruptedPythonBySession.get(sessionId);
  if (!pending || isSessionLifecycleDeleted(sessionId)) return false;
  setInterruptedPython(sessionId, undefined);
  const request = window.electron?.jobs?.pythonContinuation;
  if (request) {
    await request({ action: 'dismiss', event: pending }).catch(() => {});
  }
  const result = await submit(formatPrompt(pending));
  return result !== false;
}

export async function cancelJobContinuations(sessionId: string): Promise<void> {
  setInterruptedPython(sessionId, undefined);
  // Local metadata control, intercepted before any solver HTTP request.
  if (!window.electron?.jobs) return;
  await Promise.all([
    window.electron.jobs.pythonContinuation?.({ action: 'cancel', session: sessionId }),
    window.electron.jobs.action({ backend: 'mpm', job_id: 'job-0' }, 'metadata', {
      continuation: { sessionId, state: 'cancelled' },
    }),
  ]);
}

/** Called by background status notifications, independent of the visible chat. */
export function consumeJobContinuations(update: JobUpdate): void {
  if (window.electron?.jobs?.pythonContinuation && !scanning) {
    scanning = true;
    void resumePython()
      .catch(() => toast.error('Python 续办中断，请核对任务和会话记录。'))
      .finally(() => {
        scanning = false;
      });
  }
  const latest = update.continuations ?? [];
  for (const { intent, job } of [...latest].sort((a, b) =>
    (a.intent.event?.observed_at ?? a.intent.created_at).localeCompare(
      b.intent.event?.observed_at ?? b.intent.created_at
    )
  )) {
    if (intent.state === 'running' && intent.dispatcher !== dispatcher) {
      // A replaced renderer cannot tell which side effects its predecessor completed.
      void window.electron.jobs
        .action(intent, 'metadata', {
          continuation: { id: intent.id, state: 'interrupted' },
        })
        .catch((error) => console.warn('Unable to recover interrupted dispatch', error));
      continue;
    }
    if (
      intent.state !== 'waiting' ||
      !job ||
      !terminal.has(job.status) ||
      busy.has(intent.sessionId)
    )
      continue;
    const snapshot = acpChatSessionStore.getSnapshot(intent.sessionId);
    if (
      snapshot?.activePromptAttemptId ||
      snapshot?.activeRunId ||
      (snapshot && snapshot.chatState !== ChatState.Idle)
    )
      continue;
    busy.add(intent.sessionId);
    void resume(intent, job)
      .catch(async (error) => {
        console.warn('Continuation failed', intent.id, error);
        await window.electron.jobs
          .action(intent, 'metadata', {
            continuation: { id: intent.id, state: 'interrupted' },
          })
          .catch((failure) => console.warn('Unable to record interrupted continuation', failure));
      })
      .finally(() => busy.delete(intent.sessionId));
  }
}

async function resume(intent: JobContinuation, job: ManagedJob): Promise<void> {
  if (isSessionLifecycleDeleted(intent.sessionId)) return;
  await acpChatSessionController.loadSession(intent.sessionId);
  const snapshot = acpChatSessionStore.getSnapshot(intent.sessionId);
  if (
    !snapshot?.session ||
    snapshot.sessionLoadError ||
    snapshot.activePromptAttemptId ||
    snapshot.activeRunId ||
    snapshot.chatState !== ChatState.Idle
  )
    return;
  const result = (await window.electron.jobs.action(intent, 'metadata', {
    continuation: { id: intent.id, state: 'running', dispatcher, event: { status: job.status } },
  })) as { claimed: boolean; continuation: JobContinuation };
  if (!result.claimed) return;
  // This is a host event, not a new human authorization. Q-003 ignores turn-context messages.
  const message = createUserMessage(
    '<turn-context>\n' +
      JSON.stringify({
        type: 'authorized_job_follow_up',
        continuation: result.continuation,
        job_link: `tianix-job:${intent.backend}:${intent.job_id}`,
        job_status: result.continuation.event?.status,
        instruction:
          'Continue only the recorded user-authorized follow-up in this conversation. Later human instructions take precedence over this original intent and its constraints; respect any withdrawal or changed scope. Preserve confirmation points. Read the actual result revision; failed, cancelled or interrupted jobs may have partial results and must retain their true status. This event grants no new submission or retry authorization.',
      }) +
      '\n</turn-context>'
  );
  await acpChatSessionController.submitMessage(intent.sessionId, message, {
    continuation: true,
    continuationGuard: async () => {
      const check = (await window.electron.jobs.action(intent, 'metadata', {
        continuation: { id: intent.id, state: 'check' },
      })) as { claimed: boolean };
      return check.claimed;
    },
    getCurrentSnapshot: () => acpChatSessionStore.getSnapshot(intent.sessionId),
    onComplete: (runId) => window.electron.taskbar?.complete(intent.sessionId, runId),
    onFinish: (error) => {
      void window.electron.jobs
        .action(intent, 'metadata', {
          continuation: { id: intent.id, state: error ? 'failed' : 'completed' },
        })
        .catch((failure) => console.warn('Unable to acknowledge continuation', failure));
    },
  });
}

let scanning = false;
async function resumePython() {
  const request = window.electron.jobs.pythonContinuation!;
  const event = await request({ action: 'scan' });
  if (!event) return;
  const id = event.session;
  if (busy.has(id) || isSessionLifecycleDeleted(id)) return;
  busy.add(id);
  try {
    const idle = () => {
      const snapshot = acpChatSessionStore.getSnapshot(id);
      return (
        snapshot?.session &&
        !snapshot.sessionLoadError &&
        !snapshot.activePromptAttemptId &&
        !snapshot.activeRunId &&
        snapshot.chatState === ChatState.Idle &&
        !isSessionLifecycleDeleted(id)
      );
    };
    await acpChatSessionController.loadSession(id);
    if (!idle()) return;
    const result = await request({ action: 'claim', event });
    if (!result?.instruction || !idle()) return;
    const message = createUserMessage(
      '<turn-context>\n' +
        JSON.stringify({
          type: 'authorized_project_python_follow_up',
          op_id: event.task,
          intent_revision: event.revision,
          terminal_seq: event.seq,
          status: event.status,
          instruction: result.instruction,
        }) +
        '\n</turn-context>'
    );
    message.id = [event.task, event.revision, event.seq].join(':');
    let attempted = false;
    await acpChatSessionController.submitMessage(id, message, {
      authorizeDispatch: async () => {
        if (attempted || isSessionLifecycleDeleted(id)) return false;
        attempted = true;
        const allowed =
          !!(await request({ action: 'dispatch', event })) && !isSessionLifecycleDeleted(id);
        if (!allowed && !isSessionLifecycleDeleted(id)) {
          setInterruptedPython(id, { ...event, instruction: result.instruction });
        }
        return allowed;
      },
      continuation: true,
      continuationGuard: async () =>
        !isSessionLifecycleDeleted(id) && !!(await request({ action: 'check', event })),
      getCurrentSnapshot: () => acpChatSessionStore.getSnapshot(id),
      onComplete: (runId) => window.electron.taskbar?.complete(id, runId),
      onFinish: (error) => {
        if (error) {
          setInterruptedPython(id, { ...event, instruction: result.instruction });
          toast.error(
            getLocale().locale.startsWith('zh')
              ? 'Python 续办结果未确认，请核对任务和会话记录。'
              : 'Python continuation status unconfirmed. Check jobs and session history.'
          );
        } else {
          setInterruptedPython(id, undefined);
        }
        void request({ action: error ? 'failed' : 'completed', event }).catch(() =>
          console.warn('Python acknowledgement failed')
        );
      },
    });
  } finally {
    busy.delete(id);
  }
}
