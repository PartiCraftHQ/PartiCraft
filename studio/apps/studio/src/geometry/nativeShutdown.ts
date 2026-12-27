import { execFile } from 'node:child_process';
import fs from 'node:fs';
import path from 'node:path';
import { pythonPath, runtimeRoot } from '../tianix/bootstrap';

export type NativeShutdownTarget = {
  directory: string;
  engine: Record<string, unknown>;
};

/** Project storage has one owned conversation level, never a recursive scan. */
export function nativeConversationRoots(projects: readonly string[]): string[] {
  const roots = new Set<string>();
  const addConversation = (directory: string) => {
    try {
      if (fs.statSync(path.join(directory, 'conversation.json')).isFile())
        roots.add(path.resolve(directory));
    } catch (error) {
      if ((error as NodeJS.ErrnoException).code !== 'ENOENT') throw error;
    }
  };
  for (const project of projects) {
    addConversation(project);
    const conversations = path.join(project, 'conversations');
    try {
      for (const child of fs.readdirSync(conversations, { withFileTypes: true }))
        if (child.isDirectory() && !child.isSymbolicLink())
          addConversation(path.resolve(conversations, child.name));
    } catch (error) {
      if ((error as NodeJS.ErrnoException).code !== 'ENOENT') throw error;
    }
  }
  return [...roots];
}

export function shutdownNativeEngine(target: NativeShutdownTarget, save: boolean): Promise<void> {
  const grace = save ? 15 : 3;
  const request = {
    directory: target.directory,
    method: 'shutdown',
    args: {
      provider: target.engine.provider,
      expected_engine: target.engine,
      save,
      grace_seconds: grace,
      force_after_timeout: !save,
    },
  };
  return new Promise((resolve, reject) => {
    const child = execFile(
      pythonPath,
      ['-I', '-X', 'utf8', '-m', 'tianix_solver_mcp.native_geometry'],
      {
        windowsHide: true,
        timeout: (grace + 7) * 1000,
        maxBuffer: 64 * 1024,
        encoding: 'utf8',
        env: { ...process.env, PARTICRAFT_RUNTIME_ROOT: runtimeRoot },
      },
      (error, stdout) => {
        if (error) {
          reject(new Error('原生窗口退出尚未确认；已保留软件窗口供重试。', { cause: error }));
          return;
        }
        try {
          const result = JSON.parse(stdout);
          if (
            result.ok !== true ||
            result.stopped !== true ||
            (save && result.save_completed !== true)
          )
            throw new Error(String(result.diagnostic || '原生退出回执不完整。'));
          resolve();
        } catch (error) {
          reject(
            new Error(save ? '原生模型保存退出未确认。' : '原生模型停止退出未确认。', {
              cause: error,
            })
          );
        }
      }
    );
    child.stdin?.on('error', () => {
      /* The callback retains the process outcome. */
    });
    if (!child.stdin) {
      reject(new Error('原生退出请求无法写入，未确认进程停止。'));
      return;
    }
    child.stdin.end(JSON.stringify(request));
  });
}
