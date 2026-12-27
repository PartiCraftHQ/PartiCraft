import fs from 'node:fs';
import net from 'node:net';
import os from 'node:os';
import path from 'node:path';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const STUDIO_APP_DIR = path.resolve(__dirname, '../..');
const REPO_FE_ROOT = path.resolve(STUDIO_APP_DIR, '../..');
const REAL_RUNTIME_ROOT = path.join(REPO_FE_ROOT, '.local', 'runtime');
const REAL_PYTHON_EXE = path.join(REAL_RUNTIME_ROOT, 'python', 'python.exe');
const REAL_CONTRACT_VERSION_FILE = path.join(REPO_FE_ROOT, 'contracts', 'solver_public', 'VERSION');
const RUNTIME_HAS_BUNDLED_SOLVER = ['mpm-solver.exe', 'particraft-solver-engine.exe', 'solver-engine.exe'].some(
  (name) => fs.existsSync(path.join(REAL_RUNTIME_ROOT, 'unified-solver', name))
);

const electronHarness = vi.hoisted(() => ({
  appPath: '',
  tempDir: '',
  version: '1.9.16',
}));

vi.mock('electron', () => ({
  app: {
    isPackaged: false,
    getVersion: () => electronHarness.version,
    getAppPath: () => electronHarness.appPath,
    getPath: (name: string) => path.join(electronHarness.tempDir || os.tmpdir(), name),
    setName: vi.fn(),
    setAppUserModelId: vi.fn(),
    setPath: vi.fn(),
  },
}));

vi.mock('dotenv', () => ({ config: vi.fn() }));

function occupyLoopbackPort(): Promise<{ server: net.Server; port: number }> {
  return new Promise((resolve, reject) => {
    const server = net.createServer();
    server.once('error', reject);
    server.listen(0, '127.0.0.1', () => {
      const addr = server.address();
      if (!addr || typeof addr === 'string') {
        server.close(() => reject(new Error('Unable to occupy test loopback port')));
        return;
      }
      resolve({ server, port: addr.port });
    });
  });
}

function closeLoopbackServer(server: net.Server): Promise<void> {
  return new Promise((resolve) => server.close(() => resolve()));
}

