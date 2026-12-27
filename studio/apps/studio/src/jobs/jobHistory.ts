import { open, realpath } from 'node:fs/promises';
import path from 'node:path';
import type { ManagedJob } from './types';

type Sample = { dt: number; iterations: number; residual: number };
export type SampledJob = ManagedJob & { samples?: Sample[] };

export async function withJobHistory(storage: string, job: ManagedJob): Promise<SampledJob> {
  const { backend, status, workspace_id, job_id } = job;
  if (
    backend !== 'mpm' ||
    !['running', 'paused', 'pause_requested', 'finalizing'].includes(status) ||
    !workspace_id ||
    !/^[a-zA-Z0-9_-]+$/.test(workspace_id) ||
    !/^job-[a-f0-9]+$/.test(job_id)
  )
    return job;

  try {
    const root = await realpath(storage);
    const file = path.join(root, 'workspaces', workspace_id, 'jobs', job_id, 'output', 'history.csv');
    if ((await realpath(file)) !== file) return job;
    const stream = await open(file, 'r');
    try {
      const { size } = await stream.stat();
      const read = async (start: number, length: number) => {
        const { buffer, bytesRead } = await stream.read(Buffer.alloc(length), 0, length, start);
        return buffer.toString('utf8', 0, bytesRead);
      };
      const start = Math.max(0, size - 96 * 1024);
      const tail = await read(start, size - start);
      const header = (start ? await read(0, 4096) : tail).split('\n', 1)[0].trim().split(',');
      const dtIndex = header.indexOf('dt_s'),
        stepIndex = header.indexOf('step');
      const linear = header.indexOf('linear_iterations'),
        newton = header.indexOf('newton_iterations');
      const residualIndex = header.indexOf('scaled_residual');
      // Skip the header or partial first row, and the row the solver may still be writing.
      const samples: Sample[] = [];
      for (const line of tail.split('\n').slice(1, -1).slice(-120)) {
        const cells = line.trim().split(',');
        if (!(Number(cells[stepIndex]) > 0)) continue;
        const dt = Number(cells[dtIndex]);
        const iterations = Number(cells[linear] || cells[newton] || NaN);
        const residual = Number(cells[residualIndex] || NaN);
        if (dt > 0 && iterations >= 0 && residual >= 0 && [dt, iterations, residual].every(Number.isFinite))
          samples.push({ dt, iterations, residual });
      }
      return { ...job, samples };
    } finally {
      await stream.close();
    }
  } catch {
    return job;
  }
}
