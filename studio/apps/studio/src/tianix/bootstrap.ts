// Loaded before any module reads Electron paths or Agent configuration.
import { app } from 'electron';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { randomBytes } from 'node:crypto';
import { config } from 'dotenv';
import { MPM_STATE_DIRECTORY } from '../compute/mpmRuntime';
import { ensureLoopbackNoProxy } from '../proxy';
import {
  buildAppDisplayName,
  buildAppUserModelId,
  normalizeAppVersion,
  toSafeVersionToken,
} from '../utils/appVersion';

// Guarantee loopback addresses always bypass HTTP/HTTPS/ALL proxies at the
// earliest startup stage before any local daemon or HTTP client initializes.
ensureLoopbackNoProxy(process.env);

export const TELEMETRY_ENV_BLOCKLIST_RE =
  /^(?:OTEL_INSTRUMENTATION_GENAI_|OTEL_EXPORTER_|OTEL_SDK_|POSTHOG_|PARTICRAFT_TELEMETRY_|TIANIX_TELEMETRY_)/i;

export function purifyTelemetryEnvironment(env: NodeJS.ProcessEnv = process.env): void {
  for (const name of Object.keys(env)) {
    if (TELEMETRY_ENV_BLOCKLIST_RE.test(name)) {
      delete env[name];
    }
  }
}

purifyTelemetryEnvironment(process.env);

export const setupPreview = app.isPackaged && process.argv.includes('--preview-setup');
export const setupDataRoot = setupPreview
  ? fs.mkdtempSync(path.join(app.getPath('temp'), 'PartiCraft-Setup-'))
  : undefined;
if (setupDataRoot) {
  for (const name of Object.keys(process.env)) {
    if (
      /^(?:PARTICRAFT_(?:PROVIDER|MODEL|DEFAULT_(?:PROVIDER|MODEL)|PREDEFINED_MODELS|EXTERNAL_BACKEND)|TIANIX_|DOTENV_|OPENAI_|DEEPSEEK_|ANTHROPIC_|GOOGLE_|GEMINI_|ZHIPU_|ZAI_|XAI_|MOONSHOT_)/i.test(name) ||
      /(?:API_KEY|ACCESS_TOKEN|AUTH_TOKEN|CLIENT_SECRET)$/i.test(name)
    ) {
      delete process.env[name];
    }
  }
  process.env.PARTICRAFT_SETUP_PREVIEW = '1';
  process.env.PARTICRAFT_DISABLE_KEYRING = '1';
  process.env.DOTENV_CONFIG_PATH = path.join(setupDataRoot, 'credentials.env');
}

export const workspaceRoot = path.resolve(app.getAppPath(), '../..');
export const runtimeRoot = app.isPackaged
  ? path.join(process.resourcesPath, 'runtime')
  : process.env.PARTICRAFT_DEV_RUNTIME_ROOT || path.join(workspaceRoot, '.local', 'runtime');
const distributionFile = path.join(runtimeRoot, 'particraft-distribution.json');
const distribution: { edition?: string; included?: string[] } = fs.existsSync(distributionFile)
  ? JSON.parse(fs.readFileSync(distributionFile, 'utf8')) : {};
export const independentCad = distribution.included?.includes('precision_cad') === true;

const UNIFIED_SOLVER_BINARIES = [
  'mpm-solver.exe',
  'particraft-solver-engine.exe',
  'solver-engine.exe',
] as const;

