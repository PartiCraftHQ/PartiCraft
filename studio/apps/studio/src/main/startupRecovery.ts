import { spawnSync } from 'node:child_process';
import crypto from 'node:crypto';
import fs from 'node:fs';
import net from 'node:net';
import path from 'node:path';
import YAML from 'yaml';

export const RUNTIME_STATE_FILE = 'runtime-state.json';
const RUNTIME_STATE_FILE_RE = /^runtime-state(?:-[a-f0-9]{12})?\.json$/i;

const SQUIRREL_CLEANUP_ARGS = new Set([
  '--squirrel-install',
  '--squirrel-updated',
  '--squirrel-uninstall',
  '--squirrel-obsolete',
]);

const SQUIRREL_LIFECYCLE_ARGS = new Set([...SQUIRREL_CLEANUP_ARGS, '--squirrel-firstrun']);

const NATIVE_MANAGED_BINARIES = new Set([
  'tianix-agent',
  'tianix-agent.exe',
  'mpm-solver',
  'mpm-solver.exe',
  'particraft-solver-engine',
  'particraft-solver-engine.exe',
  'solver-engine',
  'solver-engine.exe',
]);

const PYTHON_BINARIES = new Set([
  'python',
  'python.exe',
  'python3',
  'python3.exe',
  'pythonw',
  'pythonw.exe',
]);

const MANAGED_COMMAND_TOKENS = [
  'tianix_compute',
  'mpm-launcher',
  'agent_interface',
  'particraft_agent',
  'tianix_solver_mcp',
  'mpm-solver',
  'particraft-solver-engine',
  'solver-engine',
] as const;

const MANAGED_RUNTIME_PYTHON_RE =
  /(?:[\\/](?:particraft|particraft-preview|tianix)[\\/].*[\\/]runtime[\\/]python[\\/]pythonw?(?:\.exe)?$|[\\/]\.local[\\/]runtime[\\/]python[\\/]pythonw?(?:\.exe)?$)/i;

export interface PersistedServiceProcessRecord {
  pid: number;
  executable?: string;
  expectedToken?: string;
  startedAtMs?: number;
}

export interface ProcessIdentitySnapshot {
  pid: number;
  name?: string;
  executablePath?: string;
  commandLine?: string;
  startedAtMs?: number;
}

export interface PersistedRuntimeState {
  ownerPid: number;
  appVersion: string;
  exePath: string;
  runtimeRoot: string;
  services: {
    mpm?: PersistedServiceProcessRecord;
    compute?: PersistedServiceProcessRecord;
  };
  updatedAt: string;
}

export interface StartupRecoveryOptions {
  dataRoot: string;
  userDataDir?: string;
  particraftPathRoot?: string;
  currentExePath: string;
  currentRuntimeRoot: string;
  currentPythonPath: string;
  currentAppVersion: string;
  currentPid?: number;
  isAlive?: (pid: number) => boolean;
  inspectProcess?: (pid: number) => ProcessIdentitySnapshot | null;
  terminatePid?: (pid: number) => void;
}

export interface StartupRecoveryReport {
  staleInstallDetected: boolean;
  reapedPids: number[];
  skippedPids: number[];
  repairedConfigs: string[];
}

export function isSquirrelLifecycleArg(argv: readonly string[] = process.argv): boolean {
  return argv.some((arg) => SQUIRREL_LIFECYCLE_ARGS.has(arg.toLowerCase()));
}

export function isSquirrelCleanupArg(argv: readonly string[] = process.argv): boolean {
  return argv.some((arg) => SQUIRREL_CLEANUP_ARGS.has(arg.toLowerCase()));
}

export function isProcessAlive(pid: number): boolean {
  if (!Number.isInteger(pid) || pid <= 0) return false;
  try {
    process.kill(pid, 0);
    return true;
  } catch (error) {
    const code = (error as { code?: string }).code;
    return code === 'EPERM';
  }
}

/**
 * Inspect live OS process metadata for a candidate PID before any termination
 * decision. Returns null if the process does not exist or cannot be queried.
 */
