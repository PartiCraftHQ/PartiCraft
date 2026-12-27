import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { IntlProvider } from 'react-intl';
import { beforeEach, expect, it, vi } from 'vitest';
import { IntlTestWrapper } from '../../i18n/test-utils';
import zhCnMessages from '../../i18n/messages/zh-CN.json';
import type { ManagedJob, JobQuery } from '../../jobs/types';
import { clearJobsPageCache, readJobsPageCache } from '../../jobs/jobsPageCache';
import JobsPage, { elapsed, formatSolverDisplay } from './JobsPage';

const mocks = vi.hoisted(() => ({
  params: new URLSearchParams(),
  update: { active_count: 0, connected: true, completed: [] },
  navigate: vi.fn(),
}));
vi.mock('react-router', () => ({
  useNavigate: () => mocks.navigate,
  useSearchParams: () => [mocks.params],
}));
vi.mock('../../jobs/useJobUpdates', () => ({ useJobUpdates: () => mocks.update }));
vi.mock('../../acp/sessions', () => ({ acpListSessions: async () => ({ sessions: [] }) }));
const a = {
  backend: 'mpm',
  job_id: 'job-aaa',
  title: 'Alpha',
  status: 'completed',
  solver_name: 'MPM',
  available_actions: ['metadata', 'retry'],
  created_at: '2026-10-06T00:00:00Z',
} as ManagedJob;
const b = { ...a, job_id: 'job-bbb', title: 'Beta' };
const deferred = <T,>() => {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((r) => {
    resolve = r;
  });
  return { promise, resolve };
};
beforeEach(() => {
  mocks.update = { active_count: 0, connected: true, completed: [] };
  localStorage.clear();
  clearJobsPageCache();
  Object.assign(window.electron, {
    projects: { list: vi.fn(async () => ({ projects: [] })) },
    jobs: {
      list: vi.fn(async (query: JobQuery) => ({
        jobs: query.status === 'active' ? [] : [a, b],
        total: 2,
        active_count: 0,
      })),
      detail: vi.fn(async (ref) => (ref.job_id === a.job_id ? a : b)),
      action: vi.fn(async () => ({})),
    },
  });
});

it('refreshes active metrics on monitor ticks even when the active count stays unchanged', async () => {
  let current = {
    ...a,
    title: 'Live progress',
    status: 'running',
    progress: 0.1234,
    progress_diagnostics: {
      physical_time: { value: 0.1234, unit: 's' },
      total_time: { value: 1, unit: 's' },
      step: 123,
      saved_frames: 1,
    },
  } as ManagedJob;
  mocks.update = { active_count: 1, connected: true, completed: [] };
  vi.mocked(window.electron.jobs.list).mockImplementation(async (query) => ({
    jobs: query?.status === 'active' ? [current] : [],
    total: 1,
    active_count: 1,
  }));
  vi.mocked(window.electron.jobs.detail).mockImplementation(async () => current);
  const { rerender } = render(<JobsPage />, { wrapper: IntlTestWrapper });
  expect(await screen.findByRole('progressbar')).toHaveAttribute('aria-valuetext', '12.3%');
  current = { ...current, progress: 0.2345, samples: [{ dt: 0.0025, iterations: 13, residual: 1.4e-7 }] } as ManagedJob;
  mocks.update = { ...mocks.update };
  rerender(<JobsPage />);
  await waitFor(() => expect(screen.getByRole('progressbar')).toHaveAttribute('aria-valuetext', '23.5%'));
  expect(screen.getByRole('complementary')).toHaveTextContent('2.5 ms');
  fireEvent.click(screen.getByRole('button', { name: current.title }));
  expect(within(await screen.findByRole('dialog')).getByRole('progressbar')).toHaveAttribute('aria-valuetext', '23.5%');
  current = {
    ...current,
    status: 'finalizing',
    progress: null,
    progress_diagnostics: { ...current.progress_diagnostics, native_stage: 'registering_results' },
  };
  mocks.update = { ...mocks.update };
  rerender(<JobsPage />);
  await waitFor(() => expect(screen.getAllByText('Registering result files')).toHaveLength(2));
  expect(screen.queryByText('99%')).not.toBeInTheDocument();
});

