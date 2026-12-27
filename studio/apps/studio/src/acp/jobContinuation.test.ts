import { beforeEach, expect, it, vi } from 'vitest';
import type { JobContinuation, ManagedJob } from '../jobs/types';
import { ChatState } from '../types/chatState';
const mock = vi.hoisted(() => ({
  submit: vi.fn(),
  load: vi.fn(),
  snapshot: vi.fn(),
  action: vi.fn(),
}));
vi.mock('./chatSessionController', () => ({
  acpChatSessionController: { submitMessage: mock.submit, loadSession: mock.load },
}));
vi.mock('./chatSessionStore', () => ({ acpChatSessionStore: { getSnapshot: mock.snapshot } }));
import {
  consumeJobContinuations,
  cancelJobContinuations,
  getInterruptedPythonContinuation,
  refreshInterruptedPythonContinuation,
} from './jobContinuation';
import { cloneMessage } from './adapter/shared';
import { createUserMessage } from '../types/message';
const intent = {
  id: 'one',
  backend: 'mpm',
  job_id: 'job-abcd',
  state: 'waiting',
  sessionId: 'session-one',
  projectId: 'project-one',
  instructions: '后处理原结果',
  created_at: '2026-10-22',
} as JobContinuation;
const job = { backend: 'mpm', job_id: 'job-abcd', status: 'succeeded' } as ManagedJob;
beforeEach(() => {
  vi.clearAllMocks();
  Object.assign(window.electron, { jobs: { action: mock.action } });
  mock.snapshot.mockReturnValue({ session: {}, chatState: ChatState.Idle });
  mock.action.mockResolvedValue({
    claimed: true,
    continuation: { ...intent, event: { status: 'failed' } },
  });
});

it('does not wake the model for progress or missing/disconnected status', async () => {
  for (const status of ['queued', 'running', 'finalizing', 'unknown'])
    consumeJobContinuations({
      active_count: 1,
      connected: true,
      completed: [],
      continuations: [{ intent, job: { ...job, status } }],
    });
  consumeJobContinuations({
    active_count: 1,
    connected: false,
    completed: [],
    continuations: [{ intent }],
  });
  await vi.waitFor(() => expect(mock.submit).not.toHaveBeenCalled());
  expect(mock.action).not.toHaveBeenCalled();
});

it('keeps machine completion context out of the visible transcript during live updates and history cloning', () => {
  const event = createUserMessage(
    '<turn-context>\n{"type":"authorized_job_follow_up","job_id":"job-abcd"}'
  );
  expect(cloneMessage(event).metadata).toMatchObject({ userVisible: false, agentVisible: true });
  expect(cloneMessage(createUserMessage('继续后处理')).metadata.userVisible).toBe(true);
});

it('marks an uncertain dispatch from a replaced renderer interrupted without another model call', async () => {
  consumeJobContinuations({
    active_count: 0,
    connected: true,
    completed: [],
    continuations: [
      { intent: { ...intent, state: 'running', dispatcher: 'previous-renderer' }, job },
    ],
  });
  expect(mock.submit).not.toHaveBeenCalled();
  expect(mock.action).toHaveBeenCalledWith(
    expect.objectContaining({ job_id: intent.job_id }),
    'metadata',
    { continuation: { id: intent.id, state: 'interrupted' } }
  );
});

it('consumes duplicate/out-of-order terminal notifications once in the bound session', async () => {
  const update = {
    active_count: 0,
    connected: true,
    completed: [],
    continuations: [{ intent, job }],
  };
  consumeJobContinuations(update);
  consumeJobContinuations(update);
  consumeJobContinuations({
    ...update,
    continuations: [{ intent, job: { ...job, status: 'running' } }],
  });
  await vi.waitFor(() => expect(mock.submit).toHaveBeenCalledTimes(1));
  expect(mock.submit.mock.calls[0][0]).toBe(intent.sessionId);
  expect(mock.submit.mock.calls[0][1].content[0].text).toContain('<turn-context>');
  expect(mock.submit.mock.calls[0][1].content[0].text).toContain('failed');
  expect(mock.submit.mock.calls[0][2].continuation).toBe(true);
});

