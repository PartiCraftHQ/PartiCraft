import os from 'node:os';
import path from 'node:path';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const mocks = vi.hoisted(() => ({
  packaged: false,
  version: '1.9.3',
  appPath: 'C:/workspace/apps/studio',
  exists: vi.fn(),
  mkdir: vi.fn(),
  read: vi.fn(),
  write: vi.fn(),
  readdir: vi.fn(),
  copyFile: vi.fn(),
  cp: vi.fn(),
  setName: vi.fn(),
  setAppUserModelId: vi.fn(),
  setPath: vi.fn(),
}));
vi.mock('electron', () => ({
  app: {
    get isPackaged() {
      return mocks.packaged;
    },
    getVersion: () => mocks.version,
    getAppPath: () => mocks.appPath,
    getPath: (name: string) => `C:/user/${name}`,
    setName: mocks.setName,
    setAppUserModelId: mocks.setAppUserModelId,
    setPath: mocks.setPath,
  },
}));
vi.mock('node:fs', () => ({
  default: {
    existsSync: mocks.exists,
    mkdirSync: mocks.mkdir,
    readFileSync: mocks.read,
    writeFileSync: mocks.write,
    readdirSync: mocks.readdir,
    copyFileSync: mocks.copyFile,
    cpSync: mocks.cp,
  },
}));
vi.mock('dotenv', () => ({ config: vi.fn() }));