export function inspectProcessIdentity(pid: number): ProcessIdentitySnapshot | null {
  if (!Number.isInteger(pid) || pid <= 0) return null;

  if (process.platform === 'win32') {
    const psScript = [
      '[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false)',
      `$p = Get-CimInstance Win32_Process -Filter "ProcessId = ${pid}" -ErrorAction SilentlyContinue`,
      'if ($null -eq $p) { exit 1 }',
      '$startedMs = if ($p.CreationDate) { [int64]([DateTimeOffset]$p.CreationDate).ToUnixTimeMilliseconds() } else { $null }',
      '[pscustomobject]@{',
      '  pid = [int]$p.ProcessId',
      '  name = $p.Name',
      '  executablePath = $p.ExecutablePath',
      '  commandLine = $p.CommandLine',
      '  startedAtMs = $startedMs',
      '} | ConvertTo-Json -Compress',
    ].join('\n');

    try {
      const res = spawnSync(
        'powershell.exe',
        ['-NoProfile', '-NonInteractive', '-Command', psScript],
        {
          windowsHide: true,
          timeout: 5000,
          encoding: 'utf8',
          stdio: ['ignore', 'pipe', 'ignore'],
        }
      );
      if (res.status === 0 && res.stdout?.trim()) {
        const parsed = JSON.parse(res.stdout.trim()) as {
          pid?: number;
          name?: string | null;
          executablePath?: string | null;
          commandLine?: string | null;
          startedAtMs?: number | null;
        };
        if (parsed && parsed.pid === pid) {
          return {
            pid,
            name: typeof parsed.name === 'string' ? parsed.name : undefined,
            executablePath:
              typeof parsed.executablePath === 'string' ? parsed.executablePath : undefined,
            commandLine: typeof parsed.commandLine === 'string' ? parsed.commandLine : undefined,
            startedAtMs:
              typeof parsed.startedAtMs === 'number' && Number.isFinite(parsed.startedAtMs)
                ? parsed.startedAtMs
                : undefined,
          };
        }
      }
    } catch {
      // Fall through to tasklist fallback for unambiguous native binary names only.
    }

    try {
      const tl = spawnSync('tasklist.exe', ['/FI', `PID eq ${pid}`, '/FO', 'CSV', '/NH'], {
        windowsHide: true,
        timeout: 2000,
        encoding: 'utf8',
        stdio: ['ignore', 'pipe', 'ignore'],
      });
      if (tl.status === 0 && tl.stdout?.trim()) {
        const firstLine = tl.stdout.trim().split(/\r?\n/)[0] ?? '';
        const match = /^"([^"]+)","(\d+)"/.exec(firstLine);
        if (match && Number.parseInt(match[2], 10) === pid) {
          return { pid, name: match[1] };
        }
      }
    } catch {
      return null;
    }
    return null;
  }

  try {
    const ps = spawnSync('ps', ['-p', String(pid), '-o', 'comm=,args='], {
      timeout: 2000,
      encoding: 'utf8',
      stdio: ['ignore', 'pipe', 'ignore'],
    });
    if (ps.status === 0 && ps.stdout?.trim()) {
      const line = ps.stdout.trim().split(/\r?\n/)[0]?.trim() ?? '';
      if (!line) return null;
      const firstSpace = line.indexOf(' ');
      const comm = firstSpace === -1 ? line : line.slice(0, firstSpace).trim();
      const args = firstSpace === -1 ? line : line.slice(firstSpace + 1).trim();
      return {
        pid,
        name: path.basename(comm),
        commandLine: args,
      };
    }
  } catch {
    return null;
  }
  return null;
}

function binaryBaseName(value?: string): string {
  if (!value) return '';
  return value.trim().split(/[\\/]/).pop()?.toLowerCase() ?? '';
}

/**
 * Verify that a live OS process snapshot genuinely belongs to a managed
 * background daemon and is NOT a recycled PID owned by an
 * unrelated user application (browser, IDE, user Python script, etc.).
 */