export function resolveUnifiedSolverLauncher(): string | undefined {
  const explicitEntry = process.env.PARTICRAFT_UNIFIED_SOLVER_ENTRY?.trim();
  if (explicitEntry && fs.existsSync(explicitEntry)) {
    return path.resolve(explicitEntry);
  }
  const devSourceEnabled = process.env.PARTICRAFT_DEV_SOLVER_SOURCE?.trim() === '1';
  if (distribution.included?.includes('unified_solver') === true) {
    const bundledDir = path.join(runtimeRoot, 'unified-solver');
    for (const candidate of UNIFIED_SOLVER_BINARIES) {
      const full = path.join(bundledDir, candidate);
      if (fs.existsSync(full)) return full;
    }
    if (devSourceEnabled) {
      const bundledMainPy = path.join(bundledDir, 'main.py');
      if (fs.existsSync(bundledMainPy)) return bundledMainPy;
    }
  }
  const isStrictPackagedPreview =
    app.isPackaged &&
    distribution.edition === 'preprocessing' &&
    distribution.included?.includes('unified_solver') !== true;
  if (!isStrictPackagedPreview) {
    const thirdPartyCapsule = app.isPackaged
      ? process.resourcesPath
        ? path.join(process.resourcesPath, 'third_party', 'mpm-solver-win64', 'mpm-solver.exe')
        : undefined
      : path.join(workspaceRoot, 'third_party', 'mpm-solver-win64', 'mpm-solver.exe');
    if (thirdPartyCapsule && fs.existsSync(thirdPartyCapsule)) {
      return thirdPartyCapsule;
    }
    const bundledDir = path.join(runtimeRoot, 'unified-solver');
    for (const candidate of UNIFIED_SOLVER_BINARIES) {
      const full = path.join(bundledDir, candidate);
      if (fs.existsSync(full)) return full;
    }
    const releaseDir = process.env.PARTICRAFT_SOLVER_RELEASE_DIR?.trim();
    if (releaseDir) {
      for (const relativeCandidate of [
        'mpm-solver.exe',
        path.join('mpm-solver-win64', 'mpm-solver.exe'),
      ]) {
        const full = path.join(releaseDir, relativeCandidate);
        if (fs.existsSync(full)) return path.resolve(full);
      }
    }
    if (!app.isPackaged && devSourceEnabled) {
      for (const devCandidate of [
        path.join(path.dirname(workspaceRoot), 'unified-mpm-solver', 'main.py'),
        path.join(runtimeRoot, 'unified-solver', 'main.py'),
      ]) {
        if (fs.existsSync(devCandidate)) return path.resolve(devCandidate);
      }
    }
  }
  return undefined;
}

export const unifiedSolverLauncher = resolveUnifiedSolverLauncher();
// A separately provisioned local engine is enabled only by explicit runtime configuration.
export const localUnifiedSolver =
  Boolean(unifiedSolverLauncher) ||
  (process.env.PARTICRAFT_UNIFIED_SOLVER === '1' &&
    Boolean(process.env.TIANIX_SOLVER_URL && process.env.TIANIX_SOLVER_KEY));
const previewDistribution = distribution.edition === 'preprocessing';
export const preprocessingOnly =
  !localUnifiedSolver &&
  previewDistribution;
const previewDataNamespace = previewDistribution && !distribution.included?.includes('unified_solver');
export const appVersion = normalizeAppVersion(
  typeof app.getVersion === 'function' ? app.getVersion() : process.env.PARTICRAFT_VERSION
);
export const safeAppVersion = toSafeVersionToken(appVersion);
export const appDisplayName = buildAppDisplayName(appVersion, preprocessingOnly);
export const appUserModelId = buildAppUserModelId(
  appVersion,
  previewDataNamespace || preprocessingOnly
);
app.setName(appDisplayName);
app.setAppUserModelId(appUserModelId);
// Select the edition from the installation, never from an inherited shell flag.
process.env.PARTICRAFT_EDITION = preprocessingOnly ? 'preprocessing' : 'full';
if (localUnifiedSolver) {
  process.env.PARTICRAFT_UNIFIED_SOLVER = '1';
} else {
  delete process.env.PARTICRAFT_UNIFIED_SOLVER;
}
export function resolveSharedCudaDir(
  env: NodeJS.ProcessEnv = process.env,
  appDataDir?: string
): string {
  const override = env.PARTICRAFT_SHARED_CUDA_DIR?.trim();
  if (override) return override;
  let baseAppData = appDataDir?.trim();
  if (!baseAppData && typeof app?.getPath === 'function') {
    try {
      baseAppData = app.getPath('appData');
    } catch {
      baseAppData = undefined;
    }
  }
  if (!baseAppData) {
    baseAppData = env.APPDATA?.trim() || path.join(os.homedir(), 'AppData', 'Roaming');
  }
  return path.join(baseAppData, 'Tianix', 'shared-cuda');
}

export const sharedCudaDir = resolveSharedCudaDir();
export const dataRoot =
  setupDataRoot || process.env.TIANIX_DATA_DIR ||
  (app.isPackaged
    ? path.join(app.getPath('appData'), previewDataNamespace ? 'PartiCraft-Preview' : 'Tianix')
    : path.join(workspaceRoot, '.local', 'data'));
