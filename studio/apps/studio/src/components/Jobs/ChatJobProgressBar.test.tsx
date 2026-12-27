import { act, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { IntlTestWrapper } from '../../i18n/test-utils';
import type { ManagedJob } from '../../jobs/types';
import { ChatJobProgressBar, ComposerJobProgressDock } from './ChatJobProgressBar';

const mocks = vi.hoisted(() => ({
  update: { active_count: 1, connected: true, completed: [] as ManagedJob[] },
}));

vi.mock('../../jobs/useJobUpdates', () => ({
  useJobUpdates: () => mocks.update,
}));

describe('ChatJobProgressBar', () => {
  const detail = vi.fn();
  const originalJobs = window.electron.jobs;

  beforeEach(() => {
    vi.useFakeTimers();
    mocks.update = { active_count: 1, connected: true, completed: [] };
    detail.mockReset();
    Object.assign(window.electron, {
      jobs: {
        ...originalJobs,
        detail,
      },
    });
  });

  afterEach(() => {
    Object.assign(window.electron, { jobs: originalJobs });
    vi.useRealTimers();
  });

  it('shows all live jobs at their measured progress, then only the latest result until dismissed', async () => {
    const links = ['a', 'b', 'c'].map(id => `tianix-job:mpm:job-${id}`);
    const jobs = ['queued', 'preparing', 'completed'].map((status, i) => ({
      job_id: links[i].split(':')[2], title: `Run ${i}`, status,
    }));
    detail.mockImplementation(async ({ job_id }) => jobs.find(job => job.job_id === job_id));
    const { rerender } = render(<ComposerJobProgressDock links={links} />, { wrapper: IntlTestWrapper });
    await act(async () => { await vi.advanceTimersByTimeAsync(0); });
    expect(screen.getAllByRole('progressbar').map(bar => bar.getAttribute('aria-label'))).toEqual(['Queued', 'Preparing']);
    for (const bar of screen.getAllByRole('progressbar')) expect(bar.firstElementChild).toHaveStyle({ width: '0%' });
    expect(screen.queryByRole('button')).toBeNull();
    jobs[0] = { ...jobs[0], status: 'failed' };
    jobs[1] = { ...jobs[1], status: 'completed' };
    await act(async () => { await vi.advanceTimersByTimeAsync(2500); });
    expect(screen.getByTestId('chat-job-progress')).toHaveTextContent('Run 2');
    fireEvent.click(screen.getByRole('button', { name: 'Close' }));
    expect(screen.queryByRole('progressbar')).toBeNull();
    jobs.push({ job_id: 'job-d', title: 'New run', status: 'paused' });
    rerender(<ComposerJobProgressDock links={[...links, 'tianix-job:mpm:job-d']} />);
    await act(async () => { await vi.advanceTimersByTimeAsync(0); });
    expect(screen.getByTestId('chat-job-progress')).toHaveTextContent('New run');
  });

  it('polls while active, displays clean percentage without clutter, and stops polling once completed', async () => {
    const runningJob = {
      backend: 'mpm',
      job_id: 'job-4ed2eadf',
      title: 'Dam break 3D',
      status: 'running',
      progress: 0.425,
      created_at: '2026-10-06T00:00:00Z',
      solver_name: 'MPM',
      progress_diagnostics: {
        step: 1240,
        time_step: { value: 0.001, unit: 's' },
      },
    } as ManagedJob;

    const doneJob = {
      ...runningJob,
      status: 'completed',
      progress: 1,
    } as ManagedJob;

    detail.mockResolvedValueOnce(runningJob).mockResolvedValueOnce(doneJob);

    render(<ChatJobProgressBar link="tianix-job:mpm:job-4ed2eadf" />, {
      wrapper: IntlTestWrapper,
    });

    await act(async () => {
      await Promise.resolve();
    });

    const bar = screen.getByTestId('chat-job-progress');
    expect(bar).toHaveTextContent('42.5%');
    expect(bar).not.toHaveTextContent('job-4ed2eadf');
    expect(bar).not.toHaveTextContent('1240');
    expect(screen.getByRole('progressbar')).toHaveAttribute('aria-valuenow', '42.5');
    expect(detail).toHaveBeenCalledTimes(1);

    await act(async () => {
      await vi.advanceTimersByTimeAsync(2600);
    });

    expect(bar).toHaveTextContent('100%');
    expect(screen.getByRole('progressbar')).toHaveAttribute('aria-valuenow', '100');
    expect(detail).toHaveBeenCalledTimes(2);

    // Terminal state must stop polling completely
    await act(async () => {
      await vi.advanceTimersByTimeAsync(10000);
    });
    expect(detail).toHaveBeenCalledTimes(2);

    fireEvent.click(bar);
    expect(window.location.hash).toBe('#/jobs?backend=mpm&job=job-4ed2eadf');
  });

  it('stops polling after 2 consecutive detail failures or missing purged jobs while tolerating single transient hiccups', async () => {
    mocks.update = { active_count: 0, connected: true, completed: [] };
    detail.mockRejectedValue(new Error('Job not found (HTTP 404)'));

    const { rerender } = render(<ChatJobProgressBar link="tianix-job:mpm:job-deadbeef" />, {
      wrapper: IntlTestWrapper,
    });

    await act(async () => {
      await Promise.resolve();
    });
    expect(detail).toHaveBeenCalledTimes(1);

    await act(async () => {
      await vi.advanceTimersByTimeAsync(2600);
    });
    expect(detail).toHaveBeenCalledTimes(2);

    // Must stop polling permanently after 2 consecutive misses (even across unrelated active_count changes).
    await act(async () => {
      await vi.advanceTimersByTimeAsync(15000);
    });
    expect(detail).toHaveBeenCalledTimes(2);

    // Switching to a new link resets backoff; a single transient miss followed by success keeps polling alive.
    detail.mockReset();
    const runningJob = {
      backend: 'mpm',
      job_id: 'job-cafebabe',
      title: 'Slope run',
      status: 'running',
      progress: 0.5,
      created_at: '2026-10-06T00:00:00Z',
      solver_name: 'MPM',
    } as ManagedJob;
    detail
      .mockResolvedValueOnce(null)
      .mockResolvedValueOnce(runningJob)
      .mockResolvedValueOnce({ ...runningJob, status: 'completed', progress: 1 });

    rerender(<ChatJobProgressBar link="tianix-job:mpm:job-cafebabe" />);
    await act(async () => {
      await Promise.resolve();
    });
    expect(detail).toHaveBeenCalledTimes(1);

    await act(async () => {
      await vi.advanceTimersByTimeAsync(2600);
    });
    expect(screen.getByTestId('chat-job-progress')).toHaveTextContent('50.0%');
    expect(detail).toHaveBeenCalledTimes(2);

    await act(async () => {
      await vi.advanceTimersByTimeAsync(2600);
    });
    expect(screen.getByTestId('chat-job-progress')).toHaveTextContent('100%');
    expect(detail).toHaveBeenCalledTimes(3);
  });

  it('backs off exponentially across 3+ transient ECONNREFUSED errors without locking pollExhausted and self-heals on recovery', async () => {
    const runningJob = {
      backend: 'mpm',
      job_id: 'job-a1b2c3d4',
      title: 'Long consolidation solve',
      status: 'running',
      progress: 0.64,
      created_at: '2026-10-06T00:00:00Z',
      solver_name: 'MPM',
    } as ManagedJob;
    const succeededJob = {
      ...runningJob,
      status: 'succeeded',
      progress: 1,
    } as ManagedJob;

    detail
      .mockRejectedValueOnce(new Error('connect ECONNREFUSED 127.0.0.1:17890'))
      .mockRejectedValueOnce(new TypeError('fetch failed'))
      .mockRejectedValueOnce(new Error('本地计算服务正在重连或暂未就绪'))
      .mockResolvedValueOnce(runningJob)
      .mockResolvedValueOnce(succeededJob);

    render(<ChatJobProgressBar link="tianix-job:mpm:job-a1b2c3d4" />, {
      wrapper: IntlTestWrapper,
    });

    await act(async () => {
      await Promise.resolve();
    });
    expect(detail).toHaveBeenCalledTimes(1);

    // 1st transient failure -> retry at 2500ms
    await act(async () => {
      await vi.advanceTimersByTimeAsync(2600);
    });
    expect(detail).toHaveBeenCalledTimes(2);

    // 2nd transient failure -> exponential backoff 5000ms (must NOT permanently stop at 2 failures!)
    await act(async () => {
      await vi.advanceTimersByTimeAsync(5100);
    });
    expect(detail).toHaveBeenCalledTimes(3);

    // 3rd transient failure -> exponential backoff 10000ms -> recovers to runningJob!
    await act(async () => {
      await vi.advanceTimersByTimeAsync(10100);
    });
    expect(detail).toHaveBeenCalledTimes(4);
    expect(screen.getByTestId('chat-job-progress')).toHaveTextContent('64.0%');

    // Resumes standard 2500ms cadence once healthy and recognizes 'succeeded' terminal status
    await act(async () => {
      await vi.advanceTimersByTimeAsync(2600);
    });
    expect(detail).toHaveBeenCalledTimes(5);
    expect(screen.getByTestId('chat-job-progress')).toHaveTextContent('100%');
  });

  it.each(['timeout', '请求超时', 'The operation was aborted due to timeout'])(
    'retries plain %s and labels the raw succeeded state as complete',
    async (reason) => {
      detail.mockRejectedValueOnce(reason).mockRejectedValueOnce(new Error(reason))
        .mockResolvedValueOnce({ backend: 'mpm', job_id: 'job-abcdef', progress: 1, status: 'succeeded' });
      render(<ChatJobProgressBar link="tianix-job:mpm:job-abcdef" />, { wrapper: IntlTestWrapper });
      await act(async () => { await vi.advanceTimersByTimeAsync(7600); });
      expect(detail).toHaveBeenCalledTimes(3);
      expect(screen.getByRole('progressbar')).toHaveAccessibleName('Completed');
      expect(screen.getByTestId('chat-job-progress')).toHaveAttribute('data-job-status', 'succeeded');
      await act(async () => { await vi.advanceTimersByTimeAsync(60000); });
      expect(detail).toHaveBeenCalledTimes(3);
    }
  );

  it('resets pollExhausted and resumes polling when background monitor transitions from offline to connected', async () => {
    mocks.update = { active_count: 0, connected: false, completed: [] };
    detail.mockResolvedValue(null);

    const { rerender } = render(<ChatJobProgressBar link="tianix-job:mpm:job-feedface" />, {
      wrapper: IntlTestWrapper,
    });

    await act(async () => {
      await Promise.resolve();
    });
    await act(async () => {
      await vi.advanceTimersByTimeAsync(2600);
    });
    expect(detail).toHaveBeenCalledTimes(2);

    // Exhausted while offline
    await act(async () => {
      await vi.advanceTimersByTimeAsync(10000);
    });
    expect(detail).toHaveBeenCalledTimes(2);

    // Monitor reconnects -> self-heals immediately
    detail.mockResolvedValueOnce({
      backend: 'mpm',
      job_id: 'job-feedface',
      title: 'Recovered job',
      status: 'running',
      progress: 0.775,
      created_at: '2026-10-06T00:00:00Z',
      solver_name: 'MPM',
    } as ManagedJob);
    mocks.update = { active_count: 1, connected: true, completed: [] };
    rerender(<ChatJobProgressBar link="tianix-job:mpm:job-feedface" />);

    await act(async () => {
      await Promise.resolve();
    });
    expect(detail).toHaveBeenCalledTimes(3);
    expect(screen.getByTestId('chat-job-progress')).toHaveTextContent('77.5%');
  });
});
