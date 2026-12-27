import { spawn, type ChildProcessWithoutNullStreams } from 'node:child_process';
import { pythonPath, runtimeRoot } from '../tianix/bootstrap';

type IdentityStatus = 'verified' | 'pending' | 'stopped' | 'unknown';
type Receipt = Record<string, unknown>;
type Observation = {
  status: IdentityStatus;
  ready: Promise<IdentityStatus>;
  child?: ChildProcessWithoutNullStreams;
};
const observations = new Map<string, Observation>();

// Context/window changes share one physical process observer. An exact OS
// creation token survives receipt rewrites and distinguishes recycled PIDs.
const keyOf = (engine: Receipt) =>
  JSON.stringify([
    engine.provider,
    engine.pid,
    engine.runtime_id ?? null,
    engine.process_identity ?? engine.started_at ?? null,
  ]);

function observe(engine: Receipt): Observation {
  const key = keyOf(engine);
  const existing = observations.get(key);
  if (existing) return existing;
  let accept!: (status: IdentityStatus) => void;
  const result: Observation = {
    status: 'pending',
    ready: new Promise((resolve) => {
      accept = resolve;
    }),
  };
  observations.set(key, result);
  const finish = (status: IdentityStatus) => {
    result.status = status;
    accept(status);
  };
  try {
    const child = spawn(
      pythonPath,
      ['-I', '-X', 'utf8', '-m', 'tianix_solver_mcp.native_geometry', '--watch-engine'],
      {
        windowsHide: true,
        env: {
          ...process.env,
          PARTICRAFT_RUNTIME_ROOT: runtimeRoot,
          PYTHONUTF8: '1',
          PYTHONIOENCODING: 'utf-8',
        },
      }
    );
    result.child = child;
    // No API key, command line or Python diagnostic output becomes UI content.
    child.stderr.resume();
    let buffer = '';
    child.stdout.setEncoding('utf8');
    child.stdout.on('data', (chunk: string) => {
      buffer += chunk;
      if (buffer.length > 4096) {
        finish('unknown');
        child.stdin.end();
        return;
      }
      const lines = buffer.split('\n');
      buffer = lines.pop()!;
      for (const line of lines) {
        try {
          const status = JSON.parse(line).status;
          if (['verified', 'stopped', 'unknown'].includes(status)) finish(status);
          else finish('unknown');
        } catch {
          finish('unknown');
        }
      }
    });
    child.once('error', () => finish('unknown'));
    child.once('exit', () => {
      if (result.status === 'verified' || result.status === 'pending') finish('stopped');
    });
    child.stdin.on('error', () => finish('unknown'));
    child.stdin.write(JSON.stringify(engine) + '\n');
    const timeout = setTimeout(() => {
      if (result.status === 'pending') {
        finish('unknown');
        child.stdin.end();
      }
    }, 5000);
    timeout.unref?.();
    result.ready.finally(() => clearTimeout(timeout));
  } catch {
    finish('unknown');
  }
  return result;
}

export function nativeEngineIdentityStatus(engine: Receipt): IdentityStatus {
  return observe(engine).status;
}

export function verifyNativeEngineIdentity(engine: Receipt): Promise<IdentityStatus> {
  return observe(engine).ready;
}

export function closeNativeEngineObservers() {
  for (const item of observations.values()) item.child?.stdin.end();
  observations.clear();
}