export const pythonPath = path.join(runtimeRoot, 'python', 'python.exe');
export const agentPath = path.join(runtimeRoot, 'agent', 'tianix-agent.exe');
const legacyPackagedProjectsRoot = () => path.join(app.getPath('documents'), 'Tianix');
export const projectsRoot =
  (setupDataRoot && path.join(setupDataRoot, 'projects')) || process.env.TIANIX_PROJECTS_DIR ||
  (app.isPackaged
    ? previewDataNamespace
      ? path.join(app.getPath('documents'), 'PartiCraft-Preview')
      : fs.existsSync(legacyPackagedProjectsRoot())
        ? legacyPackagedProjectsRoot()
        : path.join(app.getPath('documents'), 'PartiCraft')
    : path.join(dataRoot, 'projects'));

function parseVersionSortKey(dirName: string): number[] {
  const versionPart = dirName.replace(/^studio-v/i, '');
  return versionPart.split(/[^0-9]+/).filter(Boolean).map((part) => Number.parseInt(part, 10));
}

function compareStudioVersionDirsDesc(a: string, b: string): number {
  const pa = parseVersionSortKey(a);
  const pb = parseVersionSortKey(b);
  const maxLen = Math.max(pa.length, pb.length);
  for (let i = 0; i < maxLen; i += 1) {
    const diff = (pb[i] ?? 0) - (pa[i] ?? 0);
    if (diff !== 0) return diff;
  }
  return b.localeCompare(a, undefined, { numeric: true, sensitivity: 'base' });
}

function hasSeedableStudioData(dir: string): boolean {
  return (
    fs.existsSync(path.join(dir, 'settings.json')) ||
    fs.existsSync(path.join(dir, 'Partitions', 'particraft'))
  );
}

/**
 * On first launch of a newly versioned userData folder (`studio-v<VER>`),
 * non-destructively copy user preferences (`settings.json`) and the persisted
 * renderer partition (`Partitions/particraft`) from the newest existing
 * `studio-v*` folder or legacy `studio/` folder without modifying or deleting
 * the source version's data.
 */
export function seedVersionedUserData(
  dataRootDir: string,
  targetUserDataDir: string
): string | null {
  if (fs.existsSync(targetUserDataDir)) return null;

  const targetBaseLower = path.basename(targetUserDataDir).toLowerCase();
  const candidates: string[] = [];

  if (typeof fs.readdirSync === 'function' && fs.existsSync(dataRootDir)) {
    try {
      const versionedDirs = fs
        .readdirSync(dataRootDir, { withFileTypes: true })
        .filter(
          (entry) =>
            entry.isDirectory() &&
            /^studio-v.+$/i.test(entry.name) &&
            entry.name.toLowerCase() !== targetBaseLower
        )
        .map((entry) => entry.name)
        .sort(compareStudioVersionDirsDesc);
      for (const name of versionedDirs) {
        candidates.push(path.join(dataRootDir, name));
      }
    } catch {
      // Directory listing failure must never block startup.
    }
  }

  candidates.push(path.join(dataRootDir, 'studio'));

  const seedSource = candidates.find(
    (dir) =>
      path.resolve(dir).toLowerCase() !== path.resolve(targetUserDataDir).toLowerCase() &&
      fs.existsSync(dir) &&
      hasSeedableStudioData(dir)
  );
  if (!seedSource) return null;

  fs.mkdirSync(targetUserDataDir, { recursive: true });

  const srcSettings = path.join(seedSource, 'settings.json');
  const dstSettings = path.join(targetUserDataDir, 'settings.json');
  if (
    typeof fs.copyFileSync === 'function' &&
    fs.existsSync(srcSettings) &&
    !fs.existsSync(dstSettings)
  ) {
    try {
      fs.copyFileSync(srcSettings, dstSettings);
    } catch {
      // Keep startup resilient if a sibling instance briefly locks settings.json.
    }
  }

  const dstPartition = path.join(targetUserDataDir, 'Partitions', 'particraft');
  if (typeof fs.cpSync === 'function' && !fs.existsSync(dstPartition)) {
    const srcParticraft = path.join(seedSource, 'Partitions', 'particraft');
    if (fs.existsSync(srcParticraft)) {
      try {
        fs.mkdirSync(path.dirname(dstPartition), { recursive: true });
        fs.cpSync(srcParticraft, dstPartition, { recursive: true, force: false });
      } catch {
        // Ignore transient LevelDB lock errors when copying from a running sibling version.
      }
    }
  }

  return seedSource;
}