export function isVerifiedManagedProcess(
  record: PersistedServiceProcessRecord,
  snapshot: ProcessIdentitySnapshot | null
): boolean {
  if (!snapshot || snapshot.pid !== record.pid) return false;

  if (
    typeof record.startedAtMs === 'number' &&
    Number.isFinite(record.startedAtMs) &&
    typeof snapshot.startedAtMs === 'number' &&
    Number.isFinite(snapshot.startedAtMs) &&
    snapshot.startedAtMs > record.startedAtMs + 60_000
  ) {
    // Live process was created well after our persisted child was spawned -> recycled PID.
    return false;
  }

  const nameLower = binaryBaseName(snapshot.name) || binaryBaseName(snapshot.executablePath);
  const exePath = snapshot.executablePath ?? '';
  const cmdLineLower = (snapshot.commandLine ?? '').toLowerCase();
  const exeLower = exePath.toLowerCase();

  const isNativeManaged = NATIVE_MANAGED_BINARIES.has(nameLower);
  const isPython = PYTHON_BINARIES.has(nameLower);
  const hasManagedCommandToken =
    cmdLineLower.length > 0 &&
    MANAGED_COMMAND_TOKENS.some((token) => cmdLineLower.includes(token));
  const hasManagedRuntimePythonPath =
    exePath.length > 0 && MANAGED_RUNTIME_PYTHON_RE.test(exePath);

  const whitelisted =
    isNativeManaged || (isPython && (hasManagedCommandToken || hasManagedRuntimePythonPath));
  if (!whitelisted) return false;

  if (record.expectedToken?.trim()) {
    const expectedBase = binaryBaseName(record.expectedToken);
    if (cmdLineLower.length > 0 || exeLower.length > 0) {
      const matchesExpected =
        (expectedBase.length > 0 &&
          (cmdLineLower.includes(expectedBase) || exeLower.includes(expectedBase))) ||
        cmdLineLower.includes(record.expectedToken.trim().toLowerCase());
      if (!matchesExpected) return false;
    } else if (!isNativeManaged || nameLower !== expectedBase) {
      return false;
    }
  }

  return true;
}

function defaultTerminatePid(pid: number): void {
  if (!Number.isInteger(pid) || pid <= 0 || pid === process.pid) return;
  try {
    process.kill(pid, 'SIGKILL');
  } catch {
    // Ignore ESRCH / EPERM when best-effort cleaning verified orphaned child PIDs.
  }
}

export function computeInstallHash12(runtimeRoot: string): string {
  return crypto.createHash('sha256').update(normalizePathKey(runtimeRoot)).digest('hex').slice(0, 12);
}

export function runtimeStatePath(dataRoot: string, runtimeRoot?: string): string {
  const effectiveRoot = runtimeRoot?.trim() || process.env.PARTICRAFT_RUNTIME_ROOT?.trim() || '';
  if (!effectiveRoot) {
    return path.join(dataRoot, RUNTIME_STATE_FILE);
  }
  return path.join(dataRoot, `runtime-state-${computeInstallHash12(effectiveRoot)}.json`);
}

function parseServiceProcessRecord(raw: unknown): PersistedServiceProcessRecord | undefined {
  if (typeof raw === 'number' && Number.isInteger(raw) && raw > 0) {
    return { pid: raw };
  }
  if (!raw || typeof raw !== 'object') return undefined;
  const candidate = raw as Partial<PersistedServiceProcessRecord>;
  if (typeof candidate.pid !== 'number' || !Number.isInteger(candidate.pid) || candidate.pid <= 0) {
    return undefined;
  }
  return {
    pid: candidate.pid,
    executable: typeof candidate.executable === 'string' ? candidate.executable : undefined,
    expectedToken:
      typeof candidate.expectedToken === 'string' ? candidate.expectedToken : undefined,
    startedAtMs:
      typeof candidate.startedAtMs === 'number' && Number.isFinite(candidate.startedAtMs)
        ? candidate.startedAtMs
        : undefined,
  };
}

function readRuntimeStateFromFile(file: string): PersistedRuntimeState | null {
  try {
    if (!fs.existsSync(file)) return null;
    const parsed = JSON.parse(fs.readFileSync(file, 'utf8')) as {
      ownerPid?: unknown;
      appVersion?: unknown;
      exePath?: unknown;
      runtimeRoot?: unknown;
      services?: Record<string, unknown>;
      updatedAt?: unknown;
    };
    if (
      !parsed ||
      typeof parsed !== 'object' ||
      typeof parsed.ownerPid !== 'number' ||
      !Number.isInteger(parsed.ownerPid)
    ) {
      return null;
    }
    return {
      ownerPid: parsed.ownerPid,
      appVersion: typeof parsed.appVersion === 'string' ? parsed.appVersion : '',
      exePath: typeof parsed.exePath === 'string' ? parsed.exePath : '',
      runtimeRoot: typeof parsed.runtimeRoot === 'string' ? parsed.runtimeRoot : '',
      services:
        parsed.services && typeof parsed.services === 'object'
          ? {
              mpm: parseServiceProcessRecord(parsed.services.mpm),
              compute: parseServiceProcessRecord(parsed.services.compute),
            }
          : {},
      updatedAt: typeof parsed.updatedAt === 'string' ? parsed.updatedAt : '',
    };
  } catch {
    return null;
  }
}

