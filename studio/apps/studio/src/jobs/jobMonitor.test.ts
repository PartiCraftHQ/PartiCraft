import { afterEach, expect, it, vi } from 'vitest';
import { JobMonitor } from './jobMonitor';
import type { JobService } from './jobService';
import type { ManagedJob } from './types';
afterEach(() => vi.useRealTimers());
const job = { backend: 'mpm', job_id: 'job-abc', title: '计算', status: 'running' } as ManagedJob;
it('reports completion once and preserves count through disconnection', async () => {
  const list = vi.fn(async () => ({ jobs: [job], total: 1, active_count: 1 }));
  const publish = vi.fn();
  const monitor = new JobMonitor({ list } as unknown as JobService, publish);
  expect((await monitor.refresh()).completed).toHaveLength(0);
  list.mockRejectedValueOnce(new Error('offline'));
  expect((await monitor.refresh()).active_count).toBe(1);
  expect(monitor.state.connected).toBe(false);
  list.mockResolvedValue({ jobs: [{ ...job, status: 'completed' }], total: 1, active_count: 0 });
  expect((await monitor.refresh()).completed).toHaveLength(1);
  expect((await monitor.refresh()).completed).toHaveLength(0);
});

it('recovers a pending follow-up beyond history pagination and retains failure with partial results', async () => {
  const intent = {
    backend: 'mpm',
    job_id: 'job-abcd',
    projectId: 'project-one',
    sessionId: 'session-one',
    state: 'waiting',
  };
  const detail = vi.fn(async () => ({
    ...job,
    job_id: intent.job_id,
    projectId: intent.projectId,
    sessionId: intent.sessionId,
    status: 'failed',
    results_available: true,
  }));
  const service = {
    list: vi.fn(async () => ({ jobs: [], total: 0, active_count: 0 })),
    detail,
    continuations: { list: () => [intent] },
  };
  const monitor = new JobMonitor(service as unknown as JobService, vi.fn());
  const state = await monitor.refresh();
  expect(state.continuations).toMatchObject([
    { intent, job: { status: 'failed', results_available: true } },
  ]);
  expect(detail).toHaveBeenCalledWith(intent);
  service.list.mockRejectedValueOnce(new Error('offline'));
  expect((await monitor.refresh()).connected).toBe(false);
  expect((await monitor.refresh()).continuations?.[0].job?.status).toBe('failed');
});
it('does not reschedule a stopped host when an in-flight request finishes', async () => {
  vi.useFakeTimers();
  let resolve!: (value: { jobs: ManagedJob[]; total: number; active_count: number }) => void;
  const pending = new Promise<{ jobs: ManagedJob[]; total: number; active_count: number }>((r) => {
    resolve = r;
  });
  const list = vi.fn(() => pending);
  const monitor = new JobMonitor({ list } as unknown as JobService, vi.fn());
  monitor.start();
  monitor.stop();
  resolve({ jobs: [], total: 0, active_count: 0 });
  await vi.advanceTimersByTimeAsync(10000);
  expect(list).toHaveBeenCalledTimes(2);
  expect(vi.getTimerCount()).toBe(0);
});

it('shares in-flight refresh and does not publish into a stopped desktop', async () => {
  let finish!: (value: { jobs: ManagedJob[]; total: number; active_count: number }) => void;
  const list = vi.fn(
    () =>
      new Promise<{ jobs: ManagedJob[]; total: number; active_count: number }>((r) => {
        finish = r;
      })
  );
  // Both list calls deliberately use the same pending HTTP batch.
  const pending = list();
  list.mockReturnValue(pending);
  const publish = vi.fn();
  const monitor = new JobMonitor({ list } as unknown as JobService, publish);
  const first = monitor.refresh();
  expect(monitor.refresh()).toBe(first);
  monitor.stop();
  finish({ jobs: [], total: 0, active_count: 0 });
  await first;
  expect(publish).not.toHaveBeenCalled();
});

it('tracks active jobs past the first page and a broken history record does not hide another completion', async () => {
  const extra = { ...job, job_id: 'job-def' };
  let round = 0;
  const list = vi.fn(async (query) => {
    if (round === 0 && query.status === 'active')
      return { jobs: query.offset ? [extra] : [job], total: 2, active_count: 2 };
    return {
      jobs: round ? [{ ...extra, status: 'completed' }] : [job],
      total: 1,
      active_count: round ? 0 : 2,
    };
  });
  const detail = vi.fn(async () => {
    throw new Error('Old workspace removed');
  });
  const monitor = new JobMonitor({ list, detail } as unknown as JobService, vi.fn());
  await monitor.refresh();
  expect(list).toHaveBeenCalledWith(expect.objectContaining({ offset: 1 }));
  round++;
  const state = await monitor.refresh();
  expect(state.active_count).toBe(0);
  expect(state.completed.map((j) => j.job_id)).toEqual(['job-def']);
});
