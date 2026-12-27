import os from 'node:os';
import fsSync from 'node:fs';
import fs from 'node:fs/promises';
import path from 'node:path';
import { execFile } from 'node:child_process';
import type { ResourceHealthState } from './types';

function resolveNvidiaSmiExecutable(): string {
  if (process.platform !== 'win32') return '/usr/bin/nvidia-smi';
  const candidates = [
    path.join(process.env.SystemRoot || 'C:\\Windows', 'System32', 'nvidia-smi.exe'),
    path.join(
      process.env.ProgramFiles || 'C:\\Program Files',
      'NVIDIA Corporation',
      'NVSMI',
      'nvidia-smi.exe'
    ),
  ];
  for (const candidate of candidates) {
    if (fsSync.existsSync(candidate)) return candidate;
  }
  return 'nvidia-smi.exe';
}

export function parseGpuSnapshot(stdout: string): ResourceHealthState['gpus'] {
  const rows = stdout.trim().split(/\r?\n/);
  const cards = [];
  const seen = new Set<number>();
  const integer = (value: string) =>
    /^\d+$/.test(value) && Number.isSafeInteger(Number(value)) ? Number(value) : null;
  for (const row of rows) {
    const cols = row.split(',').map(value => value.trim());
    if (cols.length !== 5) return null;
    const [index, used, free, total, utilization] = cols.map(integer);
    if (index == null || seen.has(index)) return null;
    seen.add(index);
    // Use the reported free memory. Driver reservations can make it smaller
    // than total minus used. Never convert a blank or N/A into zero.
    const valid = total != null && total > 0 && (used == null || used <= total) &&
      (free == null || free <= total) && (used == null || free == null || used + free <= total + 1);
    cards.push({
      index,
      used_bytes: valid && used != null ? used * 2 ** 20 : null,
      available_bytes: valid && free != null ? free * 2 ** 20 : null,
      total_bytes: valid ? total * 2 ** 20 : null,
      utilization: utilization != null && utilization <= 100 ? utilization : null,
    });
  }
  return cards;
}

function readDedicatedGpuMemory(): Promise<ResourceHealthState['gpus']> {
  if (process.platform !== 'win32' && process.platform !== 'linux') return Promise.resolve(null);
  return new Promise((resolve) => {
    const executable = resolveNvidiaSmiExecutable();
    execFile(
      executable,
      ['--query-gpu=index,memory.used,memory.free,memory.total,utilization.gpu', '--format=csv,noheader,nounits'],
      {
        windowsHide: true,
        timeout: 1500,
        maxBuffer: 8192,
      },
      (error, stdout) => {
        if (error) {
          resolve(null);
          return;
        }
        resolve(parseGpuSnapshot(stdout));
      }
    );
  });
}

let gpuProbe: { sampled: number; result: ReturnType<typeof readDedicatedGpuMemory> } | undefined;
function cachedGpuMemory() {
  if (!gpuProbe || Date.now() - gpuProbe.sampled >= 10_000 || Date.now() < gpuProbe.sampled) {
    gpuProbe = { sampled: Date.now(), result: readDedicatedGpuMemory() };
  }
  return gpuProbe;
}

/** Lightweight system counters. The GPU probe is optional and cached. */
export async function readResourceHealth(directory: string): Promise<ResourceHealthState> {
  const result: ResourceHealthState = {
    observed_at: Date.now() / 1000,
    memory: { total_bytes: os.totalmem(), available_bytes: os.freemem() },
    disk: null,
  };
  try {
    const disk = await fs.statfs(directory);
    const total = disk.blocks * disk.bsize;
    const available = disk.bavail * disk.bsize;
    if (Number.isFinite(total) && total > 0 && Number.isFinite(available) && available >= 0)
      result.disk = {
        total_bytes: total,
        available_bytes: available,
        volume: path.parse(directory).root,
      };
  } catch {
    // A disconnected project volume is unknown, not an empty or healthy disk.
  }
  const probe = cachedGpuMemory();
  result.gpu_observed_at = probe.sampled / 1000;
  result.gpus = await probe.result;
  const single = result.gpus?.length === 1 ? result.gpus[0] : null;
  result.gpu = single?.used_bytes != null && single.total_bytes != null
    ? { used_bytes: single.used_bytes, total_bytes: single.total_bytes } : null;
  return result;
}
