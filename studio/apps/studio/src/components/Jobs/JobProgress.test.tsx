import { appendFile, mkdir, mkdtemp, rm, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import path from 'node:path';
import { render, screen, within } from '@testing-library/react';
import { expect, it } from 'vitest';
import { IntlTestWrapper } from '../../i18n/test-utils';
import type { ManagedJob } from '../../jobs/types';
import { withJobHistory } from '../../jobs/jobHistory';
import JobProgress, { JobCurves } from './JobProgress';

const job: ManagedJob = {
  backend: 'mpm',
  workspace_id: 'ws-1',
  job_id: 'job-abc',
  created_at: '',
  solver_name: 'MPM',
  title: 'Short case',
  status: 'running',
  progress: 0.12345,
  progress_diagnostics: {
    physical_time: { value: 0.12345, unit: 's' },
    total_time: { value: 1, unit: 's' },
    step: 123,
    time_step: { value: 0.001, unit: 's' },
    elapsed_seconds: 12,
    eta_seconds: 80,
    native_stage: 'gmres',
    stage_elapsed_seconds: 1.1,
    saved_frames: 2,
    latest_frame_time: { value: 0.1, unit: 's' },
    gpu_pool_used_bytes: 1e9,
    host_commit_bytes: 2e9,
  },
};

it('shows progress and timing without solver diagnostics, then finalization and completion', () => {
  const { rerender } = render(<JobProgress job={job} />, { wrapper: IntlTestWrapper });
  const progress = screen.getByTestId('job-progress');
  expect(screen.getByRole('progressbar')).toHaveAttribute('aria-valuenow', '12.3');
  for (const value of ['12.3%', '0.12345 s', '1 s', '00:12', '~1 min 20 s']) expect(progress).toHaveTextContent(value);
  expect(progress).not.toHaveTextContent(/gmres|1.1 s|Steps|Δt|Saved frames|Latest frame|VRAM|RAM/i);
  rerender(
    <JobProgress
      job={{
        ...job,
        status: 'finalizing',
        progress: 0.999,
        progress_diagnostics: { ...job.progress_diagnostics, native_stage: 'generating_outputs' },
      }}
    />
  );
  expect(screen.getByText('Generating curves and animations')).toBeVisible();
  expect(screen.getByRole('progressbar')).not.toHaveAttribute('aria-valuenow');
  expect(progress).not.toHaveTextContent(/99.9%|~1 min/);
  rerender(<JobProgress job={{ ...job, status: 'completed', progress: 1 }} />);
  expect(progress).toHaveTextContent('100.0%');
});

it('uses equilibrium time and only reports a percentage for a known fraction', () => {
  const eq = { ...job, progress_phase: 'equilibrating', progress: 0 };
  const { rerender } = render(
    <JobProgress
      job={{
        ...eq,
        progress_diagnostics: {
          equilibrium_time_s: 0.08,
          equilibrium_end_s: 0.2,
          equilibrium_fraction: 0.4,
        },
      }}
    />,
    { wrapper: IntlTestWrapper }
  );
  expect(screen.getByTestId('job-progress')).toHaveTextContent('0.08 s/0.2 s');
  expect(screen.getByRole('progressbar')).toHaveAttribute('aria-valuenow', '40');
  rerender(<JobProgress job={{ ...eq, progress_diagnostics: { equilibrium_time_s: 0.12 } }} />);
  expect(screen.getByText('Equilibrating')).toBeVisible();
  expect(screen.getByRole('progressbar')).not.toHaveAttribute('aria-valuenow');
});

it.each(['queued', 'preparing'])('keeps %s at zero with three aligned empty plots', (status) => {
  const waiting = { ...job, status, progress: undefined, samples: [{ dt: 1, iterations: 1, residual: 1 }] };
  render(
    <>
      <JobProgress job={waiting} />
      <JobCurves job={waiting} />
    </>,
    { wrapper: IntlTestWrapper }
  );
  const rail = screen.getByRole('progressbar');
  expect(rail).toHaveAttribute('aria-valuenow', '0');
  expect(rail.firstElementChild).toHaveStyle({ width: '0%' });
  expect(screen.getByTestId('job-progress')).toHaveTextContent('0%');
  expect(screen.getByTestId('job-progress')).toHaveTextContent('Remaining—');
  const charts = screen.getByRole('complementary');
  expect(within(charts).getAllByText('—')).toHaveLength(3);
  for (const title of ['Time step Δt', 'Iterations', 'Residual']) {
    const plot = within(charts).getByText(title).closest('section')!.querySelector('line')!.ownerSVGElement!;
    expect(plot.querySelectorAll('line')).toHaveLength(3);
    expect(plot.querySelector('path, circle')).toBeNull();
  }
});

it('plots the latest complete solver steps from a bounded history.csv tail', async ({ onTestFinished }) => {
  const root = await mkdtemp(path.join(tmpdir(), 'job-curves-'));
  onTestFinished(() => rm(root, { recursive: true, force: true }));
  const output = path.join(root, 'workspaces', job.workspace_id!, 'jobs', job.job_id, 'output');
  await mkdir(output, { recursive: true });
  const file = path.join(output, 'history.csv');
  await writeFile(
    file,
    'time_s,step,dt_s,retries,newton_iterations,linear_iterations,scaled_residual\r\n0,0,0,0,0,0,0\r\n'
  );
  const { rerender } = render(<JobCurves job={await withJobHistory(root, job)} />, { wrapper: IntlTestWrapper });
  expect(screen.getAllByText('—')).toHaveLength(3);
  await appendFile(
    file,
    Array.from({ length: 5000 }, (_, i) => `${i + 1},${i + 1},0.001,0,2,8,1e-4\r\n`).join('') +
      '5.002,5001,0.002,0,3,12,1e-5\r\n5.0045,5002,0.0025,0,4,14,1.4e-7\r\n5.01,5003,0.006,0,5,20,1.0'
  );
  const running = await withJobHistory(root, job);
  expect(running.samples).toHaveLength(120);
  rerender(<JobCurves job={running} />);
  const charts = screen.getByRole('complementary');
  expect(charts).toHaveTextContent('2.5 ms');
  expect(charts).toHaveTextContent('14');
  expect(charts).toHaveTextContent('1.4×10');
  expect(charts.querySelector('sup')).toHaveTextContent('-7');
  expect(charts.querySelectorAll('path[d*="C"][stroke="currentColor"]')).toHaveLength(3);
  expect(charts.querySelectorAll('linearGradient')).toHaveLength(3);
  expect(charts.querySelectorAll('circle')).toHaveLength(6);
  await appendFile(file, 'e-8\r\n');
  rerender(<JobCurves job={await withJobHistory(root, { ...job, status: 'paused' })} />);
  expect(charts.querySelector('sup')).toHaveTextContent('-8');
  expect(charts.querySelector('circle')).toBeNull();
});
