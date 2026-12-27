import type { NativeTaskFacts } from './types';

const record = (value: unknown): Record<string, unknown> =>
  value !== null && typeof value === 'object' ? (value as Record<string, unknown>) : {};
const utc = (value: unknown): string | null => {
  if (typeof value !== 'number' || !Number.isFinite(value) || value <= 0) return null;
  const date = new Date(value * 1000);
  return Number.isNaN(date.getTime()) ? null : date.toISOString();
};

/** Compact host evidence; no script, traceback, private reasoning or geometry arrays. */
export function projectNativeTaskFacts(value: unknown, live?: unknown): NativeTaskFacts | null {
  const task = record(value);
  if (typeof task.task_id !== 'string' || !/^cad-[0-9a-f]{32}$/.test(task.task_id)) return null;
  const progress = record(live);
  const matching = progress.task_id === task.task_id;
  const execution = record(task.execution);
  const worker = record(task.worker_progress);
  const cancellation = record(task.cancellation);
  const publication = record(task.model_publication);
  const scriptStartedAtUtc =
    utc(execution.script_started_at) ??
    (matching ? utc(record(progress.execution).script_started_at) : null);
  const liveState =
    matching && ['running', 'completed', 'failed', 'cancelled'].includes(String(progress.status))
      ? String(progress.status)
      : null;
  const phase = worker.label ?? worker.code;
  const state = ['queued', 'running', 'completed', 'failed', 'cancelled'].includes(
    String(task.status)
  )
    ? String(task.status)
    : 'unknown';
  return {
    observedAtUtc: new Date().toISOString(),
    taskId: task.task_id,
    state: ['completed', 'failed', 'cancelled'].includes(state) ? state : (liveState ?? state),
    registeredAtUtc: utc(task.created_at),
    scriptHasStarted: scriptStartedAtUtc ? true : null,
    scriptStartedAtUtc,
    finishedAtUtc: utc(task.completed_at),
    lastWorkerPhase: scriptStartedAtUtc && typeof phase === 'string' ? phase.slice(0, 160) : null,
    phasePreview: typeof phase === 'string' && phase.length > 160,
    cancellationPhase: ['before_commit', 'after_commit', 'publication_interrupted'].includes(
      String(cancellation.phase)
    )
      ? String(cancellation.phase)
      : null,
    modelCommitted:
      typeof cancellation.model_committed === 'boolean'
        ? cancellation.model_committed
        : typeof publication.model_committed === 'boolean'
          ? publication.model_committed
          : null,
  };
}
