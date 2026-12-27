import { expect, it } from 'vitest';
import { projectNativeTaskFacts } from './nativeTaskFacts';

const taskId = 'cad-' + 'a'.repeat(32);
it('distinguishes script execution from commit and excludes raw private payloads', () => {
  const facts = projectNativeTaskFacts({
    task_id: taskId,
    status: 'cancelled',
    created_at: 90,
    execution: { script_started_at: 100 },
    completed_at: 102,
    worker_progress: { code: '校验结果' },
    cancellation: { phase: 'before_commit', model_committed: false },
    source: 'PRIVATE_SOURCE',
    traceback: 'PRIVATE_DIAGNOSTIC',
    checkpoints: [{ documents: ['PRIVATE_GEOMETRY'] }],
  });
  expect(facts).toMatchObject({
    taskId,
    state: 'cancelled',
    scriptHasStarted: true,
    scriptStartedAtUtc: '1970-01-01T00:01:40.000Z',
    lastWorkerPhase: '校验结果',
    modelCommitted: false,
  });
  expect(JSON.stringify(facts)).not.toMatch(/PRIVATE/);
  expect(JSON.stringify(facts).length).toBeLessThan(1200);
});
it('retains unknown evidence and never borrows progress from another task', () => {
  expect(
    projectNativeTaskFacts(
      { task_id: taskId, status: 'queued' },
      { task_id: 'other', status: 'running', execution: { script_started_at: 100 } }
    )
  ).toMatchObject({
    state: 'queued',
    scriptHasStarted: null,
    scriptStartedAtUtc: null,
    modelCommitted: null,
  });
  for (const value of [true, -1, Infinity])
    expect(
      projectNativeTaskFacts({ task_id: taskId, execution: { script_started_at: value } })
        ?.scriptHasStarted
    ).toBeNull();
  expect(projectNativeTaskFacts({ task_id: '../invalid' })).toBeNull();
});
it('uses live evidence from the same task while preserving a known terminal receipt', () => {
  const progress = { task_id: taskId, status: 'running', execution: { script_started_at: 100 } };
  expect(projectNativeTaskFacts({ task_id: taskId, status: 'queued' }, progress)).toMatchObject({
    state: 'running',
    scriptHasStarted: true,
  });
  expect(projectNativeTaskFacts({ task_id: taskId, status: 'cancelled' }, progress)?.state).toBe(
    'cancelled'
  );
});