it('a slower previous detail request cannot replace the latest selected job', async () => {
  const alpha = deferred<ManagedJob>(),
    beta = deferred<ManagedJob>();
  vi.mocked(window.electron.jobs.detail).mockImplementation((ref) =>
    ref.job_id === a.job_id ? alpha.promise : beta.promise
  );
  render(<JobsPage />, { wrapper: IntlTestWrapper });
  fireEvent.click(await screen.findByRole('button', { name: 'Alpha' }));
  fireEvent.click(screen.getByRole('button', { name: 'Beta' }));
  await act(async () => beta.resolve(b));
  expect(screen.getByRole('textbox', { name: 'Job' })).toHaveValue('Beta');
  await act(async () => alpha.resolve(a));
  expect(screen.getByRole('textbox', { name: 'Job' })).toHaveValue('Beta');
});

it('closing details while saving cannot reopen the drawer when the refresh resolves', async () => {
  render(<JobsPage />, { wrapper: IntlTestWrapper });
  fireEvent.click(await screen.findByRole('button', { name: 'Alpha' }));
  await screen.findByRole('dialog');
  const updated = deferred<ManagedJob>();
  vi.mocked(window.electron.jobs.detail).mockReturnValue(updated.promise);
  fireEvent.click(screen.getByRole('button', { name: 'Save name' }));
  await waitFor(() => expect(window.electron.jobs.detail).toHaveBeenCalledTimes(2));
  fireEvent.click(screen.getByRole('button', { name: 'Close' }));
  await act(async () => updated.resolve(a));
  expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
});

it('recovers a removed project filter and clamps an empty last page', async () => {
  localStorage.setItem('tianix.jobs.filters', JSON.stringify({ projectId: 'deleted', offset: 60 }));
  render(<JobsPage />, { wrapper: IntlTestWrapper });
  await waitFor(() =>
    expect(window.electron.jobs.list).toHaveBeenCalledWith(
      expect.objectContaining({ projectId: undefined, offset: 0 })
    )
  );
  expect(await screen.findByRole('button', { name: 'Alpha' })).toBeTruthy();
});

it('deduplicates rapid retry clicks before React has rendered the disabled state', async () => {
  render(<JobsPage />, { wrapper: IntlTestWrapper });
  fireEvent.click(await screen.findByRole('button', { name: 'Alpha' }));
  const retry = await screen.findByRole('button', { name: 'Retry' });
  const action = deferred<unknown>();
  vi.mocked(window.electron.jobs.action).mockReturnValue(action.promise);
  act(() => {
    retry.click();
    retry.click();
  });
  expect(window.electron.jobs.action).toHaveBeenCalledTimes(1);
  await act(async () => action.resolve({}));
});

it('selects the returned retry job and refreshes the list without modifying the source', async () => {
  const retried = {
    ...a,
    job_id: 'job-cccc',
    title: 'Alpha（重试）',
    status: 'queued',
    available_actions: ['metadata', 'cancel'],
  } as ManagedJob;
  vi.mocked(window.electron.jobs.action).mockImplementation(async () => {
    vi.mocked(window.electron.jobs.list).mockImplementation(async (query) => ({
      jobs: query?.status === 'active' ? [retried] : [a, b],
      total: 2,
      active_count: 1,
    }));
    return retried;
  });
  render(<JobsPage />, { wrapper: IntlTestWrapper });
  fireEvent.click(await screen.findByRole('button', { name: 'Alpha' }));
  fireEvent.click(await screen.findByRole('button', { name: 'Retry' }));
  expect(await screen.findByRole('textbox', { name: 'Job' })).toHaveValue(retried.title);
  expect(await screen.findByRole('button', { name: retried.title })).toBeVisible();
  expect(screen.getByRole('button', { name: 'Alpha' })).toBeVisible();
  expect(window.electron.jobs.action).toHaveBeenCalledWith(a, 'retry', {
    idempotency_key: expect.any(String),
  });
});

