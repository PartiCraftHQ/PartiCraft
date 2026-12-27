import { beforeEach, describe, expect, it, vi } from 'vitest';
import { listGitWorktreeDirs } from '../main/worktrees';

const { execFile, handle } = vi.hoisted(() => ({
  execFile: vi.fn<
    (
      command: string,
      args: string[],
      options: { timeout: number; windowsHide: boolean },
      callback: (error: Error | null, stdout: string) => void
    ) => void
  >(),
  handle: vi.fn<
    (channel: string, listener: (event: unknown, ...args: string[]) => Promise<unknown>) => void
  >(),
}));

vi.mock('child_process', () => ({ execFile, default: { execFile } }));
vi.mock('electron', () => ({ ipcMain: { handle } }));

function invoke(channel: string, ...args: string[]) {
  const registration = handle.mock.calls.find(([name]) => name === channel);
  if (!registration) throw new Error(`Missing IPC handler: ${channel}`);
  return registration[1](undefined, ...args);
}

beforeEach(() => {
  execFile.mockReset();
});

describe('background Git IPC', () => {
  beforeEach(async () => {
    await import('./gitBranchIpc');
  });

  it('lists unique worktree paths without opening a console', async () => {
    execFile.mockImplementationOnce((_command, _args, _options, callback) => {
      callback(
        null,
        'worktree C:/Main Project\nHEAD d271ea2\n\nworktree F:/Other Worktree\nworktree C:/Main Project\n'
      );
    });

    await expect(listGitWorktreeDirs('C:/Main Project')).resolves.toEqual([
      'C:/Main Project',
      'F:/Other Worktree',
    ]);
    expect(execFile).toHaveBeenCalledWith(
      'git',
      expect.arrayContaining(['-C', 'C:/Main Project', 'worktree', 'list', '--porcelain']),
      { timeout: 3000, windowsHide: true },
      expect.any(Function)
    );
  });

  it('returns an empty worktree list for blank paths and failed commands', async () => {
    await expect(listGitWorktreeDirs(' ')).resolves.toEqual([]);
    expect(execFile).not.toHaveBeenCalled();

    execFile.mockImplementationOnce((_command, _args, _options, callback) => {
      callback(new Error('git unavailable'), '');
    });
    await expect(listGitWorktreeDirs('C:/Missing')).resolves.toEqual([]);
  });

  it('queries branch lists and falls back to the short commit for detached HEAD', async () => {
    execFile
      .mockImplementationOnce((_command, _args, _options, callback) => {
        callback(null, 'main\nfeature/windows\n');
      })
      .mockImplementationOnce((_command, _args, _options, callback) => {
        callback(new Error('HEAD is detached'), '');
      })
      .mockImplementationOnce((_command, _args, _options, callback) => {
        callback(null, 'd271ea2\n');
      });

    await expect(invoke('list-git-branches', 'C:/Main Project')).resolves.toEqual([
      'main',
      'feature/windows',
    ]);
    await expect(invoke('get-git-branch-info', 'C:/Main Project')).resolves.toEqual({
      branch: 'd271ea2',
    });
    expect(execFile.mock.calls.map(([, , options]) => options)).toEqual(
      Array(3).fill({ timeout: 3000, windowsHide: true })
    );
  });

  it('keeps checkout diagnostics and its longer timeout', async () => {
    const stderr = 'error: local changes would be overwritten by checkout';
    execFile
      .mockImplementationOnce((_command, _args, _options, callback) => {
        callback(Object.assign(new Error('git checkout failed'), { stderr }), '');
      })
      .mockImplementationOnce((_command, _args, _options, callback) => {
        callback(null, 'refs/heads/main\n');
      });

    await expect(invoke('switch-git-branch', 'C:/Main Project', 'feature')).resolves.toEqual({
      success: false,
      error: stderr,
    });
    expect(execFile.mock.calls.map(([, , options]) => options)).toEqual([
      { timeout: 30000, windowsHide: true },
      { timeout: 3000, windowsHide: true },
    ]);
  });
});
