import { expect, it, vi } from 'vitest';
import { parseGpuSnapshot, readResourceHealth } from './resourceHealth';
const smi = vi.hoisted(() => vi.fn());
vi.mock('node:child_process', async importOriginal => ({
  ...await importOriginal<typeof import('node:child_process')>(), execFile: smi,
  default: { ...await importOriginal<typeof import('node:child_process')>(), execFile: smi },
}));

it.skipIf(!['win32', 'linux'].includes(process.platform))('shares one bounded GPU probe and preserves the original observation time', async () => {
  vi.useFakeTimers({ toFake: ['Date'] });
  try {
    smi.mockImplementation((_cmd, _args, opts, cb) => {
      expect(opts).toMatchObject({ timeout: 1500, windowsHide: true, maxBuffer: 8192 });
      cb(null, '0, 512, 7450, 8192, 96');
    });
    const first = await readResourceHealth(process.cwd());
    vi.setSystemTime(Date.now() + 9000);
    const second = await readResourceHealth(process.cwd());
    expect(smi).toHaveBeenCalledOnce();
    expect(second.gpu_observed_at).toBe(first.gpu_observed_at);
    expect(second.gpus?.[0].utilization).toBe(96);
    vi.setSystemTime(Date.now() + 1100);
    smi.mockImplementation((_cmd, _args, _opts, cb) => cb(new Error('offline')));
    expect((await readResourceHealth(process.cwd())).gpus).toBeNull();
    expect(smi).toHaveBeenCalledTimes(2);
  } finally {
    vi.useRealTimers();
  }
});

it('reads real system and volume counters without requiring a CAD session', async () => {
  const value = await readResourceHealth(process.cwd());
  expect(value.memory!.total_bytes).toBeGreaterThan(0);
  expect(value.memory!.available_bytes).toBeGreaterThan(0);
  expect(value.disk!.available_bytes).toBeGreaterThan(0);
  expect(value.disk!.total_bytes).toBeGreaterThanOrEqual(value.disk!.available_bytes);
});
it('retains RAM counters when a project volume cannot be read', async () => {
  const value = await readResourceHealth('Z:/particraft-nonexistent-volume-do-not-create');
  expect(value.memory!.total_bytes).toBeGreaterThan(0);
  expect(value.disk).toBeNull();
});

it('preserves per-device free memory including driver reservations and real zero utilization', () => {
  expect(parseGpuSnapshot('0, 1024, 6960, 8192, 0')).toEqual([{
    index: 0, used_bytes: 1024 * 2 ** 20, available_bytes: 6960 * 2 ** 20,
    total_bytes: 8192 * 2 ** 20, utilization: 0,
  }]);
  const cards = parseGpuSnapshot('2, 7900, 128, 8192, [N/A]\r\n5, , 16000, 16384, 98');
  expect(cards).toHaveLength(2);
  expect(cards?.[0]).toMatchObject({ index: 2, available_bytes: 128 * 2 ** 20, utilization: null });
  expect(cards?.[1]).toMatchObject({ index: 5, used_bytes: null, utilization: 98 });
});

it('rejects missing, duplicate, malformed and inconsistent counters without inventing zero', () => {
  for (const raw of ['', 'N/A', '0,1,2', '0,1,2,3,0\n0,1,2,3,0']) expect(parseGpuSnapshot(raw)).toBeNull();
  for (const raw of ['1, 30, , 48, N/A', '1, 20, 49, 48, 104', '1, 20, 42, 48, -1']) {
    expect(parseGpuSnapshot(raw)?.[0]).toMatchObject({ available_bytes: null, utilization: null });
  }
});
