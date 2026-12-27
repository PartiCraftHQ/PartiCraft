import { expect, it } from 'vitest';
import {
  duration,
  equilibriumMaxRmsSpeed,
  formatRmsSpeed,
  isEquilibrating,
  progressPercent,
  quantity,
} from './progress';
import type { ManagedJob } from './types';

const job = { status: 'running', progress: 0.12356 } as ManagedJob;
it('keeps tenths and reserves 100 percent for completed jobs', () => {
  expect(progressPercent(job)).toBe(12.4);
  expect(progressPercent({ ...job, progress: 1 })).toBe(99.9);
  expect(progressPercent({ ...job, status: 'completed' })).toBe(100);
  expect(progressPercent({ ...job, status: 'finalizing' })).toBeUndefined();
  expect(progressPercent({ ...job, progress_phase: 'finalizing' })).toBeUndefined();
  expect(progressPercent({ ...job, progress: Number.NaN })).toBeUndefined();
});
it('formats real quantities, zero values, long durations and missing data', () => {
  expect(quantity({ value: 1e-7, unit: 's' })).toBe('1e-7 s');
  expect(quantity({ value: 0, unit: 's' })).toBe('0 s');
  expect(quantity(null)).toBe('—');
  expect(duration(3661.9)).toBe('01:01:01');
  expect(duration(360000)).toBe('100:00:00');
  expect(duration(null)).toBe('—');
  expect(duration(Number.NaN)).toBe('—');
});
it('detects equilibrating phase, computes real or indeterminate percent, and formats RMS speeds for array and record payloads', () => {
  const eqByPhase = {
    status: 'running',
    progress: 0,
    progress_phase: 'equilibrating',
    progress_diagnostics: {
      equilibrium_fraction: 0.4256,
      equilibrium_rms_speeds_m_s: [1.2e-5, 4.2e-5],
    },
  } as ManagedJob;
  expect(isEquilibrating(eqByPhase)).toBe(true);
  expect(progressPercent(eqByPhase)).toBe(42.6);
  expect(equilibriumMaxRmsSpeed(eqByPhase.progress_diagnostics)).toBeCloseTo(4.2e-5);
  expect(formatRmsSpeed(eqByPhase.progress_diagnostics)).toBe('4.20e-5 m/s');

  const eqByStageRatio = {
    status: 'running',
    progress: 0,
    progress_diagnostics: {
      native_stage: 'equilibrating',
      equilibrium_time_s: 0.05,
      equilibrium_end_s: 0.2,
      equilibrium_rms_speeds_m_s: { solid: 8.5e-6, water: 2.3e-5 },
    },
  } as unknown as ManagedJob;
  expect(isEquilibrating(eqByStageRatio)).toBe(true);
  expect(progressPercent(eqByStageRatio)).toBe(25);
  expect(formatRmsSpeed(eqByStageRatio.progress_diagnostics)).toBe('2.30e-5 m/s');

  const eqIndeterminate = {
    status: 'running',
    progress: 0,
    progress_phase: 'equilibrating',
    progress_diagnostics: {
      native_stage: 'equilibrating',
      equilibrium_fraction: null,
      equilibrium_max_rms_speed_m_s: 6.1e-4,
    },
  } as ManagedJob;
  expect(progressPercent(eqIndeterminate)).toBeUndefined();
  expect(formatRmsSpeed(eqIndeterminate.progress_diagnostics)).toBe('6.10e-4 m/s');
});