it('shows revalidation errors and reuses a retry nonce after a failed request', async () => {
  vi.mocked(window.electron.jobs.action).mockRejectedValue(
    new Error(
      'Error invoking remote method: 原作业的冻结校验已无法提交。请在对话中重新校验后提交。'
    )
  );
  render(<JobsPage />, { wrapper: IntlTestWrapper });
  fireEvent.click(await screen.findByRole('button', { name: 'Alpha' }));
  fireEvent.click(await screen.findByRole('button', { name: 'Retry' }));
  expect((await screen.findAllByRole('alert'))[0]).toHaveTextContent('请在对话中重新校验后提交');
  const key = vi.mocked(window.electron.jobs.action).mock.calls[0][2]?.idempotency_key;
  await waitFor(() => expect(screen.getByRole('button', { name: 'Retry' })).toBeEnabled());
  fireEvent.click(screen.getByRole('button', { name: 'Retry' }));
  await waitFor(() => expect(window.electron.jobs.action).toHaveBeenCalledTimes(2));
  expect(vi.mocked(window.electron.jobs.action).mock.calls[1][2]?.idempotency_key).toBe(key);
});

it('offers only local metadata for historical jobs and no unadvertised MPM mutations', async () => {
  const legacy = { ...a, available_actions: ['metadata'] } as ManagedJob;
  vi.mocked(window.electron.jobs.detail).mockResolvedValue(legacy);
  render(<JobsPage />, { wrapper: IntlTestWrapper });
  fireEvent.click(await screen.findByRole('button', { name: 'Alpha' }));
  expect(await screen.findByRole('button', { name: 'Save name' })).toBeVisible();
  expect(screen.getByRole('button', { name: 'Archive' })).toBeVisible();
  expect(screen.queryByRole('button', { name: 'Retry' })).not.toBeInTheDocument();
  expect(screen.queryByRole('button', { name: 'Cancel' })).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole('button', { name: 'Close' }));
  vi.mocked(window.electron.jobs.detail).mockResolvedValue({ ...a, available_actions: undefined });
  fireEvent.click(screen.getByRole('button', { name: 'Alpha' }));
  await screen.findByRole('dialog');
  expect(screen.queryByRole('button', { name: 'Save name' })).not.toBeInTheDocument();
  expect(screen.queryByRole('button', { name: 'Archive' })).not.toBeInTheDocument();
});

it('localizes an untranslated operation error', async () => {
  vi.mocked(window.electron.jobs.action).mockRejectedValue(new Error('Upstream request failed'));
  render(<JobsPage />, { wrapper: IntlTestWrapper });
  fireEvent.click(await screen.findByRole('button', { name: 'Alpha' }));
  fireEvent.click(await screen.findByRole('button', { name: 'Retry' }));
  expect((await screen.findAllByRole('alert'))[0]).toHaveTextContent(
    'The action failed. Try again later or check the compute service diagnostics.'
  );
});

it('supports pausing a running MPM job and resuming a paused MPM job', async () => {
  let activeJob: ManagedJob = {
    ...a,
    job_id: 'job-pause-resume',
    title: '三维流固耦合算例',
    status: 'running',
    progress: 0.42,
    available_actions: ['metadata', 'pause', 'cancel'],
  };
  mocks.update = { active_count: 1, connected: true, completed: [] };
  vi.mocked(window.electron.jobs.list).mockImplementation(async (query?: JobQuery) => ({
    jobs: query?.status === 'active' ? [activeJob] : [],
    total: query?.status === 'active' ? 1 : 0,
    active_count: 1,
  }));
  vi.mocked(window.electron.jobs.detail).mockImplementation(async () => activeJob);
  vi.mocked(window.electron.jobs.action).mockImplementation(async (_ref, act) => {
    if (act === 'pause') {
      activeJob = {
        ...activeJob,
        status: 'paused',
        available_actions: ['metadata', 'resume', 'cancel'],
      };
    } else if (act === 'resume') {
      activeJob = {
        ...activeJob,
        status: 'running',
        available_actions: ['metadata', 'pause', 'cancel'],
      };
    }
    return activeJob;
  });

  render(<JobsPage />, { wrapper: IntlTestWrapper });
  const pauseBtn = await screen.findByRole('button', { name: 'Pause' });
  expect(pauseBtn).toBeVisible();
  fireEvent.click(pauseBtn);

  await waitFor(() =>
    expect(window.electron.jobs.action).toHaveBeenCalledWith(
      expect.objectContaining({ job_id: 'job-pause-resume' }),
      'pause',
      {}
    )
  );
  expect(await screen.findByText('Paused')).toBeVisible();
  const resumeBtn = await screen.findByRole('button', { name: 'Resume' });
  fireEvent.click(resumeBtn);

  await waitFor(() =>
    expect(window.electron.jobs.action).toHaveBeenCalledWith(
      expect.objectContaining({ job_id: 'job-pause-resume' }),
      'resume',
      {}
    )
  );
});