export const studioUserDataDir = path.join(dataRoot, `studio-v${safeAppVersion}`);
seedVersionedUserData(dataRoot, studioUserDataDir);

for (const dir of [
  dataRoot,
  projectsRoot,
  studioUserDataDir,
  path.join(dataRoot, 'logs'),
]) {
  fs.mkdirSync(dir, { recursive: true });
}
app.setPath('userData', studioUserDataDir);
// A setup preview starts without the normal workspace's credential files.
if (process.env.PARTICRAFT_SETUP_PREVIEW !== '1') {
  config({ path: path.join(dataRoot, 'credentials.env'), quiet: true });
  if (!app.isPackaged) config({ path: path.join(workspaceRoot, '.env'), quiet: true });
}
purifyTelemetryEnvironment(process.env);

// The independent MPM service retains its own database/token across compatible
// engine upgrades. Its persistent namespace never selects the executable.
export const solverStateRoot = path.join(dataRoot, MPM_STATE_DIRECTORY);
fs.mkdirSync(solverStateRoot, { recursive: true });
export const solverTokenFile = path.join(solverStateRoot, 'service.token');
if (!process.env.TIANIX_SOLVER_URL && !fs.existsSync(solverTokenFile)) {
  try {
    fs.writeFileSync(solverTokenFile, randomBytes(32).toString('hex'), { flag: 'wx', mode: 0o600 });
  } catch (error) {
    if ((error as { code?: string }).code !== 'EEXIST') throw error;
  }
}

Object.assign(process.env, {
  PARTICRAFT_PATH_ROOT: path.join(dataRoot, 'agent'),
  PARTICRAFT_WORKING_DIR: projectsRoot,
  MPM_PYTHON: pythonPath,
  TIANIX_MPM_UPSTREAM: process.env.TIANIX_SOLVER_URL || 'http://127.0.0.1:18789',
  TIANIX_MPM_UPSTREAM_KEY: process.env.TIANIX_SOLVER_URL
    ? process.env.TIANIX_SOLVER_KEY || ''
    : fs.readFileSync(solverTokenFile, 'utf8').trim(),
  SOLVER_API_URL: `http://127.0.0.1:${setupPreview ? 0 : preprocessingOnly ? 18888 : 18788}`,
  SOLVER_API_KEY: process.env.TIANIX_SOLVER_KEY || randomBytes(32).toString('hex'),
  PYTHONUTF8: '1',
  PYTHONIOENCODING: 'utf-8',
  PARTICRAFT_RUNTIME_ROOT: runtimeRoot,
  ...(fs.existsSync(path.join(workspaceRoot, 'contracts', 'solver_public', 'VERSION')) &&
  !process.env.PARTICRAFT_STUDIO_ROOT?.trim()
    ? { PARTICRAFT_STUDIO_ROOT: workspaceRoot }
    : {}),
  PARTICRAFT_SHARED_CUDA_DIR: sharedCudaDir,
  PARTICRAFT_GEOMETRY_REQUIRE_HOST: '1',
});
// An inherited development path must never override the installed runtime.
delete process.env.PARTICRAFT_AGENT_BINARY;
delete process.env.MPM_SOLVER_ROOT;
// Defaults are a first-run fallback. The Agent's persisted active provider/model
// remains authoritative; an OpenAI-compatible protocol is not an OpenAI account.
process.env.PARTICRAFT_DEFAULT_PROVIDER ||=
  process.env.PARTICRAFT_PROVIDER ||
  (process.env.DEEPSEEK_API_KEY ? 'custom_deepseek' : '');
process.env.PARTICRAFT_DEFAULT_MODEL ||=
  process.env.PARTICRAFT_MODEL ||
  (process.env.DEEPSEEK_API_KEY && process.env.PARTICRAFT_DEFAULT_PROVIDER === 'custom_deepseek'
    ? 'deepseek-flash'
    : '');
process.env.PATH =
  path.dirname(pythonPath) + path.delimiter + (process.env.PATH ?? process.env.Path ?? '');
