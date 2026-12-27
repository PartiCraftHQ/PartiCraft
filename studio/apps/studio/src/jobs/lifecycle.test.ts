import { expect, it } from 'vitest';
import type { ManagedJob } from './types';
import { lifecycleText, jobDiagnostics, newerJob, resourceEstimates } from './lifecycle';

it('protects a cancellation from stale attempts and events, preserving failure priority', () => {
  const job = {
    job_id: 'j',
    status: 'cancel_requested',
    event_seq: 7,
    progress_diagnostics: { attempt: 2 },
  };
  expect(newerJob(job, { ...job, status: 'failed', event_seq: 6 })).toBe(job);
  expect(newerJob(job, { ...job, status: 'failed', progress_diagnostics: { attempt: 1 } })).toBe(
    job
  );
  expect(newerJob(job, { ...job, status: 'failed', event_seq: 8 }).status).toBe('failed');
  expect(
    newerJob(job, { ...job, status: 'queued', progress_diagnostics: { attempt: 3 } }).status
  ).toBe('queued');
  expect(lifecycleText({ job_id: 'j', status: 'cancel_requested' }, true)).not.toContain('已释放');
  expect(jobDiagnostics(job, false)).toBe('');
});

it('formats valid resource estimates concisely without disclaimers and omits empty entries', () => {
  const job = {
    job_id: 'j',
    status: 'running',
    estimate: {
      resources: {
        host_commit: { expected_bytes: 2 ** 20, upper_bytes: 2 ** 21, confidence: 'low' },
        device_reserved: { lower_bytes: 0, confidence: 'low' },
        disk: { confidence: 'low' },
      },
    },
    progress_diagnostics: { gpu_pool_used_bytes: 2 ** 20, gpu_pool_reserved_bytes: 2 ** 21 },
  } as ManagedJob;

  expect(resourceEstimates(job, false)).toEqual([
    ['Host memory', '1.00 MiB – 2.00 MiB'],
    ['GPU reserved', '0.00 MiB'],
  ]);
  expect(resourceEstimates(job, true)).toEqual([
    ['主机内存', '1.00 MiB – 2.00 MiB'],
    ['显存保留', '0.00 MiB'],
  ]);
  // Running jobs without error emit no noisy telemetry dump in diagnostics
  expect(jobDiagnostics(job, false)).toBe('');
});

it('shows concise single-line failure diagnostics only when an error is present', () => {
  const diagnostics = (memory_budget: unknown, zh = true) =>
    jobDiagnostics(
      {
        job_id: 'j',
        status: 'failed',
        error: { code: 'RESOURCE_BUDGET_EXCEEDED', details: { memory_budget } },
      } as ManagedJob,
      zh
    );

  expect(
    diagnostics({
      resource: 'vram',
      required_bytes: 1025,
      budget_bytes: 1024,
      limiting_source: 'pool_limit',
    })
  ).toBe('RESOURCE_BUDGET_EXCEEDED · VRAM · 需要 1025 B / 可用 1024 B · 内存池上限');

  expect(
    diagnostics(
      {
        resource: 'vram',
        required_bytes: 1,
        budget_bytes: 0,
        limiting_source: 'device_headroom',
      },
      false
    )
  ).toBe('RESOURCE_BUDGET_EXCEEDED · VRAM · 1 B required / 0 B available · Device headroom');

  expect(diagnostics({ resource: 'ram', required_bytes: 17 })).toBe(
    'RESOURCE_BUDGET_EXCEEDED · RAM · 需要 17 B'
  );

  for (const invalid of [-1, 0.5, '0', NaN, Infinity, 2 ** 53, null]) {
    expect(
      diagnostics({
        resource: 'other',
        required_bytes: invalid,
        budget_bytes: invalid,
        limiting_source: 'other',
      })
    ).toBe('RESOURCE_BUDGET_EXCEEDED');
  }
  for (const absent of [null, undefined, [], 'invalid']) {
    expect(diagnostics(absent)).toBe('RESOURCE_BUDGET_EXCEEDED');
  }
});

it('omits defensive GPU uncertainty prose and heartbeat timestamps from diagnostics', () => {
  const job = {
    job_id: 'j',
    status: 'running',
    progress_diagnostics: {
      whole_device_memory_status: 'query_failed',
      external_gpu_usage_uncertain: true,
      heartbeat_at: '2026-12-12T10:00:00Z',
    },
  };
  expect(jobDiagnostics(job, true)).toBe('');
  expect(jobDiagnostics(job, false)).toBe('');
});

it('omits redundant active-worker boilerplate while keeping engineering stage progress', () => {
  expect(
    lifecycleText(
      { job_id: 'j', status: 'running', progress_diagnostics: { worker_state: 'active' } },
      true
    )
  ).toBe('');
  expect(
    lifecycleText(
      { job_id: 'j', status: 'running', progress_diagnostics: { worker_state: 'active' } },
      false
    )
  ).toBe('');
  expect(
    lifecycleText(
      {
        job_id: 'j',
        status: 'running',
        progress_diagnostics: {
          worker_state: 'active',
          native_stage: 'equilibrating',
          stage_fraction: 0.4,
          stage_elapsed_seconds: 9,
        },
      },
      true
    )
  ).toBe('地应力平衡 · 40.0% · 9.0 s');
  expect(
    lifecycleText(
      {
        job_id: 'j',
        status: 'running',
        progress_diagnostics: { worker_state: 'active', native_stage: 'equilibrating' },
      },
      true
    )
  ).toBe('');
});