it('waits for the active user turn and forwards stop as durable session revocation', async () => {
  mock.snapshot.mockReturnValue({
    session: {},
    activePromptAttemptId: 'user-turn',
    chatState: ChatState.Thinking,
  });
  consumeJobContinuations({
    active_count: 0,
    connected: true,
    completed: [],
    continuations: [{ intent: { ...intent, sessionId: 'busy' }, job }],
  });
  expect(mock.submit).not.toHaveBeenCalled();
  await cancelJobContinuations('busy');
  expect(mock.action).toHaveBeenCalledWith(expect.anything(), 'metadata', {
    continuation: { sessionId: 'busy', state: 'cancelled' },
  });
});

it('consumes ready events in durable observation order within one conversation', async () => {
  const first = {
    ...intent,
    id: 'first-observed',
    job_id: 'job-bbbb',
    sessionId: 'ordered',
    event: { id: 'event-b', status: 'succeeded', observed_at: '2026-10-22T01:00:00Z' },
  };
  const second = {
    ...intent,
    id: 'later-observed',
    job_id: 'job-aaaa',
    sessionId: 'ordered',
    event: { id: 'event-a', status: 'succeeded', observed_at: '2026-10-22T01:01:00Z' },
  };
  consumeJobContinuations({
    active_count: 0,
    connected: true,
    completed: [],
    continuations: [
      { intent: second, job: { ...job, job_id: second.job_id } },
      { intent: first, job: { ...job, job_id: first.job_id } },
    ],
  });
  await vi.waitFor(() => expect(mock.submit).toHaveBeenCalledTimes(1));
  expect(mock.submit.mock.calls[0][1].content[0].text).toContain('tianix-job:mpm:job-bbbb');
});

it('uses a stable guarded event only after Python ownership is confirmed', async () => {
  const event = {session:'session-python',task:'python-'+'a'.repeat(32),revision:3,seq:7,status:'completed'};
  const request = vi.fn().mockResolvedValueOnce(undefined).mockResolvedValueOnce(event)
    .mockResolvedValueOnce({...event,instruction:'read result'}).mockResolvedValueOnce(undefined);
  Object.assign(window.electron.jobs, {pythonContinuation:request});
  const tick = () => consumeJobContinuations({active_count:0, connected:true, completed:[]});
  tick();
  await new Promise(resolve=>setTimeout(resolve,0));
  expect(mock.submit).not.toHaveBeenCalled();
  tick();
  await vi.waitFor(()=>expect(mock.submit).toHaveBeenCalledTimes(1));
  const [, message, options] = mock.submit.mock.calls[0];
  expect(message.id).toBe(event.task+':3:7');
  expect(message.content[0].text).toContain('authorized_project_python_follow_up');
  expect(await options.continuationGuard()).toBe(false);
  request.mockResolvedValue(event);
  expect(await options.authorizeDispatch()).toBe(true);
  expect(await options.authorizeDispatch()).toBe(false);
  expect(request.mock.calls.filter(([cmd]) => cmd.action === 'dispatch')).toHaveLength(1);
});

it('ignores out-of-order scan_interrupted responses when switching conversations A -> B', async () => {
  const eventA = {
    session: 'session-A',
    task: 'python-' + '1'.repeat(32),
    revision: 1,
    seq: 2,
    status: 'completed',
    interrupted: true,
  };
  const eventB = {
    session: 'session-B',
    task: 'python-' + '2'.repeat(32),
    revision: 1,
    seq: 3,
    status: 'completed',
    interrupted: true,
  };
  let resolveStaleA!: (val: typeof eventA | undefined) => void;
  const request = vi
    .fn()
    .mockResolvedValueOnce(eventA)
    .mockImplementationOnce(
      () =>
        new Promise<typeof eventA | undefined>((resolve) => {
          resolveStaleA = resolve;
        })
    )
    .mockResolvedValueOnce(eventB);
  Object.assign(window.electron.jobs, { pythonContinuation: request });

  await refreshInterruptedPythonContinuation('session-A');
  expect(getInterruptedPythonContinuation('session-A')).toMatchObject({ task: eventA.task });

  const staleRefreshA = refreshInterruptedPythonContinuation('session-A');
  await refreshInterruptedPythonContinuation('session-B');
  resolveStaleA(undefined);
  await staleRefreshA;

  expect(getInterruptedPythonContinuation('session-B')).toMatchObject({ task: eventB.task });
  expect(getInterruptedPythonContinuation('session-A')).toMatchObject({ task: eventA.task });
});