export function readRuntimeState(
  dataRoot: string,
  runtimeRoot?: string
): PersistedRuntimeState | null {
  return readRuntimeStateFromFile(runtimeStatePath(dataRoot, runtimeRoot));
}

export function writeRuntimeState(
  dataRoot: string,
  state: PersistedRuntimeState,
  runtimeRoot?: string
): void {
  const file = runtimeStatePath(dataRoot, runtimeRoot ?? state.runtimeRoot);
  try {
    fs.mkdirSync(dataRoot, { recursive: true });
    const tmp = `${file}.${process.pid}.${Date.now()}.tmp`;
    fs.writeFileSync(tmp, JSON.stringify(state, null, 2), 'utf8');
    try {
      fs.renameSync(tmp, file);
    } catch {
      try {
        if (fs.existsSync(tmp)) fs.unlinkSync(tmp);
      } catch {
        // ignore temp cleanup failure
      }
      fs.writeFileSync(file, JSON.stringify(state, null, 2), 'utf8');
    }
  } catch {
    // Runtime state tracking is best-effort and must never block startup.
  }
}

export function updateRuntimeServicePid(
  dataRoot: string,
  backend: 'mpm' | 'compute',
  record: PersistedServiceProcessRecord | number | undefined,
  runtimeRoot?: string
): void {
  const existing = readRuntimeState(dataRoot, runtimeRoot);
  if (!existing || existing.ownerPid !== process.pid) return;
  const normalized =
    typeof record === 'number'
      ? Number.isInteger(record) && record > 0
        ? { pid: record }
        : undefined
      : record;
  const next: PersistedRuntimeState = {
    ...existing,
    services: {
      ...existing.services,
      [backend]: normalized,
    },
    updatedAt: new Date().toISOString(),
  };
  writeRuntimeState(dataRoot, next, runtimeRoot ?? existing.runtimeRoot);
}

export function clearRuntimeState(
  dataRoot: string,
  ownerPid = process.pid,
  runtimeRoot?: string
): void {
  const file = runtimeStatePath(dataRoot, runtimeRoot);
  const existing = readRuntimeStateFromFile(file);
  if (!existing || existing.ownerPid !== ownerPid) return;
  try {
    fs.unlinkSync(file);
  } catch {
    // ignore cleanup failure
  }
}

function normalizePathKey(value: string): string {
  return value ? path.resolve(value).toLowerCase() : '';
}

export function isStaleRuntimeState(
  previous: PersistedRuntimeState,
  current: {
    ownerPid: number;
    exePath: string;
    runtimeRoot: string;
  },
  checkAlive: (pid: number) => boolean = isProcessAlive,
  inspect: (pid: number) => ProcessIdentitySnapshot | null = inspectProcessIdentity
): boolean {
  if (previous.ownerPid === current.ownerPid) return false;
  if (!checkAlive(previous.ownerPid)) return true;
  // An executable may have moved while its owner was running. Only a process
  // created after the last state write proves that the live PID was recycled.
  const lastWrite = Date.parse(previous.updatedAt);
  const owner = inspect(previous.ownerPid);
  return owner?.pid === previous.ownerPid && owner.startedAtMs !== undefined &&
    Number.isFinite(lastWrite) && owner.startedAtMs > lastWrite + 1000;
}

function backupCorruptFile(filePath: string): void {
  try {
    const backup = `${filePath}.corrupt.${Date.now()}`;
    fs.renameSync(filePath, backup);
  } catch {
    try {
      fs.unlinkSync(filePath);
    } catch {
      // ignore
    }
  }
}

/**
 * Repair stale or corrupted persisted configurations left behind after an
 * overwrite install (v1 -> v2) or manual deletion of an older installation folder.
 */
