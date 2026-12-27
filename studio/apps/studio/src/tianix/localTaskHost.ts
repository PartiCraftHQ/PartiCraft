import { execFile } from 'node:child_process';
import path from 'node:path';
import type { AgentTaskOwner } from '../agentServeLeaseRegistry';
import { pythonPath } from './bootstrap';

export interface LocalTaskRef {
  root: string;
  task_id: string;
  title: string;
  status: string;
}

/** Thin host-only adapter; the Python runner verifies process identity/tokens. */
export class LocalTaskHost {
  constructor(
    private readonly owners: (windowId?: number) => readonly AgentTaskOwner[],
    private readonly projectRoots: () => readonly string[]
  ) {}

  async list(windowId?: number): Promise<LocalTaskRef[]> {
    return this.request('list', [], windowId);
  }

  async cancel(tasks: LocalTaskRef[]): Promise<void> {
    if (!tasks.length) return;
    await this.request('cancel', tasks);
  }

  private request(
    action: 'list' | 'cancel',
    tasks: LocalTaskRef[],
    windowId?: number
  ): Promise<LocalTaskRef[]> {
    const owners = this.owners(windowId).filter(
      (owner) => Number.isSafeInteger(owner.pid) && owner.pid > 0
    );
    // No Agent lease will be released: no process scan, solver request or
    // interpreter startup is needed merely to close an unrelated window.
    if (!owners.length) return Promise.resolve([]);
    const roots = [
      ...new Set(
        [...owners.map((owner) => owner.workingDir), ...this.projectRoots()]
          .filter((root) => typeof root === 'string' && root.trim())
          .map((root) => path.resolve(root))
      ),
    ];
    const payload = {
      action,
      owners: [...new Set(owners.map((owner) => owner.pid))],
      roots,
      ...(action === 'cancel' ? { tasks } : {}),
    };
    return new Promise<LocalTaskRef[]>((resolve, reject) => {
      const child = execFile(
        pythonPath,
        ['-I', '-X', 'utf8', '-m', 'tianix_solver_mcp.project_python', '--host-tasks'],
        {
          windowsHide: true,
          timeout: 15000,
          maxBuffer: 4 * 1024 * 1024,
          encoding: 'utf-8',
        },
        (error, stdout, stderr) => {
          if (error) {
            reject(
              new Error('无法核对本地后台任务，请查看诊断日志。', {
                cause: new Error(String(stderr || error.message).trim()),
              })
            );
            return;
          }
          try {
            const result = JSON.parse(stdout);
            if (
              !Array.isArray(result.tasks) ||
              result.tasks.some((task: unknown) => {
                if (!task || typeof task !== 'object') return true;
                const value = task as Record<string, unknown>;
                return ['root', 'task_id', 'title', 'status'].some(
                  (key) => typeof value[key] !== 'string' || !value[key]
                );
              })
            )
              throw new Error('本地后台任务回执不完整。');
            if (result.error || result.ok === false)
              throw new Error(String(result.error || '后台任务操作失败。'));
            resolve(result.tasks);
          } catch (error) {
            reject(new Error('无法确认本地后台任务状态，未结束任务进程。', { cause: error }));
          }
        }
      );
      child.stdin?.on('error', () => {
        /* execFile callback retains the authoritative process failure. */
      });
      if (!child.stdin) {
        reject(new Error('本地后台任务检查无法写入请求，未结束任务进程。'));
        return;
      }
      child.stdin.end(JSON.stringify(payload));
    });
  }
}