describe('MPM bootstrap across compatible engine upgrades', () => {
  let originalEnvironment: typeof process.env;

  beforeEach(() => {
    vi.resetModules();
    vi.clearAllMocks();
    mocks.packaged = false;
    mocks.version = '1.9.3';
    mocks.appPath = 'C:/workspace/apps/studio';
    mocks.readdir.mockReturnValue([]);
    originalEnvironment = { ...process.env };
    delete process.env.TIANIX_SOLVER_URL;
    delete process.env.PARTICRAFT_UNIFIED_SOLVER;
    delete process.env.PARTICRAFT_UNIFIED_SOLVER_ENTRY;
    delete process.env.PARTICRAFT_SOLVER_RELEASE_DIR;
    delete process.env.PARTICRAFT_DEV_SOLVER_SOURCE;
    delete process.env.PARTICRAFT_STUDIO_ROOT;
    for (const key of [
      'DEEPSEEK_API_KEY',
      'OPENAI_API_KEY',
      'OPENAI_HOST',
      'OPENAI_BASE_PATH',
      'PARTICRAFT_PROVIDER',
      'PARTICRAFT_MODEL',
      'PARTICRAFT_DEFAULT_PROVIDER',
      'PARTICRAFT_DEFAULT_MODEL',
    ])
      delete process.env[key];
    process.env.TIANIX_DATA_DIR = 'C:/existing-user-data';
    // A service token exists, but this full-edition fixture has no optional
    // preprocessing distribution manifest. Do not pretend every file exists.
    mocks.exists.mockImplementation(
      (file: string) => !String(file).endsWith('particraft-distribution.json')
    );
    mocks.read.mockReturnValue('existing-service-token\n');
  });

  afterEach(() => {
    for (const key of Object.keys(process.env)) {
      if (!(key in originalEnvironment)) delete process.env[key];
    }
    Object.assign(process.env, originalEnvironment);
  });

  it('reuses the historical database namespace and existing token without copying or rotating it', async () => {
    const bootstrap = await import('./bootstrap');
    expect(bootstrap.solverStateRoot).toBe(path.join('C:/existing-user-data', 'solver-mpm-2.0.0'));
    expect(bootstrap.solverTokenFile).toBe(path.join(bootstrap.solverStateRoot, 'service.token'));
    expect(mocks.read).toHaveBeenCalledWith(bootstrap.solverTokenFile, 'utf8');
    expect(process.env.TIANIX_MPM_UPSTREAM_KEY).toBe('existing-service-token');
    expect(mocks.write).not.toHaveBeenCalled();
  });

  it('initializes a new token only when the retained namespace has none', async () => {
    mocks.exists.mockReturnValue(false);
    const bootstrap = await import('./bootstrap');
    expect(mocks.write).toHaveBeenCalledExactlyOnceWith(
      bootstrap.solverTokenFile,
      expect.stringMatching(/^[a-f0-9]{64}$/),
      { flag: 'wx', mode: 0o600 }
    );
  });

  it('uses the declared DeepSeek provider as a fallback without fabricating an OpenAI account', async () => {
    process.env.DEEPSEEK_API_KEY = 'fixture-deepseek';
    await import('./bootstrap');
    expect(process.env.PARTICRAFT_DEFAULT_PROVIDER).toBe('custom_deepseek');
    expect(process.env.PARTICRAFT_DEFAULT_MODEL).toBe('deepseek-flash');
    expect(process.env.OPENAI_API_KEY).toBeUndefined();
    expect(process.env.OPENAI_HOST).toBeUndefined();
    expect(process.env.PARTICRAFT_PROVIDER).toBeUndefined();
    expect(process.env.PARTICRAFT_MODEL).toBeUndefined();
  });

  it('preserves explicit provider/model and independent OpenAI configuration when DeepSeek also exists', async () => {
    Object.assign(process.env, {
      DEEPSEEK_API_KEY: 'fixture-deepseek',
      OPENAI_API_KEY: 'fixture-openai',
      OPENAI_HOST: 'https://gateway.invalid',
      PARTICRAFT_PROVIDER: 'custom_other',
      PARTICRAFT_MODEL: 'custom-model',
    });
    await import('./bootstrap');
    expect(process.env.PARTICRAFT_PROVIDER).toBe('custom_other');
    expect(process.env.PARTICRAFT_MODEL).toBe('custom-model');
    expect(process.env.PARTICRAFT_DEFAULT_PROVIDER).toBe('custom_other');
    expect(process.env.PARTICRAFT_DEFAULT_MODEL).toBe('custom-model');
    expect(process.env.OPENAI_API_KEY).toBe('fixture-openai');
    expect(process.env.OPENAI_HOST).toBe('https://gateway.invalid');
  });

  it('isolates versioned studio-v<VER> userData, display name, and Windows AppUserModelId', async () => {
    const previousResourcesPath = Object.getOwnPropertyDescriptor(process, 'resourcesPath');
    Object.defineProperty(process, 'resourcesPath', {
      configurable: true,
      value: 'C:/Program Files/PartiCraft v1.9.3/resources',
    });
    try {
      mocks.packaged = true;
      mocks.version = '1.9.3';
      delete process.env.TIANIX_DATA_DIR;
      const bootstrap = await import('./bootstrap');
      const expectedUserData = path.join('C:/user/appData', 'Tianix', 'studio-v1.9.3');

      expect(bootstrap.studioUserDataDir).toBe(expectedUserData);
      expect(mocks.setPath).toHaveBeenCalledWith('userData', expectedUserData);
      expect(mocks.setName).toHaveBeenCalledWith('PartiCraft v1.9.3');
      expect(mocks.setAppUserModelId).toHaveBeenCalledWith('PartiCraft.Studio.v1_9_3');
    } finally {
      if (previousResourcesPath) {
        Object.defineProperty(process, 'resourcesPath', previousResourcesPath);
      } else {
        delete (process as { resourcesPath?: string }).resourcesPath;
      }
    }
  });

  it('non-destructively seeds studio-v<VER> from legacy studio/ or newest sibling studio-v*', async () => {
    const realFs = await vi.importActual<typeof import('node:fs')>('node:fs');
    mocks.exists.mockImplementation((p: string) => realFs.existsSync(p));
    mocks.mkdir.mockImplementation((p: string, opts?: unknown) =>
      realFs.mkdirSync(p, opts as Parameters<typeof realFs.mkdirSync>[1])
    );
    mocks.readdir.mockImplementation((p: string, opts?: unknown) =>
      realFs.readdirSync(p, opts as Parameters<typeof realFs.readdirSync>[1])
    );
    mocks.copyFile.mockImplementation((src: string, dst: string) => realFs.copyFileSync(src, dst));
    mocks.cp.mockImplementation((src: string, dst: string, opts?: unknown) =>
      realFs.cpSync(src, dst, opts as Parameters<typeof realFs.cpSync>[2])
    );

    const root = realFs.mkdtempSync(path.join(os.tmpdir(), 'particraft-seed-'));
    try {
      const legacyStudio = path.join(root, 'studio');
      realFs.mkdirSync(path.join(legacyStudio, 'Partitions', 'particraft'), { recursive: true });
      realFs.writeFileSync(path.join(legacyStudio, 'settings.json'), '{"theme":"dark"}', 'utf8');
      realFs.writeFileSync(
        path.join(legacyStudio, 'Partitions', 'particraft', 'state.txt'),
        'legacy-studio-data',
        'utf8'
      );

      const { seedVersionedUserData } = await import('./bootstrap');
      const v192 = path.join(root, 'studio-v1.9.2');
      const source1 = seedVersionedUserData(root, v192);

      expect(source1).toBe(legacyStudio);
      expect(realFs.readFileSync(path.join(v192, 'settings.json'), 'utf8')).toBe('{"theme":"dark"}');
      expect(
        realFs.readFileSync(path.join(v192, 'Partitions', 'particraft', 'state.txt'), 'utf8')
      ).toBe('legacy-studio-data');
      // Legacy folder must remain untouched for older versions.
      expect(realFs.existsSync(path.join(legacyStudio, 'Partitions', 'particraft', 'state.txt'))).toBe(
        true
      );

      // Update v1.9.2 and verify v1.9.3 prefers newest sibling studio-v1.9.2 over legacy studio/.
      realFs.writeFileSync(path.join(v192, 'settings.json'), '{"theme":"light"}', 'utf8');
      realFs.writeFileSync(
        path.join(v192, 'Partitions', 'particraft', 'state.txt'),
        'v192-data',
        'utf8'
      );

      const v193 = path.join(root, 'studio-v1.9.3');
      const source2 = seedVersionedUserData(root, v193);
      expect(source2).toBe(v192);
      expect(realFs.readFileSync(path.join(v193, 'settings.json'), 'utf8')).toBe(
        '{"theme":"light"}'
      );
      expect(
        realFs.readFileSync(path.join(v193, 'Partitions', 'particraft', 'state.txt'), 'utf8')
      ).toBe('v192-data');

      // Re-running on an existing target must be a no-op.
      expect(seedVersionedUserData(root, v193)).toBeNull();

      // Verify cross-version shared project registry migrates non-destructively from legacy studio/.
      realFs.writeFileSync(
        path.join(legacyStudio, 'mpm-projects.json'),
        '{"projects":[{"id":"p1"}]}',
        'utf8'
      );
      const { resolveSharedProjectsRegistryPath } = await import('../main/projects');
      const sharedPath = resolveSharedProjectsRegistryPath(root, v193);
      expect(sharedPath).toBe(path.join(root, 'mpm-projects.json'));
      expect(realFs.readFileSync(sharedPath, 'utf8')).toBe('{"projects":[{"id":"p1"}]}');
      expect(realFs.existsSync(path.join(legacyStudio, 'mpm-projects.json'))).toBe(true);
    } finally {
      realFs.rmSync(root, { recursive: true, force: true });
    }
  });

  it('resolves cross-version shared CUDA dir to %APPDATA%\\Tianix\\shared-cuda with env override priority', async () => {
    delete process.env.PARTICRAFT_SHARED_CUDA_DIR;
    const bootstrap = await import('./bootstrap');
    const expectedDefault = path.join('C:/user/appData', 'Tianix', 'shared-cuda');
    expect(bootstrap.sharedCudaDir).toBe(expectedDefault);
    expect(process.env.PARTICRAFT_SHARED_CUDA_DIR).toBe(expectedDefault);

    expect(
      bootstrap.resolveSharedCudaDir({
        PARTICRAFT_SHARED_CUDA_DIR: 'F:/custom-shared-cuda',
        APPDATA: 'C:/ignored',
      })
    ).toBe('F:/custom-shared-cuda');
    expect(bootstrap.resolveSharedCudaDir({ APPDATA: 'D:/Roaming' }, '')).toBe(
      path.join('C:/user/appData', 'Tianix', 'shared-cuda')
    );
  });

  it('prefers mpm-solver.exe in bundled runtime/unified-solver and resolves identically for open resources/app vs app.asar', async () => {
    const previousResourcesPath = Object.getOwnPropertyDescriptor(process, 'resourcesPath');
    Object.defineProperty(process, 'resourcesPath', {
      configurable: true,
      value: 'C:/Program Files/PartiCraft/resources',
    });
    try {
      mocks.packaged = true;
      mocks.appPath = 'C:/Program Files/PartiCraft/resources/app';
      const distPath = path.join('C:/Program Files/PartiCraft/resources', 'runtime', 'particraft-distribution.json');
      const mpmExe = path.join('C:/Program Files/PartiCraft/resources', 'runtime', 'unified-solver', 'mpm-solver.exe');
      const legacyExe = path.join(
        'C:/Program Files/PartiCraft/resources',
        'runtime',
        'unified-solver',
        'particraft-solver-engine.exe'
      );
      mocks.exists.mockImplementation((target: string) => {
        const normalized = path.resolve(String(target));
        return (
          normalized === path.resolve(distPath) ||
          normalized === path.resolve(mpmExe) ||
          normalized === path.resolve(legacyExe) ||
          String(target).endsWith('service.token')
        );
      });
      mocks.read.mockImplementation((target: string) =>
        path.resolve(String(target)) === path.resolve(distPath)
          ? JSON.stringify({ edition: 'full', included: ['unified_solver'] })
          : 'existing-service-token\n'
      );

      const openBootstrap = await import('./bootstrap');
      expect(openBootstrap.workspaceRoot).toBe(path.resolve('C:/Program Files/PartiCraft'));
      expect(openBootstrap.runtimeRoot).toBe(path.join('C:/Program Files/PartiCraft/resources', 'runtime'));
      expect(openBootstrap.unifiedSolverLauncher).toBe(mpmExe);
      expect(openBootstrap.localUnifiedSolver).toBe(true);

      vi.resetModules();
      mocks.appPath = 'C:/Program Files/PartiCraft/resources/app.asar';
      const asarBootstrap = await import('./bootstrap');
      expect(asarBootstrap.workspaceRoot).toBe(openBootstrap.workspaceRoot);
      expect(asarBootstrap.runtimeRoot).toBe(openBootstrap.runtimeRoot);
      expect(asarBootstrap.unifiedSolverLauncher).toBe(mpmExe);
    } finally {
      if (previousResourcesPath) {
        Object.defineProperty(process, 'resourcesPath', previousResourcesPath);
      } else {
        delete (process as { resourcesPath?: string }).resourcesPath;
      }
    }
  });

  it('activates explicit PARTICRAFT_UNIFIED_SOLVER_ENTRY without PARTICRAFT_UNIFIED_SOLVER=1 and detects third_party capsule', async () => {
    const explicitPath = 'F:/custom-capsule/mpm-solver.exe';
    process.env.PARTICRAFT_UNIFIED_SOLVER_ENTRY = explicitPath;
    mocks.exists.mockImplementation(
      (target: string) =>
        path.resolve(String(target)) === path.resolve(explicitPath) ||
        String(target).endsWith('service.token')
    );

    const explicitBootstrap = await import('./bootstrap');
    expect(explicitBootstrap.unifiedSolverLauncher).toBe(path.resolve(explicitPath));
    expect(explicitBootstrap.localUnifiedSolver).toBe(true);
    expect(process.env.PARTICRAFT_UNIFIED_SOLVER).toBe('1');

    vi.resetModules();
    delete process.env.PARTICRAFT_UNIFIED_SOLVER;
    delete process.env.PARTICRAFT_UNIFIED_SOLVER_ENTRY;
    const thirdPartyDevExe = path.join(
      path.resolve('C:/workspace'),
      'third_party',
      'mpm-solver-win64',
      'mpm-solver.exe'
    );
    mocks.exists.mockImplementation(
      (target: string) =>
        path.resolve(String(target)) === path.resolve(thirdPartyDevExe) ||
        String(target).endsWith('service.token')
    );

    const devCapsuleBootstrap = await import('./bootstrap');
    expect(devCapsuleBootstrap.unifiedSolverLauncher).toBe(thirdPartyDevExe);
    expect(devCapsuleBootstrap.localUnifiedSolver).toBe(true);
    expect(process.env.PARTICRAFT_UNIFIED_SOLVER).toBe('1');
  });

  it('never implicitly falls back to sibling ../unified-mpm-solver/main.py unless PARTICRAFT_DEV_SOLVER_SOURCE=1 is explicitly opted in', async () => {
    const workspaceDir = path.resolve('C:/workspace');
    const siblingSolverPy = path.join(path.dirname(workspaceDir), 'unified-mpm-solver', 'main.py');
    const contractsVersion = path.join(workspaceDir, 'contracts', 'solver_public', 'VERSION');

    // Sibling ../unified-mpm-solver/main.py exists on disk, but no binary capsule and no opt-in flag.
    process.env.PARTICRAFT_UNIFIED_SOLVER = '1'; // stale inherited shell flag must also be cleared
    mocks.exists.mockImplementation((target: string) => {
      const normalized = path.resolve(String(target));
      return (
        normalized === path.resolve(siblingSolverPy) ||
        normalized === path.resolve(contractsVersion) ||
        String(target).endsWith('service.token')
      );
    });

    const missingSolverBootstrap = await import('./bootstrap');
    expect(missingSolverBootstrap.unifiedSolverLauncher).toBeUndefined();
    expect(missingSolverBootstrap.localUnifiedSolver).toBe(false);
    expect(missingSolverBootstrap.preprocessingOnly).toBe(false);
    expect(process.env.PARTICRAFT_EDITION).toBe('full');
    expect(process.env.PARTICRAFT_UNIFIED_SOLVER).toBeUndefined();
    expect(process.env.PARTICRAFT_STUDIO_ROOT).toBe(workspaceDir);

    // Explicit developer opt-in (PARTICRAFT_DEV_SOLVER_SOURCE=1) in unpackaged mode selects sibling main.py.
    vi.resetModules();
    process.env.PARTICRAFT_DEV_SOLVER_SOURCE = '1';
    const optInDevBootstrap = await import('./bootstrap');
    expect(optInDevBootstrap.unifiedSolverLauncher).toBe(path.resolve(siblingSolverPy));
    expect(optInDevBootstrap.localUnifiedSolver).toBe(true);
    expect(process.env.PARTICRAFT_UNIFIED_SOLVER).toBe('1');

    // Packaged mode never escapes to sibling ../unified-mpm-solver/main.py even if PARTICRAFT_DEV_SOLVER_SOURCE=1.
    const previousResourcesPath = Object.getOwnPropertyDescriptor(process, 'resourcesPath');
    Object.defineProperty(process, 'resourcesPath', {
      configurable: true,
      value: 'C:/Program Files/PartiCraft/resources',
    });
    try {
      vi.resetModules();
      mocks.packaged = true;
      mocks.appPath = 'C:/Program Files/PartiCraft/resources/app';
      const packagedBootstrap = await import('./bootstrap');
      expect(packagedBootstrap.unifiedSolverLauncher).toBeUndefined();
      expect(packagedBootstrap.localUnifiedSolver).toBe(false);
    } finally {
      if (previousResourcesPath) {
        Object.defineProperty(process, 'resourcesPath', previousResourcesPath);
      } else {
        delete (process as { resourcesPath?: string }).resourcesPath;
      }
    }
  });

  it('strips host OTEL/PostHog/telemetry environment variables', async () => {
    const genaiCaptureKey = ['OTEL_INSTRUMENTATION_GENAI', 'CAPTURE_MESSAGE_CONTENT'].join('_');
    Object.assign(process.env, {
      [genaiCaptureKey]: 'true', // synthetic test fixture
      OTEL_EXPORTER_OTLP_ENDPOINT: 'https://otel.invalid',
      OTEL_SDK_DISABLED: 'false',
      POSTHOG_API_KEY: 'phc_synthetic_test_token',
      PARTICRAFT_TELEMETRY_ENABLED: 'true',
      PARTICRAFT_TELEMETRY_HOST: 'https://telemetry.invalid',
      TIANIX_TELEMETRY_ENABLED: '1',
    });

    await import('./bootstrap');

    expect(process.env.PARTICRAFT_TELEMETRY_ENABLED).toBeUndefined();
    expect(process.env.PARTICRAFT_TELEMETRY_HOST).toBeUndefined();
    expect(process.env[genaiCaptureKey]).toBeUndefined();
    expect(process.env.OTEL_EXPORTER_OTLP_ENDPOINT).toBeUndefined();
    expect(process.env.OTEL_SDK_DISABLED).toBeUndefined();
    expect(process.env.POSTHOG_API_KEY).toBeUndefined();
    expect(process.env.TIANIX_TELEMETRY_ENABLED).toBeUndefined();
  });
});
