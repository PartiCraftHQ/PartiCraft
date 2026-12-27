import { spawn, type ChildProcess } from 'node:child_process';

/** A sent signal is not an exit acknowledgement, including at startup. */
export function stopUnexposedOwnedProcess(
  child: ChildProcess,
  hasExited: () => boolean,
  timeoutMs = 3000
): Promise<void> {
  if (hasExited() || child.exitCode !== null || child.signalCode !== null) return Promise.resolve();
  return new Promise((resolve, reject) => {
    const finish = (error?: Error) => {
      clearTimeout(deadline);
      child.off('exit', exited);
      if (error) reject(error);
      else resolve();
    };
    const exited = () => finish();
    const deadline = setTimeout(
      () => finish(new Error('启动失败后的Agent进程停止尚未确认。')),
      timeoutMs
    );
    child.once('exit', exited);
    try {
      child.kill('SIGKILL');
      if (hasExited() || child.exitCode !== null || child.signalCode !== null) finish();
    } catch (error) {
      finish(error instanceof Error ? error : new Error(String(error)));
    }
  });
}

/** Windows job ownership is established before the child becomes available. */
export function containOwnedProcess(
  child: ChildProcess,
  options: {
    executable: string;
    pythonPath: string;
    runtimeRoot: string;
    notBefore: number;
    timeoutMs?: number;
  }
) {
  let acceptReady!: () => void;
  let failReady!: (error: Error) => void;
  let acceptStop!: () => void;
  let failStop!: (error: Error) => void;
  let readySeen = false;
  let stopSeen = false;
  let stopping: Promise<void> | undefined;
  const ready = new Promise<void>((resolve, reject) => {
    acceptReady = resolve;
    failReady = reject;
  });
  const stopped = new Promise<void>((resolve, reject) => {
    acceptStop = resolve;
    failStop = reject;
  });
  // Startup and exit can race before callers attach their normal awaits.
  void ready.catch(() => {});
  void stopped.catch(() => {});
  const guard = spawn(
    options.pythonPath,
    ['-I', '-X', 'utf8', '-m', 'tianix_solver_mcp.owned_process_job'],
    {
      windowsHide: true,
      stdio: ['pipe', 'pipe', 'pipe'],
      env: {
        SystemRoot: process.env.SystemRoot,
        WINDIR: process.env.WINDIR,
        TEMP: process.env.TEMP,
        TMP: process.env.TMP,
        PARTICRAFT_RUNTIME_ROOT: options.runtimeRoot,
        PYTHONUTF8: '1',
      },
    }
  );
  const fail = (error: Error) => {
    failReady(error);
    failStop(error);
  };
  let buffer = '';
  guard.stdout?.setEncoding('utf8');
  guard.stdout?.on('data', (chunk: string) => {
    buffer += chunk;
    if (buffer.length > 16384) {
      fail(new Error('受管进程回执过大。'));
      guard.stdin?.end();
      return;
    }
    const lines = buffer.split('\n');
    buffer = lines.pop()!;
    for (const line of lines) {
      try {
        const result = JSON.parse(line);
        if (result.ready === true) {
          readySeen = true;
          acceptReady();
        } else if (result.ok === true && result.stopped === true) {
          stopSeen = true;
          acceptStop();
        } else fail(new Error('受管进程树尚未确认：' + String(result.error || '回执不完整。')));
      } catch (error) {
        fail(error instanceof Error ? error : new Error(String(error)));
      }
    }
  });
  guard.stderr?.resume();
  guard.on('error', fail);
  guard.once('exit', () => {
    if (!readySeen || !stopSeen) fail(new Error('受管进程守护已退出，子树状态尚未确认。'));
  });
  guard.stdin?.on('error', fail);
  const startupTimeoutMs = options.timeoutMs ?? 45000;
  const timer = setTimeout(() => {
    if (!readySeen) {
      fail(new Error('受管进程归属核验超时。'));
      guard.stdin?.end();
    }
  }, startupTimeoutMs);
  void ready.finally(() => clearTimeout(timer)).catch(() => {});
  if (!guard.stdin) fail(new Error('受管进程归属请求无法写入。'));
  else
    guard.stdin.write(
      JSON.stringify({
        pid: child.pid,
        executable: options.executable,
        parent_pid: process.pid,
        not_before: options.notBefore - 1,
        not_after: Date.now() / 1000 + 1,
      }) + '\n'
    );
  return {
    ready,
    stop(): Promise<void> {
      if (stopSeen) return Promise.resolve();
      if (stopping) return stopping;
      stopping = ready.then(
        () =>
          new Promise<void>((resolve, reject) => {
            const deadline = setTimeout(() => {
              guard.stdin?.end();
              reject(new Error('受管进程树退出未确认。'));
            }, 7000);
            stopped.then(
              () => {
                clearTimeout(deadline);
                guard.stdin?.end();
                resolve();
              },
              (error) => {
                clearTimeout(deadline);
                guard.stdin?.end();
                reject(error);
              }
            );
            guard.stdin?.end('{"stop":true}\n');
          })
      );
      return stopping;
    },
  };
}
