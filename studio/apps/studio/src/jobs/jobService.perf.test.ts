import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { ProjectRepository } from '../projects/projectRepository';
import { JobService } from './jobService';
import type { ManagedJob } from './types';

const tempDirs: string[] = [];

function makeTempDir(prefix: string): string {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), prefix));
  tempDirs.push(dir);
  return dir;
}

afterEach(() => {
  vi.restoreAllMocks();
  while (tempDirs.length > 0) {
    fs.rmSync(tempDirs.pop()!, { recursive: true, force: true });
  }
});

describe('JobService & ProjectRepository instant-open performance', () => {
  it('caches projects.json by mtimeMs/size in ProjectRepository.list() and avoids reading .tianixhints in resolveReadOnly()', () => {
    const root = makeTempDir('particraft-repo-cache-');
    const repo = new ProjectRepository(path.join(root, 'projects.json'));
    const workspace = repo.prepare(path.join(root, 'Slope Stability'));
    repo.bind(workspace.path, 'session-1');

    const readSpy = vi.spyOn(fs, 'readFileSync');
    const first = repo.list();
    const readsAfterFirst = readSpy.mock.calls.length;
    const second = repo.list();
    expect(second).toEqual(first);
    // Second list() hits mtimeMs/size cache without reading projects.json again
    expect(readSpy.mock.calls.length).toBe(readsAfterFirst);

    // resolveReadOnly must resolve the workspace without reading .tianixhints
    readSpy.mockClear();
    const resolved = repo.resolveReadOnly(workspace.path, first);
    expect(resolved?.project.id).toBe(workspace.project.id);
    expect(resolved?.sessionId).toBe('session-1');
    const hintsReads = readSpy.mock.calls.filter(([file]) =>
      String(file).endsWith('.tianixhints')
    );
    expect(hintsReads).toHaveLength(0);
  });

  it('negative-caches missing workspace paths and scans conversations at most once per 15s TTL across 20 jobs', async () => {
    const root = makeTempDir('particraft-jobs-perf-');
    const repo = new ProjectRepository(path.join(root, 'projects.json'));
    const conv = repo.prepare(path.join(root, 'Debris Flow'));
    repo.bind(conv.path, 'conv-1');
    fs.mkdirSync(path.join(conv.path, '.solver-integration'), { recursive: true });
    fs.writeFileSync(
      path.join(conv.path, '.solver-integration', 'state.json'),
      JSON.stringify({
        workspace_id: 'ws-matched',
        jobs: { 'job-matched': { status: 'completed' } },
      })
    );

    const missingJobs: ManagedJob[] = Array.from({ length: 20 }, (_, idx) => ({
      backend: 'mpm',
      job_id: idx === 0 ? 'job-matched' : `job-missing-${idx}`,
      title: `Job ${idx}`,
      status: 'completed',
      solver_name: 'MPM',
      available_actions: ['metadata'],
      created_at: '2026-10-06T00:00:00Z',
      public_job: {},
      workspace_id: idx === 0 ? 'ws-matched' : `ws-missing-${idx}`,
      workspace_path: path.join(root, 'deleted-workspace', `ghost-${idx}`),
    }));

    const readdirSpy = vi.spyOn(fs, 'readdirSync');
    const prevUrl = process.env.SOLVER_API_URL;
    const prevKey = process.env.SOLVER_API_KEY;
    process.env.SOLVER_API_URL = 'http://127.0.0.1:19999';
    process.env.SOLVER_API_KEY = 'test-key';
    const proxyMod = await import('../proxy');
    vi.spyOn(proxyMod, 'fetchLoopback').mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes('/compute/v1/')) {
        return new Response(JSON.stringify({ jobs: [], total: 0, active_count: 0 }), {
          status: 200,
          headers: { 'content-type': 'application/json' },
        });
      }
      return new Response(
        JSON.stringify({ jobs: missingJobs, total: missingJobs.length, active_count: 0 }),
        { status: 200, headers: { 'content-type': 'application/json' } }
      );
    });

    const service = new JobService(() => repo);

    try {
      const page1 = await service.list({ limit: 30 });
      expect(page1.jobs).toHaveLength(20);
      expect(page1.jobs.find((j) => j.job_id === 'job-matched')?.projectId).toBe(conv.project.id);

      const convScansAfterFirst = readdirSpy.mock.calls.filter(([dir]) =>
        String(dir).endsWith('conversations')
      ).length;
      expect(convScansAfterFirst).toBe(1);

      // Second list() within TTL must hit both pathWorkspaceCache and workspaceIndexCache (0 new scans!)
      const page2 = await service.list({ limit: 30 });
      expect(page2.jobs).toHaveLength(20);
      const convScansAfterSecond = readdirSpy.mock.calls.filter(([dir]) =>
        String(dir).endsWith('conversations')
      ).length;
      expect(convScansAfterSecond).toBe(1);
    } finally {
      if (prevUrl === undefined) delete process.env.SOLVER_API_URL;
      else process.env.SOLVER_API_URL = prevUrl;
      if (prevKey === undefined) delete process.env.SOLVER_API_KEY;
      else process.env.SOLVER_API_KEY = prevKey;
    }
  });
});