it('renders cancel action as 中断任务 in zh-CN and deduplicates repeated solver version', async () => {
  const flatZhMessages = Object.fromEntries(
    Object.entries(zhCnMessages).map(([id, entry]) => [id, entry.defaultMessage])
  );
  const runningJob: ManagedJob = {
    ...a,
    job_id: 'job-zh-1',
    title: '泥石流流固耦合',
    status: 'running',
    progress_diagnostics: { native_stage: 'gmres', stage_elapsed_seconds: 1.1, eta_seconds: 130 },
    solver_name: '统一隐式流固耦合 MPM 1.0.0',
    solver_version: '1.0.0',
    available_actions: ['metadata', 'cancel'],
  };
  mocks.update = { active_count: 1, connected: true, completed: [] };
  vi.mocked(window.electron.jobs.list).mockImplementation(async (query?: JobQuery) => ({
    jobs: query?.status === 'active' ? [runningJob] : [],
    total: query?.status === 'active' ? 1 : 0,
    active_count: 1,
  }));
  vi.mocked(window.electron.jobs.detail).mockResolvedValue(runningJob);

  render(
    <IntlProvider locale="zh-CN" messages={flatZhMessages}>
      <JobsPage />
    </IntlProvider>
  );

  const cardInterruptBtn = await screen.findByRole('button', { name: '中断任务' });
  const card = screen.getByRole('article');
  for (const label of ['时间步长 Δt', '求解迭代', '收敛残差', '已用', '预计剩余', '约 2 分 10 秒'])
    expect(card).toHaveTextContent(label);
  expect(card).not.toHaveTextContent(/gmres|步数|已保存帧数|最新帧时间|VRAM|RAM/);
  expect(cardInterruptBtn).toBeVisible();
  expect(screen.queryByRole('button', { name: '取消' })).not.toBeInTheDocument();
  const badge = screen.getByTestId('job-status-badge');
  expect(badge.className).toContain('rounded-full');
  expect(badge.className).not.toContain('border-l-2');
  expect(badge.querySelector('.rounded-full')).toBeNull();

  fireEvent.click(screen.getByRole('button', { name: runningJob.title }));
  const drawer = await screen.findByRole('dialog');
  expect(within(drawer).getByRole('button', { name: '中断任务' })).toBeVisible();
  expect(within(drawer).getByText('统一隐式流固耦合 MPM 1.0.0')).toBeVisible();
  expect(within(drawer).queryByText('统一隐式流固耦合 MPM 1.0.0 1.0.0')).not.toBeInTheDocument();
  expect(formatSolverDisplay('统一隐式流固耦合 MPM 1.0.0', '1.0.0')).toBe(
    '统一隐式流固耦合 MPM 1.0.0'
  );
  expect(formatSolverDisplay('MPM', '1.0.0')).toBe('MPM 1.0.0');
  expect(formatSolverDisplay('MPM', 'bundled')).toBe('MPM');
});

it('shows friendly reconnect banner with retry button on jobs:list fetch failed error', async () => {
  vi.mocked(window.electron.jobs.list).mockRejectedValueOnce(
    new Error(
      "Error invoking remote method 'jobs:list': Error: mpm: TypeError: fetch failed compute: TypeError: fetch failed"
    )
  );
  vi.mocked(window.electron.jobs.list).mockRejectedValueOnce(
    new Error(
      "Error invoking remote method 'jobs:list': Error: mpm: TypeError: fetch failed compute: TypeError: fetch failed"
    )
  );
  render(<JobsPage />, { wrapper: IntlTestWrapper });

  const alert = await screen.findByRole('alert');
  expect(alert).not.toHaveTextContent('TypeError: fetch failed');
  expect(alert).toHaveTextContent('reconnecting or unavailable');

  vi.mocked(window.electron.jobs.list).mockImplementation(async (query?: JobQuery) => ({
    jobs: query?.status === 'active' ? [] : [a],
    total: query?.status === 'active' ? 0 : 1,
    active_count: 0,
  }));
  fireEvent.click(screen.getByRole('button', { name: 'Retry connection' }));
  expect(await screen.findByRole('button', { name: 'Alpha' })).toBeVisible();
  expect(screen.queryByRole('alert')).not.toBeInTheDocument();
});

