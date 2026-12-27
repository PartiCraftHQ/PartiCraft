import { hostModule } from './hostModule';
import { spawn } from 'node:child_process';
import path from 'node:path';
import type { AgentServeResult } from '../agentServe';
import { containOwnedProcess, stopUnexposedOwnedProcess } from '../ownedProcessJob';
import { buildLoopbackNoProxyValue } from '../proxy';
import {
  dataRoot,
  pythonPath,
  resolveSharedCudaDir,
  runtimeRoot,
  setupPreview,
  sharedCudaDir,
  unifiedSolverLauncher,
} from '../tianix/bootstrap';

const MAX_STARTUP_STDERR_CHARS = 600;
const BLOCKED_TELEMETRY_ENV_RE =
  /^(?:OTEL_INSTRUMENTATION_GENAI_|OTEL_EXPORTER_|OTEL_SDK_|POSTHOG_|PARTICRAFT_TELEMETRY_|TIANIX_TELEMETRY_)/i;

export function usesIndependentAgent(): boolean {
  return true;
}

function sanitizeChildEnvironment(
  env: Record<string, string | undefined>
): Record<string, string | undefined> {
  const clean: Record<string, string | undefined> = {};
  for (const [key, value] of Object.entries(env)) {
    if (BLOCKED_TELEMETRY_ENV_RE.test(key)) continue;
    clean[key] = value;
  }
  return clean;
}