export function sanitizePersistedConfigs(options: {
  userDataDir?: string;
  particraftPathRoot?: string;
  currentPythonPath: string;
}): string[] {
  const repaired: string[] = [];

  if (options.userDataDir) {
    const settingsFile = path.join(options.userDataDir, 'settings.json');
    if (fs.existsSync(settingsFile)) {
      try {
        const raw = fs.readFileSync(settingsFile, 'utf8');
        const parsed = JSON.parse(raw) as Record<string, unknown> | null;
        if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
          backupCorruptFile(settingsFile);
          repaired.push(settingsFile);
        } else {
          let dirty = false;
          const externalAgent = parsed.externalAgent as Record<string, unknown> | undefined;
          if (
            externalAgent &&
            typeof externalAgent === 'object' &&
            typeof externalAgent.workingDir === 'string' &&
            externalAgent.workingDir.trim() &&
            !fs.existsSync(externalAgent.workingDir)
          ) {
            delete externalAgent.workingDir;
            dirty = true;
          }
          if (dirty) {
            fs.writeFileSync(settingsFile, JSON.stringify(parsed, null, 2), 'utf8');
            repaired.push(settingsFile);
          }
        }
      } catch {
        backupCorruptFile(settingsFile);
        repaired.push(settingsFile);
      }
    }
  }

  if (options.particraftPathRoot) {
    const configFile = path.join(options.particraftPathRoot, 'config', 'config.yaml');
    if (fs.existsSync(configFile)) {
      try {
        const raw = fs.readFileSync(configFile, 'utf8');
        const parsed = YAML.parse(raw) as Record<string, unknown> | null;
        if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
          backupCorruptFile(configFile);
          repaired.push(configFile);
        } else {
          const extensions = parsed.extensions as
            | Record<string, Record<string, unknown>>
            | undefined;
          let dirty = false;
          if (extensions && typeof extensions === 'object') {
            for (const ext of Object.values(extensions)) {
              if (!ext || typeof ext !== 'object') continue;
              if (
                ext.bundled === true &&
                typeof ext.cmd === 'string' &&
                path.isAbsolute(ext.cmd) &&
                !fs.existsSync(ext.cmd) &&
                options.currentPythonPath &&
                fs.existsSync(options.currentPythonPath)
              ) {
                ext.cmd = options.currentPythonPath;
                dirty = true;
              }
            }
          }
          if (dirty) {
            const tmp = `${configFile}.recover.tmp`;
            fs.writeFileSync(tmp, YAML.stringify(parsed), 'utf8');
            fs.renameSync(tmp, configFile);
            repaired.push(configFile);
          }
        }
      } catch {
        backupCorruptFile(configFile);
        repaired.push(configFile);
      }
    }
  }

  return repaired;
}

function listRuntimeStateFiles(dataRoot: string, currentRuntimeRoot?: string): string[] {
  const files: string[] = [];
  const seen = new Set<string>();
  const addFile = (candidate: string) => {
    const key = normalizePathKey(candidate);
    if (!key || seen.has(key) || !fs.existsSync(candidate)) return;
    seen.add(key);
    files.push(candidate);
  };

  addFile(runtimeStatePath(dataRoot, currentRuntimeRoot));
  if (fs.existsSync(dataRoot)) {
    try {
      for (const entry of fs.readdirSync(dataRoot, { withFileTypes: true })) {
        if (entry.isFile() && RUNTIME_STATE_FILE_RE.test(entry.name)) {
          addFile(path.join(dataRoot, entry.name));
        }
      }
    } catch {
      // Directory listing failure must not block startup recovery.
    }
  }
  return files;
}

/**
 * Self-heal stale runtime lock state, verified orphaned solver subprocesses,
 * and stale persisted config paths on startup. Never terminates a historical
 * PID unless live OS process inspection confirms it matches a managed service,
 * and never interferes with another live PartiCraft version running concurrently.
 */
export function recoverStaleStartupState(options: StartupRecoveryOptions): StartupRecoveryReport {
  const currentPid = options.currentPid ?? process.pid;
  const checkAlive = options.isAlive ?? isProcessAlive;
  const inspect = options.inspectProcess ?? inspectProcessIdentity;
  const terminate = options.terminatePid ?? defaultTerminatePid;
  const reapedPids: number[] = [];
  const skippedPids: number[] = [];
  const seenPids = new Set<number>();
  let staleInstallDetected = false;
  let occupied = false;

  const currentStateFileKey = normalizePathKey(
    runtimeStatePath(options.dataRoot, options.currentRuntimeRoot)
  );
  for (const stateFile of listRuntimeStateFiles(options.dataRoot, options.currentRuntimeRoot)) {
    const previous = readRuntimeStateFromFile(stateFile);
    if (
      !previous ||
      !isStaleRuntimeState(
        previous,
        {
          ownerPid: currentPid,
          exePath: options.currentExePath,
          runtimeRoot: options.currentRuntimeRoot,
        },
        checkAlive,
        inspect
      )
    ) {
      if (previous && normalizePathKey(stateFile) === currentStateFileKey) occupied = true;
      continue;
    }

    staleInstallDetected = true;
    const candidateRecords = [previous.services.compute, previous.services.mpm].filter(
      (rec): rec is PersistedServiceProcessRecord =>
        Boolean(rec && Number.isInteger(rec.pid) && rec.pid > 0)
    );
    for (const record of candidateRecords) {
      if (record.pid === currentPid || seenPids.has(record.pid)) continue;
      seenPids.add(record.pid);
      if (!checkAlive(record.pid)) continue;
      const snapshot = inspect(record.pid);
      if (isVerifiedManagedProcess(record, snapshot)) {
        terminate(record.pid);
        reapedPids.push(record.pid);
      } else {
        skippedPids.push(record.pid);
      }
    }

    if (normalizePathKey(stateFile) !== currentStateFileKey) {
      try {
        fs.unlinkSync(stateFile);
      } catch {
        // Ignore stale file cleanup failures.
      }
    }
  }

  const repairedConfigs = sanitizePersistedConfigs({
    userDataDir: options.userDataDir,
    particraftPathRoot: options.particraftPathRoot,
    currentPythonPath: options.currentPythonPath,
  });

  if (!occupied) writeRuntimeState(
    options.dataRoot,
    {
      ownerPid: currentPid,
      appVersion: options.currentAppVersion,
      exePath: options.currentExePath,
      runtimeRoot: options.currentRuntimeRoot,
      services: {},
      updatedAt: new Date().toISOString(),
    },
    options.currentRuntimeRoot
  );

  return {
    staleInstallDetected,
    reapedPids,
    skippedPids,
    repairedConfigs,
  };
}

