import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { ProjectRepository } from '../projects/projectRepository';
import { JobContinuationStore } from './jobContinuationStore';
import type { JobContinuation } from '../jobs/types';

let root: string;
let repository: ProjectRepository;
let directory: string;
let intent: JobContinuation;
beforeEach(() => {
  root = fs.mkdtempSync(path.join(os.tmpdir(), 'particraft-q025-'));
  repository = new ProjectRepository(path.join(root, 'registry.json'));
  const project = repository.open(path.join(root, 'project'), '内部测试（可统一删除）');
  const workspace = repository.prepare(project.rootPath);
  repository.bind(workspace.path, 'session-owned');
  directory = workspace.path;
  fs.mkdirSync(path.join(directory, '.mpm-studio'), { recursive: true });
  fs.writeFileSync(
    path.join(directory, '.mpm-studio', 'workflow.json'),
    JSON.stringify({ intentRevision: 1 })
  );
  intent = {
    id: 'followup-one',
    backend: 'mpm',
    job_id: 'job-abcd',
    projectId: project.id,
    sessionId: 'session-owned',
    directory,
    validation_id: 'validation-frozen',
    intentRevision: 1,
    instructions: '按原条件后处理，保留失败与部分结果',
    constraints: { mode: 'guided' },
    state: 'waiting',
    created_at: '2026-10-22T01:00:00Z',
  };
  fs.mkdirSync(path.join(directory, '.particraft', 'continuations'), { recursive: true });
  fs.writeFileSync(
    path.join(directory, '.particraft', 'continuations', 'job-abcd.json'),
    JSON.stringify(intent)
  );
});
afterEach(() => fs.rmSync(root, { recursive: true, force: true }));
const event = {
  id: 'terminal-one',
  status: 'failed',
  validation_id: 'validation-frozen',
  observed_at: '2026-10-22T01:01:00Z',
};

it('recovers waiting intent, claims once and retains failed job identity independently of follow-up completion', () => {
  const first = new JobContinuationStore(() => repository);
  expect(first.list()[0]).toMatchObject(intent);
  const recovered = new JobContinuationStore(() => repository);
  expect(recovered.transition(intent, intent.id, 'running', event).claimed).toBe(true);
  expect(recovered.transition(intent, intent.id, 'running', event).claimed).toBe(false);
  expect(recovered.transition(intent, intent.id, 'completed').claimed).toBe(true);
  expect(new JobContinuationStore(() => repository).list()[0]).toMatchObject({
    state: 'completed',
    event,
  });
});

it('does not replay an uncertain in-flight dispatch after a process restart', () => {
  new JobContinuationStore(() => repository).transition(intent, intent.id, 'running', event);
  const restarted = new JobContinuationStore(() => repository);
  expect(restarted.list()[0].state).toBe('interrupted');
  expect(restarted.transition(intent, intent.id, 'running', event).claimed).toBe(false);
});

it('durably records the first authoritative terminal observation without replacing it with progress', () => {
  const store = new JobContinuationStore(() => repository);
  const job = {
    ...intent,
    title: 'QA',
    status: 'failed',
    created_at: 'now',
    solver_name: 'MPM',
    results_available: true,
    finished_at: '2026-10-22T01:01:00Z',
  };
  const observed = store.observe(intent, job);
  expect(observed.event?.status).toBe('failed');
  expect(store.observe(intent, job).event).toEqual(observed.event);
  store.observe(intent, { ...job, status: 'running' });
  expect(new JobContinuationStore(() => repository).list()[0].event).toEqual(observed.event);
});

it('cancels waiting/running follow-up and persists a revocation watermark for late registration', () => {
  const store = new JobContinuationStore(() => repository);
  store.cancelSession(intent.sessionId);
  expect(new JobContinuationStore(() => repository).list()[0].state).toBe('cancelled');
  expect(store.transition(intent, intent.id, 'running', event).claimed).toBe(false);
  expect(
    JSON.parse(
      fs.readFileSync(path.join(directory, '.particraft', 'continuations', 'revoked.json'), 'utf8')
    )
  ).toEqual({ intentRevision: 1 });
});

it('keeps an authorized follow-up through a status-query turn and rejects another conversation', () => {
  fs.writeFileSync(
    path.join(directory, '.mpm-studio', 'workflow.json'),
    JSON.stringify({ intentRevision: 2 })
  );
  expect(new JobContinuationStore(() => repository).list()[0].state).toBe('waiting');
  fs.writeFileSync(
    path.join(directory, '.particraft', 'continuations', 'job-abcd.json'),
    JSON.stringify({ ...intent, sessionId: 'other' })
  );
  expect(new JobContinuationStore(() => repository).list()).toEqual([]);
});

it('does not claim a completion while a human confirmation is pending', () => {
  fs.writeFileSync(
    path.join(directory, '.mpm-studio', 'workflow.json'),
    JSON.stringify({ intentRevision: 2, pending: { stage: 'review' } })
  );
  expect(
    new JobContinuationStore(() => repository).transition(intent, intent.id, 'running', event)
      .claimed
  ).toBe(false);
});

it('supports run-* filenames, caches unchanged scans via read-only resolution, and invalidates on write/remove', () => {
  const store = new JobContinuationStore(() => repository);
  const resolveSpy = vi.spyOn(repository, 'resolve');
  const readOnlySpy = vi.spyOn(repository, 'resolveReadOnly');

  const runIntent: JobContinuation = {
    ...intent,
    id: 'followup-compute',
    backend: 'compute',
    job_id: 'run-90abcdef',
  };
  store.write(runIntent);

  const firstList = store.list();
  expect(firstList.map((item) => item.job_id).sort()).toEqual(['job-abcd', 'run-90abcdef']);
  expect(resolveSpy).not.toHaveBeenCalled();
  expect(readOnlySpy).toHaveBeenCalledTimes(1);

  const secondList = store.list();
  expect(secondList.map((item) => item.job_id).sort()).toEqual(['job-abcd', 'run-90abcdef']);
  expect(readOnlySpy).toHaveBeenCalledTimes(1);

  expect(store.remove(directory, 'run-90abcdef')).toBe(true);
  expect(store.list().map((item) => item.job_id)).toEqual(['job-abcd']);
});