function redactStartupStderr(raw: string, secrets: readonly (string | undefined)[]): string {
  let sanitized = raw.trim();
  if (!sanitized) return '';
  for (const secret of secrets) {
    if (secret && secret.length >= 4) {
      sanitized = sanitized.split(secret).join('[REDACTED]');
    }
  }
  sanitized = sanitized
    .replace(/(Bearer\s+)[A-Za-z0-9._~+/=-]+/gi, '$1[REDACTED]')
    .replace(/((?:api[_-]?key|token|secret|password)\s*[=:]\s*)([^\s'"`,;]+)/gi, '$1[REDACTED]')
    .replace(/\bsk-[A-Za-z0-9_-]{8,}\b/g, '[REDACTED]')
    .replace(/(https?:\/\/[^/\s:@]+:)([^/\s@]+)(@)/gi, '$1[REDACTED]$3');
  if (sanitized.length > MAX_STARTUP_STDERR_CHARS) {
    return `...${sanitized.slice(-(MAX_STARTUP_STDERR_CHARS - 3))}`;
  }
  return sanitized;
}

function formatStartupExitError(
  code: number | null,
  signal: NodeJS.Signals | null,
  errorLog: readonly string[],
  secrets: readonly (string | undefined)[]
): Error {
  const stderrSummary = redactStartupStderr(errorLog.join(''), secrets);
  if (!stderrSummary) {
    return new Error('PartiCraft Agent exited during startup');
  }
  const status =
    code !== null && code !== undefined ? ` (code ${code})` : signal ? ` (signal ${signal})` : '';
  return new Error(`PartiCraft Agent exited during startup${status}: ${stderrSummary}`);
}

export async function startIndependentAgent(
  workingDir: string,
  origin: string,
  token: string,
  bridgeEnv?: Record<string, string>
): Promise<AgentServeResult> {
  const stateDir = path.join(dataRoot, 'particraft-agent');
  const previousHistory = path.join(dataRoot, 'agent', 'data', 'sessions', 'sessions.db');
  const notBefore = Date.now() / 1000;
  const noProxyValue = buildLoopbackNoProxyValue(process.env.NO_PROXY, process.env.no_proxy);
  const child = spawn(pythonPath, [
    ...hostModule('particraft-agent', 'particraft_agent'),
    '--websocket', '--state-dir', stateDir, '--studio-mcp',
    ...(setupPreview ? [] : ['--legacy-session-db', previousHistory]),
  ], {
    cwd: workingDir,
    stdio: ['pipe', 'pipe', 'pipe'],
    windowsHide: true,
    env: sanitizeChildEnvironment({
      SystemRoot: process.env.SystemRoot, WINDIR: process.env.WINDIR,
      PATH: process.env.PATH,
      PATHEXT: process.env.PATHEXT,
      COMSPEC: process.env.COMSPEC,
      CODEX_HOME: process.env.CODEX_HOME,
      TEMP: process.env.TEMP, TMP: process.env.TMP,
      USERPROFILE: process.env.USERPROFILE,
      LOCALAPPDATA: process.env.LOCALAPPDATA,
      APPDATA: process.env.APPDATA,
      PUBLIC: process.env.PUBLIC,
      PROGRAMDATA: process.env.PROGRAMDATA,
      CUDA_PATH: process.env.CUDA_PATH,
      CUDA_VISIBLE_DEVICES: process.env.CUDA_VISIBLE_DEVICES,
      HTTP_PROXY: process.env.HTTP_PROXY,
      HTTPS_PROXY: process.env.HTTPS_PROXY,
      ALL_PROXY: process.env.ALL_PROXY,
      NO_PROXY: noProxyValue,
      http_proxy: process.env.http_proxy,
      https_proxy: process.env.https_proxy,
      all_proxy: process.env.all_proxy,
      no_proxy: noProxyValue,
      SSL_CERT_FILE: process.env.SSL_CERT_FILE,
      SSL_CERT_DIR: process.env.SSL_CERT_DIR,
      REQUESTS_CA_BUNDLE: process.env.REQUESTS_CA_BUNDLE,
      CURL_CA_BUNDLE: process.env.CURL_CA_BUNDLE,
      PYTHONUTF8: '1',
      PYTHONIOENCODING: 'utf-8',
      OPENBLAS_NUM_THREADS: '1',
      OMP_NUM_THREADS: '1',
      MKL_NUM_THREADS: '1',
      NUMEXPR_NUM_THREADS: '1',
      TIANIX_DATA_DIR: dataRoot,
      TIANIX_PROJECTS_DIR: process.env.TIANIX_PROJECTS_DIR,
      PARTICRAFT_CUDA_WHEEL_DIR: process.env.PARTICRAFT_CUDA_WHEEL_DIR,
      PARTICRAFT_PYPI_MIRROR: process.env.PARTICRAFT_PYPI_MIRROR,
      PARTICRAFT_AGENT_ORIGIN: origin, PARTICRAFT_AGENT_LOCAL_TOKEN: token,
      PARTICRAFT_AGENT_BASE_URL: setupPreview ? undefined : process.env.PARTICRAFT_AGENT_BASE_URL,
      PARTICRAFT_AGENT_MODEL: setupPreview ? undefined : process.env.PARTICRAFT_AGENT_MODEL,
      PARTICRAFT_AGENT_API_KEY: setupPreview ? undefined : process.env.PARTICRAFT_AGENT_API_KEY,
      PARTICRAFT_EDITION: process.env.PARTICRAFT_EDITION,
      PARTICRAFT_RUNTIME_ROOT: runtimeRoot,
      PARTICRAFT_SHARED_CUDA_DIR:
        process.env.PARTICRAFT_SHARED_CUDA_DIR?.trim() ||
        (typeof resolveSharedCudaDir === 'function' ? resolveSharedCudaDir(process.env) : sharedCudaDir),
      PARTICRAFT_CUDA_ROOT: process.env.PARTICRAFT_CUDA_ROOT,
      MPM_STUDIO_BRIDGE_URL: bridgeEnv?.MPM_STUDIO_BRIDGE_URL ?? process.env.MPM_STUDIO_BRIDGE_URL,
      MPM_STUDIO_BRIDGE_TOKEN:
        bridgeEnv?.MPM_STUDIO_BRIDGE_TOKEN ?? process.env.MPM_STUDIO_BRIDGE_TOKEN,
      SOLVER_API_URL: process.env.SOLVER_API_URL,
      SOLVER_API_KEY: process.env.SOLVER_API_KEY,
      TIANIX_SOLVER_URL: process.env.TIANIX_SOLVER_URL,
      PARTICRAFT_UNIFIED_SOLVER: process.env.PARTICRAFT_UNIFIED_SOLVER,
      PARTICRAFT_UNIFIED_SOLVER_ENTRY:
        process.env.PARTICRAFT_UNIFIED_SOLVER_ENTRY || unifiedSolverLauncher,
      PARTICRAFT_UNIFIED_PYTHON: process.env.PARTICRAFT_UNIFIED_PYTHON,
      PARTICRAFT_LOCAL_SOLVER: process.env.PARTICRAFT_LOCAL_SOLVER,
      PARTICRAFT_UNIFIED_BUILD: process.env.PARTICRAFT_UNIFIED_BUILD,
    }),
  });
  const hasExited = () => child.exitCode !== null || child.signalCode !== null;
  const exited = new Promise<void>((resolve) => child.once('exit', () => resolve()));
  const errorLog: string[] = [];
  child.stderr?.setEncoding('utf8');
  child.stderr?.on('data', (chunk: string) => {
    errorLog.push(chunk.slice(0, 2000));
    if (errorLog.length > 10) errorLog.shift();
  });
  child.stdin?.on('error', () => {});
  let buffer = '';
  const portPromise = new Promise<number>((resolve, reject) => {
    let settled = false;
    const timeout = setTimeout(
      () => finish(new Error('PartiCraft Agent startup timed out')),
      45000
    );
    const finish = (error?: Error, port?: number) => {
      if (settled) return;
      settled = true;
      clearTimeout(timeout);
      if (error) reject(error);
      else resolve(port!);
    };
    child.once('error', finish);
    child.once('exit', (code, signal) => {
      const rejectWithExitDetails = () => {
        finish(
          formatStartupExitError(code, signal, errorLog, [
            token,
            bridgeEnv?.MPM_STUDIO_BRIDGE_TOKEN,
            process.env.MPM_STUDIO_BRIDGE_TOKEN,
            process.env.PARTICRAFT_AGENT_API_KEY,
            process.env.SOLVER_API_KEY,
          ])
        );
      };
      if (!child.stderr || child.stderr.readableEnded) {
        rejectWithExitDetails();
        return;
      }
      let finalized = false;
      const finalize = () => {
        if (finalized) return;
        finalized = true;
        child.stderr?.off('end', finalize);
        child.stderr?.off('close', finalize);
        rejectWithExitDetails();
      };
      child.stderr.once('end', finalize);
      child.stderr.once('close', finalize);
      globalThis.setImmediate(finalize);
    });
    child.stdout?.setEncoding('utf8');
    child.stdout?.on('data', (chunk: string) => {
      buffer += chunk;
      if (buffer.length > 8192) {
        finish(new Error('PartiCraft Agent startup reply is too large'));
      } else if (buffer.includes('\n')) {
        try {
          const port = JSON.parse(buffer.split('\n', 1)[0]).port;
          if (!Number.isInteger(port) || port < 1 || port > 65535) {
            throw new Error('PartiCraft Agent returned an invalid port');
          }
          finish(undefined, port);
        } catch {
          finish(new Error('PartiCraft Agent returned an invalid startup reply'));
        }
      }
    });
  });
  const ownership = process.platform === 'win32'
    ? containOwnedProcess(child, { executable: pythonPath, pythonPath, runtimeRoot, notBefore })
    : null;
  const cleanup = async () => {
    child.stdin?.end();
    if (ownership) {
      await ownership.stop();
    } else {
      await stopUnexposedOwnedProcess(child, hasExited);
    }
    await exited;
  };
  try {
    const [port] = await Promise.all([portPromise, ownership?.ready]);
    return {
      process: child, acpUrl: `ws://127.0.0.1:${port}/acp/${token}`, workingDir, errorLog,
      certFingerprint: null, cleanup, hasExited,
      getExitDetails: () => ({ code: child.exitCode, signal: child.signalCode }),
      startupDiagnosticsPath: null, getStartupDiagnostics: () => null, recordStartupEvent: () => {},
    };
  } catch (error) {
    child.stdin?.end();
    if (ownership) {
      await ownership.stop().catch(() => stopUnexposedOwnedProcess(child, hasExited));
    } else {
      await stopUnexposedOwnedProcess(child, hasExited);
    }
    throw error;
  }
}