describe.skipIf(
  !fs.existsSync(REAL_PYTHON_EXE) ||
    !fs.existsSync(REAL_CONTRACT_VERSION_FILE) ||
    RUNTIME_HAS_BUNDLED_SOLVER
)(
  'missing closed-source solver real production bootstrap + solverProcess + tianix_compute.server chain',
  () => {
    let tmpRoot: string;
    let originalEnv: NodeJS.ProcessEnv;
    const servers: net.Server[] = [];
    let stopActiveSolverService: (() => Promise<void>) | undefined;

    beforeEach(() => {
      vi.resetModules();
      originalEnv = { ...process.env };
      tmpRoot = fs.mkdtempSync(path.join(os.tmpdir(), 'hub092-j4-missing-solver-'));
      electronHarness.tempDir = path.join(tmpRoot, 'electron');
      fs.mkdirSync(electronHarness.tempDir, { recursive: true });
    });

    afterEach(async () => {
      if (stopActiveSolverService) {
        await stopActiveSolverService().catch(() => {});
        stopActiveSolverService = undefined;
      }
      while (servers.length) {
        await closeLoopbackServer(servers.pop()!);
      }
      for (const key of Object.keys(process.env)) {
        if (!(key in originalEnv)) delete process.env[key];
      }
      Object.assign(process.env, originalEnv);
      fs.rmSync(tmpRoot, { recursive: true, force: true });
    });

    it('boots real tianix_compute.server with health 200, local results/Abaqus 200, and /solver/v1 503 SOLVER_NOT_INSTALLED + version while ignoring un-opted sibling source', async () => {
      const expectedVersion = fs.readFileSync(REAL_CONTRACT_VERSION_FILE, 'utf8').trim();
      electronHarness.version = expectedVersion;

      // Synthetic clean open-source studio tree + un-opted sibling ../unified-mpm-solver/main.py decoy
      const syntheticDevParent = path.join(tmpRoot, '合成离线开发树 空格');
      const cleanStudioRoot = path.join(syntheticDevParent, 'frontend-studio');
      const decoySiblingSolver = path.join(syntheticDevParent, 'unified-mpm-solver');
      fs.mkdirSync(path.join(cleanStudioRoot, 'apps', 'studio'), { recursive: true });
      fs.mkdirSync(path.join(cleanStudioRoot, 'contracts', 'solver_public'), { recursive: true });
      fs.writeFileSync(
        path.join(cleanStudioRoot, 'contracts', 'solver_public', 'VERSION'),
        `${expectedVersion}\n`,
        'utf8'
      );
      fs.mkdirSync(decoySiblingSolver, { recursive: true });
      fs.writeFileSync(
        path.join(decoySiblingSolver, 'main.py'),
        'raise SystemExit("Sibling solver source must never be implicitly executed!")\n',
        'utf8'
      );

      electronHarness.appPath = path.join(cleanStudioRoot, 'apps', 'studio');

      const occupiedCompute = await occupyLoopbackPort();
      const occupiedMpm = await occupyLoopbackPort();
      servers.push(occupiedCompute.server, occupiedMpm.server);

      delete process.env.PARTICRAFT_UNIFIED_SOLVER;
      delete process.env.PARTICRAFT_UNIFIED_SOLVER_ENTRY;
      delete process.env.PARTICRAFT_SOLVER_RELEASE_DIR;
      delete process.env.PARTICRAFT_STUDIO_ROOT;
      delete process.env.TIANIX_SOLVER_URL;
      delete process.env.TIANIX_SOLVER_KEY;
      Object.assign(process.env, {
        PARTICRAFT_DEV_RUNTIME_ROOT: REAL_RUNTIME_ROOT,
        PARTICRAFT_DEV_SOLVER_SOURCE: '0',
        PARTICRAFT_SHARED_CUDA_DIR: path.join(tmpRoot, 'empty-shared-cuda'),
        TIANIX_DATA_DIR: path.join(tmpRoot, '用户数据 中文空格'),
        TIANIX_PROJECTS_DIR: path.join(tmpRoot, '工程目录 中文空格'),
        HTTP_PROXY: 'http://127.0.0.1:9',
        HTTPS_PROXY: 'http://127.0.0.1:9',
        ALL_PROXY: 'socks5://127.0.0.1:9',
        NO_PROXY: 'localhost;127.*;[::1];<local>',
        VITEST: '',
      });

      const bootstrap = await import('./bootstrap');
      expect(bootstrap.workspaceRoot).toBe(cleanStudioRoot);
      expect(bootstrap.unifiedSolverLauncher).toBeUndefined();
      expect(bootstrap.localUnifiedSolver).toBe(false);
      expect(bootstrap.preprocessingOnly).toBe(false);
      expect(process.env.PARTICRAFT_EDITION).toBe('full');
      expect(process.env.PARTICRAFT_STUDIO_ROOT).toBe(cleanStudioRoot);

      // Force initial ports onto occupied sockets to verify dynamic port avoidance when solver is missing.
      process.env.SOLVER_API_URL = `http://127.0.0.1:${occupiedCompute.port}`;
      process.env.TIANIX_MPM_UPSTREAM = `http://127.0.0.1:${occupiedMpm.port}`;

      const solverProcess = await import('./solverProcess');
      stopActiveSolverService = solverProcess.stopSolverService;

      const resolvedPorts = await solverProcess.ensureSolverPortsReady({ forceProbe: true });
      expect(resolvedPorts.solverApiUrl).not.toBe(`http://127.0.0.1:${occupiedCompute.port}`);
      expect(resolvedPorts.mpmUpstreamUrl).not.toBe(`http://127.0.0.1:${occupiedMpm.port}`);

      await solverProcess.startSolverService();
      expect(solverProcess.ownedSolverBackends()).toEqual(['compute']);

      const { fetchLoopback } = await import('../proxy');
      const baseUrl = process.env.SOLVER_API_URL!;
      const authHeaders = {
        Authorization: `Bearer ${process.env.SOLVER_API_KEY}`,
        'Content-Type': 'application/json',
      };

      // 1) Compute gateway health -> HTTP 200
      const healthResp = await fetchLoopback(`${baseUrl}/compute/v1/health`, {
        headers: authHeaders,
      });
      expect(healthResp.status).toBe(200);
      expect(await healthResp.json()).toMatchObject({ ok: true, service: 'tianix-compute' });

      // 2) Local MPM historical results gateway & Abaqus/external compute gateway -> HTTP 200
      const mpmJobsResp = await fetchLoopback(`${baseUrl}/v1/jobs`, { headers: authHeaders });
      expect(mpmJobsResp.status).toBe(200);
      expect(await mpmJobsResp.json()).toMatchObject({ jobs: [], total: 0, active_count: 0 });

      const computeJobsResp = await fetchLoopback(`${baseUrl}/compute/v1/jobs`, {
        headers: authHeaders,
      });
      expect(computeJobsResp.status).toBe(200);
      expect(await computeJobsResp.json()).toMatchObject({ jobs: [], total: 0, active_count: 0 });

      // 3) GET /solver/v1/solvers -> HTTP 503 SOLVER_NOT_INSTALLED + compatible_solver_version
      const solversResp = await fetchLoopback(`${baseUrl}/solver/v1/solvers`, {
        headers: authHeaders,
      });
      expect(solversResp.status).toBe(503);
      const solversBody = (await solversResp.json()) as Record<string, unknown>;
      expect(solversBody).toMatchObject({
        ok: false,
        code: 'SOLVER_NOT_INSTALLED',
        error_code: 'solver_not_installed',
        compatible_solver_version: expectedVersion,
        requires_user_confirmation: false,
        retryable: false,
      });
      expect(String(solversBody.message)).toContain('mpm-solver.exe');
      expect(String(solversBody.message)).toContain(expectedVersion);

      // 4) POST /solver/v1/jobs -> HTTP 503 SOLVER_NOT_INSTALLED + compatible_solver_version
      const submitResp = await fetchLoopback(`${baseUrl}/solver/v1/jobs`, {
        method: 'POST',
        headers: authHeaders,
        body: JSON.stringify({ validation_id: 'val-missing-solver' }),
      });
      expect(submitResp.status).toBe(503);
      const submitBody = (await submitResp.json()) as Record<string, unknown>;
      expect(submitBody).toMatchObject({
        ok: false,
        code: 'SOLVER_NOT_INSTALLED',
        compatible_solver_version: expectedVersion,
      });

      await solverProcess.stopSolverService();
      stopActiveSolverService = undefined;
      expect(solverProcess.ownedSolverBackends()).toEqual([]);
    }, 30000);
  }
);