it('resubmits a historical job without source_path via snapshot and shows confirmation notice', async () => {
  const historicalNoSource: ManagedJob = {
    ...a,
    job_id: 'job-hist-nosrc',
    title: '历史快照算例',
    status: 'interrupted',
    source_path: undefined,
    available_actions: ['metadata', 'retry'],
  };
  const retriedJob: ManagedJob = {
    ...historicalNoSource,
    job_id: 'job-hist-new',
    title: '历史快照算例（重试）',
    status: 'queued',
    available_actions: ['metadata', 'cancel'],
  };
  vi.mocked(window.electron.jobs.list).mockImplementation(async (query?: JobQuery) => ({
    jobs: query?.status === 'active' ? [] : [historicalNoSource],
    total: query?.status === 'active' ? 0 : 1,
    active_count: 0,
  }));
  vi.mocked(window.electron.jobs.detail).mockResolvedValue(historicalNoSource);
  vi.mocked(window.electron.jobs.action).mockResolvedValue(retriedJob);

  render(<JobsPage />, { wrapper: IntlTestWrapper });
  fireEvent.click(await screen.findByRole('button', { name: historicalNoSource.title }));
  const drawer = await screen.findByRole('dialog');
  expect(within(drawer).getAllByText('File unavailable').length).toBeGreaterThan(0);

  fireEvent.click(within(drawer).getByRole('button', { name: 'Retry' }));
  expect(await within(drawer).findByRole('status')).toHaveTextContent('Resubmitted as a new job.');
  expect(within(drawer).getByRole('textbox', { name: 'Job' })).toHaveValue(retriedJob.title);
});

it('keeps the accepted attempt in the active cache and drawer across old failures', async () => {
  const current: ManagedJob = { ...a, status: 'cancel_requested', event_seq: 7,
    progress_diagnostics: { attempt: 2 } };
  let row = current;
  const stale: ManagedJob = { ...current, status: 'failed', event_seq: 99,
    progress_diagnostics: { attempt: 1 } };
  mocks.update = { active_count: 1, connected: true, completed: [] };
  vi.mocked(window.electron.jobs.list).mockImplementation(async query => ({
    jobs: query?.status === 'active' ? [row] : [stale], total: 1, active_count: 1,
  }));
  vi.mocked(window.electron.jobs.detail).mockImplementation(async () => row);
  const { rerender } = render(<JobsPage />, { wrapper: IntlTestWrapper });
  const open = await screen.findByRole('button', { name: 'Alpha' });
  await waitFor(() => expect(screen.getAllByRole('button', { name: 'Alpha' })).toHaveLength(1));
  row = stale;
  fireEvent.click(open);
  const dialog = await screen.findByRole('dialog');
  expect(dialog).toHaveTextContent('Cancelling');
  row = { ...current, status: 'failed', event_seq: 6 };
  mocks.update = { ...mocks.update };
  await act(async () => rerender(<JobsPage />));
  expect(readJobsPageCache({}).active).toEqual([current]);
  expect(dialog).toHaveTextContent('Cancelling');
  row = { ...current, status: 'running', event_seq: 1, progress_diagnostics: { attempt: 3 } };
  mocks.update = { ...mocks.update };
  await act(async () => rerender(<JobsPage />));
  expect(readJobsPageCache({}).active).toEqual([row]);
  expect(dialog).not.toHaveTextContent('Cancelling');
});

it('distinguishes queued, pending, and cancelling without waiting for a detail refresh', async () => {
  const job: ManagedJob = { ...a, status: 'queued', available_actions: ['cancel'],
    progress_diagnostics: { attempt: 1, queue_position: 2, queue_reason: 'device_busy' } };
  vi.mocked(window.electron.jobs.list).mockImplementation(async query => ({
    jobs: query?.status === 'active' ? [job] : [], total: 1, active_count: 1,
  }));
  const response = deferred<unknown>();
  vi.mocked(window.electron.jobs.action).mockReturnValue(response.promise);
  render(<JobsPage />, { wrapper: IntlTestWrapper });
  expect(await screen.findByTitle('Queued #2 · Device busy')).toHaveTextContent('Queued');
  const button = screen.getByRole('button', { name: 'Cancel' });
  act(() => { button.click(); button.click(); });
  expect(window.electron.jobs.action).toHaveBeenCalledOnce();
  expect(screen.getByText('Sending cancellation…')).toBeVisible();
  await act(async () => response.resolve({ ...job, status: 'cancel_requested',
    progress_diagnostics: { attempt: 1, worker_state: 'reaped',
      lifecycle: { drained: '2026-12-12T10:43:12Z' } } }));
  expect(
    await screen.findByTitle('Cancelling · Draining · Worker reaped · Device release unconfirmed')
  ).toHaveTextContent('Cancelling');
  expect(screen.queryByRole('button', { name: 'Cancel' })).toBeNull();
  expect(screen.queryByText('Cancelled')).toBeNull();
});