/** Only the current installation's recorded, orphaned service processes qualify. */
export function squirrelOrphans(
  state: PersistedRuntimeState,
  exePath: string,
  runtimeRoot: string,
  alive: (pid: number) => boolean,
  inspect: (pid: number) => ProcessIdentitySnapshot | null
): number[] {
  if (normalizePathKey(state.exePath) !== normalizePathKey(exePath) ||
      normalizePathKey(state.runtimeRoot) !== normalizePathKey(runtimeRoot) ||
      state.ownerPid <= 0 || alive(state.ownerPid)) return [];
  const pids: number[] = [];
  for (const record of Object.values(state.services)) {
    if (!record?.executable || !record.startedAtMs || record.pid === process.pid ||
        !normalizePathKey(record.executable).startsWith(normalizePathKey(runtimeRoot) + path.sep)) continue;
    const snapshot = inspect(record.pid);
    if (snapshot?.executablePath && snapshot.startedAtMs &&
        normalizePathKey(snapshot.executablePath) === normalizePathKey(record.executable) &&
        Math.abs(snapshot.startedAtMs - record.startedAtMs) < 5000 &&
        isVerifiedManagedProcess(record, snapshot)) pids.push(record.pid);
  }
  return pids;
}

export function cleanupOrphanedProcessesForSquirrel(): void {
  if (process.platform !== 'win32' || process.env.VITEST) return;
  const agentRoot = process.env.PARTICRAFT_PATH_ROOT;
  const runtime = path.join(path.dirname(process.execPath), 'resources', 'runtime');
  if (!agentRoot) return;
  const state = readRuntimeState(path.dirname(agentRoot), runtime);
  if (!state) return;
  for (const pid of squirrelOrphans(state, process.execPath, runtime, isProcessAlive, inspectProcessIdentity)) {
    defaultTerminatePid(pid);
  }
}

/**
 * Probe whether a preferred 127.0.0.1 loopback port is free; if another process
 * (e.g., a VPN tool or unkillable zombie) already occupies it, allocate a fresh
 * ephemeral loopback port so local solver/compute services still boot cleanly.
 */
export function resolveAvailableLoopbackPort(
  preferredPort: number,
  reserve?: (release: () => void) => void
): Promise<number> {
  const port = Number.isInteger(preferredPort) && preferredPort > 0 && preferredPort <= 65535
    ? preferredPort : 0;
  return new Promise<number>((resolve, reject) => {
    const server = net.createServer((socket) => socket.destroy());
    server.unref();
    server.once('error', (error: NodeJS.ErrnoException) => {
      if (port && (error.code === 'EADDRINUSE' || error.code === 'EACCES')) {
        void resolveAvailableLoopbackPort(0, reserve).then(resolve, reject);
      } else reject(error);
    });
    server.listen({ port, host: '127.0.0.1', exclusive: true }, () => {
      const address = server.address();
      if (!address || typeof address === 'string') {
        server.close();
        reject(new Error('无法分配本地回环端口'));
        return;
      }
      if (reserve) {
        reserve(() => { server.close(); });
        resolve(address.port);
      } else server.close(() => resolve(address.port));
    });
  });
}
