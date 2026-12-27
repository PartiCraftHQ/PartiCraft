import { expect, it } from 'vitest';
import { resourceSeverity } from './resourceSeverity';
import type { ResourceHealthState } from './types';
const GiB = 1024 ** 3;
const health = (memory = 8, disk = 30): ResourceHealthState => ({
  observed_at: 1,
  gpus: [{ index: 0, used_bytes: GiB, available_bytes: 7 * GiB, total_bytes: 8 * GiB, utilization: 20 }],
  memory: { total_bytes: 64 * GiB, available_bytes: memory * GiB },
  disk: { total_bytes: 1000 * GiB, available_bytes: disk * GiB, volume: 'F:\\' },
});
it('reports warning and critical pressure independently for RAM and project storage', () => {
  expect(resourceSeverity(health()).level).toBe('normal');
  expect(resourceSeverity(health(3)).level).toBe('warning');
  expect(resourceSeverity(health(0.4)).level).toBe('critical');
  expect(resourceSeverity(health(8, 8)).level).toBe('warning');
  expect(resourceSeverity(health(8, 1)).level).toBe('critical');
});
it('keeps missing or invalid counters unknown without masking a known critical condition', () => {
  expect(resourceSeverity(null).level).toBe('unknown');
  expect(resourceSeverity({ ...health(), disk: null }).level).toBe('unknown');
  expect(resourceSeverity({ ...health(0.4), disk: null }).level).toBe('critical');
  expect(
    resourceSeverity({ ...health(), memory: { total_bytes: Infinity, available_bytes: 2 * GiB } })
      .memory.level
  ).toBe('unknown');
  expect(
    resourceSeverity({ ...health(), memory: { total_bytes: GiB, available_bytes: 2 * GiB } }).memory
      .level
  ).toBe('unknown');
});

it('keeps every device independent and never treats missing VRAM as sufficient', () => {
  const card = health().gpus![0];
  const low = { ...card, index: 1, available_bytes: GiB, used_bytes: 7 * GiB, utilization: 0 };
  expect(resourceSeverity({ ...health(), gpus: [card, low] }).level).toBe('warning');
  expect(resourceSeverity({ ...health(), gpus: [card, { ...low, available_bytes: 0 }] }).level).toBe('critical');
  expect(resourceSeverity({ ...health(), gpus: [card, { ...low, available_bytes: null }] }).level).toBe('unknown');
  expect(resourceSeverity({ ...health(), gpus: null }).level).toBe('unknown');
  expect(resourceSeverity({ ...health(0.1), gpus: null }).level).toBe('critical');
});

it('does not infer per-device headroom from a legacy aggregate', () => {
  expect(resourceSeverity({ ...health(), gpus: undefined, gpu: { used_bytes: GiB, total_bytes: 32 * GiB } }).level)
    .toBe('unknown');
});

it.each([90, 96, 100])('keeps %i percent utilization neutral with sufficient VRAM', utilization => {
  const card = { ...health().gpus![0], utilization };
  const result = resourceSeverity({ ...health(), gpus: [card] });
  expect(result).toMatchObject({ loadWarning: false, level: 'normal', gpus: [{ level: 'normal', busy: false }] });
  expect(resourceSeverity({ ...health(), gpus: [{ ...card, utilization: null }] }).loadWarning).toBe(false);
});