it.each([0, 96])('warns only on low VRAM, independent of GPU utilization (%i)', async load => {
  const geometry = window.electron.geometry;
  try {
    Object.assign(window.electron, { geometry: { resourceHealth: async () => ({ observed_at: Date.now() / 1000,
      gpus: [{ index: 3, available_bytes: load ? 6 * 2 ** 30 : 2 ** 28, total_bytes: 8 * 2 ** 30, utilization: load }],
    }) } });
    render(<IntlTestWrapper><JobsPage /></IntlTestWrapper>);
    expect(await screen.findByText('Alpha')).toBeVisible();
    if (load) expect(screen.queryByText(/GPU 3/)).not.toBeInTheDocument();
    else expect(await screen.findByText(/GPU 3 low VRAM/)).toBeVisible();
  } finally {
    Object.assign(window.electron, { geometry });
  }
});

it('aligns succeeded terminal jobs, supports paused status filtering, and freezes elapsed time while paused', async () => {
  const succeededJob: ManagedJob = {
    ...a,
    job_id: 'job-succeeded-1',
    title: 'Succeeded run',
    status: 'succeeded',
    sessionId: 'sess-1',
    started_at: '2026-10-06T00:00:00Z',
    finished_at: '2026-10-06T00:02:05Z',
  };
  const pausedJob: ManagedJob = {
    ...a,
    job_id: 'job-paused-1',
    title: 'Paused consolidation',
    status: 'paused',
    started_at: '2026-10-06T00:00:00Z',
    updated_at: '2026-10-06T01:15:30Z',
    available_actions: ['metadata', 'resume', 'cancel'],
  };
  const runningJob: ManagedJob = {
    ...a,
    job_id: 'job-running-1',
    title: 'Running impact',
    status: 'running',
    started_at: '2026-10-06T00:00:00Z',
    progress_diagnostics: { elapsed_seconds: 95.8 },
  };

  expect(elapsed(runningJob)).toBe('00:01:35');
  expect(elapsed(pausedJob)).toBe('01:15:30');
  expect(elapsed(succeededJob)).toBe('00:02:05');

  localStorage.setItem('tianix.jobs.filters', JSON.stringify({ status: 'paused' }));
  vi.mocked(window.electron.jobs.list).mockImplementation(async (query?: JobQuery) => ({
    jobs:
      query?.status === 'active'
        ? [runningJob, pausedJob]
        : query?.status === 'paused'
          ? [pausedJob]
          : [succeededJob],
    total: 1,
    active_count: 2,
  }));
  vi.mocked(window.electron.jobs.detail).mockResolvedValue(succeededJob);

  const { unmount } = render(<JobsPage />, { wrapper: IntlTestWrapper });
  expect(await screen.findByRole('button', { name: 'Paused consolidation' })).toBeVisible();
  expect(screen.queryByRole('button', { name: 'Running impact' })).not.toBeInTheDocument();
  unmount();

  localStorage.clear();
  clearJobsPageCache();
  vi.mocked(window.electron.jobs.list).mockImplementation(async (query?: JobQuery) => ({
    jobs: query?.status === 'active' ? [] : [succeededJob],
    total: query?.status === 'active' ? 0 : 1,
    active_count: 0,
  }));
  render(<JobsPage />, { wrapper: IntlTestWrapper });
  expect(await screen.findByRole('button', { name: 'Succeeded run' })).toBeVisible();
  expect(screen.getByRole('button', { name: 'View results' })).toBeVisible();
  fireEvent.click(screen.getByRole('button', { name: 'Succeeded run' }));
  const drawer = await screen.findByRole('dialog');
  expect(within(drawer).getByRole('button', { name: 'View results' })).toBeVisible();
});
